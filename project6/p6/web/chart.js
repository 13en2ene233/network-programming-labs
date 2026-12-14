"use strict";

// Plot only measured samples. Keep time gaps and failed checks visible.
function plotLatency(canvas, rows, now, interval, duration, openSample) {
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  if (!width || !height) return;
  const ratio = window.devicePixelRatio || 1;
  canvas.width = Math.round(width * ratio);
  canvas.height = Math.round(height * ratio);
  const ctx = canvas.getContext("2d");
  ctx.scale(ratio, ratio);
  const left = 39, right = width - 16, top = 12, bottom = height - 29;
  const colors = ["#2563eb", "#039e8a"];
  const groups = rows.map(row => row.trend.filter(point => now - point.observed_at <= duration));
  const points = groups.flat();
  const start = Math.max(now - duration, Math.min(now - Math.min(15, duration), ...points.map(p => p.observed_at)));
  const end = Math.max(now, ...points.map(p => p.observed_at));
  const peak = Math.max(4, ...points.map(p => p.total_ms));
  const unit = 10 ** Math.floor(Math.log10(peak / 4));
  const ceiling = Math.ceil(peak / (4 * unit)) * unit * 4;
  const x = time => left + (time - start) / (end - start) * (right - left);
  const y = value => bottom - value / ceiling * (bottom - top);
  const tooltip = canvas.nextElementSibling;
  const positions = [];
  function draw() {
    ctx.clearRect(0, 0, width, height);
    ctx.lineWidth = 1;
    ctx.font = "11px 'Segoe UI', sans-serif";
    ctx.textAlign = "right";
    ctx.textBaseline = "middle";
    ctx.fillStyle = "#697b91";
    ctx.setLineDash([3, 4]);
    for (let i = 0; i <= 4; i++) {
      const value = ceiling * i / 4;
      ctx.fillText(value.toFixed(0), left - 9, y(value));
      ctx.strokeStyle = "#dbe4ee";
      ctx.beginPath();
      ctx.moveTo(left, y(value));
      ctx.lineTo(right, y(value));
      ctx.stroke();
    }
    ctx.setLineDash([]);
    const ticks = width < 500 ? 3 : 5;
    for (let i = 0; i <= ticks; i++) {
      const time = start + (end - start) * i / ticks;
      ctx.textAlign = i === 0 ? "left" : i === ticks ? "right" : "center";
      ctx.fillText(when(time), x(time), bottom + 18);
    }
    positions.length = 0;
    groups.forEach((data, index) => {
      const color = colors[index];
      let segment = [];
      function strokeSegment() {
        if (!segment.length) return;
        ctx.beginPath();
        segment.forEach((p, i) => i === 0 ? ctx.moveTo(p.x, p.y) : ctx.lineTo(p.x, p.y));
        ctx.lineWidth = 2;
        ctx.lineJoin = "round";
        ctx.strokeStyle = color;
        ctx.stroke();
        ctx.lineTo(segment.at(-1).x, bottom);
        ctx.lineTo(segment[0].x, bottom);
        ctx.closePath();
        const gradient = ctx.createLinearGradient(0, top, 0, bottom);
        gradient.addColorStop(0, color + "2b");
        gradient.addColorStop(1, color + "03");
        ctx.fillStyle = gradient;
        ctx.fill();
        segment = [];
      }
      data.forEach((sample, i) => {
        const point = {x:x(sample.observed_at), y:y(sample.total_ms), sample, agent:rows[index].agent, color};
        if (i && sample.observed_at - data[i - 1].observed_at > interval * 1.7) strokeSegment();
        segment.push(point);
        positions.push(point);
      });
      strokeSegment();
    });
    for (const p of positions) {
      const failed = p.sample.failed_layer;
      const last = p.sample === groups[p.agent === "A" ? 0 : 1].at(-1);
      if (!failed && !last && points.length > 90) continue;
      ctx.beginPath();
      ctx.arc(p.x, p.y, failed || last ? 3.7 : 2.3, 0, 2 * Math.PI);
      ctx.fillStyle = failed ? "#db4c47" : p.color;
      ctx.fill();
      ctx.strokeStyle = "white";
      ctx.lineWidth = 1;
      ctx.stroke();
    }
    if (!points.length) {
      ctx.fillStyle = "#697b91";
      ctx.font = "14px sans-serif";
      ctx.textAlign = "center";
      ctx.fillText("等待采样", width / 2, height / 2);
    }
  }
  draw();
  function nearest(event) {
    const rect = canvas.getBoundingClientRect();
    const distance = p => Math.hypot(event.clientX - rect.left - p.x, event.clientY - rect.top - p.y);
    return positions.reduce((best, p) => !best || distance(p) < distance(best) ? p : best, null);
  }
  canvas.onpointermove = event => {
    const p = nearest(event);
    if (!p) return;
    const s = p.sample;
    tooltip.hidden = false;
    tooltip.textContent = `${when(s.observed_at)}  ·  Agent ${p.agent}  ·  ${ms(s.total_ms)}${s.failed_layer ? " · " + s.failed_layer.toUpperCase() + " 失败" : ""}`;
    tooltip.style.left = Math.max(0, Math.min(width - tooltip.offsetWidth, p.x - 70)) + "px";
    tooltip.style.top = Math.max(0, p.y - 42) + "px";
  };
  canvas.onpointerleave = () => { tooltip.hidden = true; };
  canvas.onclick = event => {
    const point = nearest(event);
    if (point) openSample(point.sample.result_id);
  };
}
