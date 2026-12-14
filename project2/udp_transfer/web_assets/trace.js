"use strict";

const renderTransferTrace = (() => {
  const node = (id) => document.getElementById(id);
  const grid = node("packet-grid");
  const canvas = node("rto-graph");
  const labels = {
    confirmed: "已确认", buffered: "乱序缓存", retried: "已重传", dropped: "模拟丢弃",
    received: "已接收", sent: "已发出", missing: "待到达",
  };
  let gridSignature = "";
  let timingSignature = "";
  let points = [];

  function put(id, value) {
    if (node(id).textContent !== String(value)) node(id).textContent = value;
  }

  function drawPackets(sender, receiver, ack, window) {
    const packets = new Map();
    for (const trace of [sender, receiver]) {
      for (const row of trace?.packets || []) {
        packets.set(row.seq, {...packets.get(row.seq), ...row});
      }
    }
    const highest = Math.max((ack ?? 0) - 1, ...packets.keys());
    const start = Math.max(0, highest < (ack ?? 0) ? highest - 15 : (ack ?? 0) - 3);
    const end = Math.min(highest, start + 15);
    const items = [];
    for (let seq = start; seq <= end; seq++) {
      const p = packets.get(seq) || {};
      let status = "missing";
      for (const key of ["sent", "received", "dropped", "retried", "buffered"]) {
        if (p[key]) status = key;
      }
      if (ack != null && seq < ack) status = "confirmed";
      items.push({seq, status, next: ack === seq, duplicate: p.duplicate, recovered: status === "confirmed" && p.retried});
    }
    const signature = JSON.stringify(items);
    if (signature !== gridSignature) {
      gridSignature = signature;
      grid.replaceChildren(...items.map(({seq, status, next, duplicate, recovered}) => {
        const cell = document.createElement("li");
        cell.dataset.state = status;
        if (next) cell.dataset.next = "true";
        const number = document.createElement("strong");
        number.textContent = seq;
        const label = document.createElement("small");
        label.textContent = recovered ? "重传后确认" : duplicate && status === "confirmed" ? "已确认 · 去重" : labels[status];
        cell.setAttribute("aria-label", "分片 " + seq + "，" + label.textContent + (next ? "，下一片待确认" : ""));
        cell.append(number, label);
        return cell;
      }));
    }
    const who = sender ? "发送窗口" : "接收窗口";
    put("packet-range", window == null ? "" : who + " " + window + " 片");
    node("packet-empty").hidden = !!items.length;
    node("packet-note").hidden = !items.length;
    const pending = sender?.next_sequence != null && ack != null ? " · 在途 " + Math.max(0, sender.next_sequence - ack) + " 片" : "";
    put("packet-note", ack == null ? "显示最近的分片" : "显示分片 " + start + "–" + end + pending
      + (ack >= start && ack <= end ? " · 亮框标出下一片 " + ack : ""));
  }

  function upperBound(peak) {
    const magnitude = 10 ** Math.floor(Math.log10(peak / 4));
    const step = [1, 2, 5, 10].find((factor) => factor * magnitude >= peak / 4);
    return 4 * step * magnitude;
  }

  function paintGraph() {
    const bounds = canvas.getBoundingClientRect();
    if (!points.length || bounds.width < 100 || bounds.height < 80) return;
    const scale = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = Math.round(bounds.width * scale);
    canvas.height = Math.round(bounds.height * scale);
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.setTransform(scale, 0, 0, scale, 0, 0);
    const left = 43;
    const right = bounds.width - 12;
    const top = 19;
    const bottom = bounds.height - 25;
    const start = points[0].seconds;
    const end = points.at(-1).seconds;
    const span = Math.max(end - start, 0.001);
    const peak = upperBound(Math.max(30, ...points.map((point) => Math.max(point.rto, point.srtt ?? 0))));
    const x = (seconds) => left + (seconds - start) / span * (right - left);
    const y = (ms) => bottom - ms / peak * (bottom - top);
    ctx.font = "11px Consolas, monospace";
    ctx.fillStyle = "#566681";
    ctx.strokeStyle = "#d8e2ef";
    ctx.textAlign = "right";
    ctx.fillText("ms", left - 7, top - 5);
    for (let index = 0; index <= 4; index++) {
      const value = peak * index / 4;
      const position = y(value);
      ctx.beginPath();
      ctx.moveTo(left, position);
      ctx.lineTo(right, position);
      ctx.stroke();
      ctx.fillText(String(value), left - 7, position + 4);
    }
    const ticks = end === start ? [start] : [start, start + (end - start) / 2, end];
    ticks.forEach((mark, index) => {
      ctx.textAlign = ["left", "center", "right"][index];
      ctx.fillText(mark.toFixed(span < 1 ? 2 : 1) + " s", x(mark), bottom + 16);
    });

    function series(key, color, dash, stepped) {
      const values = points.filter((point) => point[key] != null);
      if (!values.length) return;
      ctx.beginPath();
      ctx.setLineDash(dash);
      ctx.strokeStyle = color;
      ctx.lineWidth = 2;
      values.forEach((point, index) => {
        if (index === 0) {
          ctx.moveTo(x(point.seconds), y(point[key]));
        } else {
          if (stepped) ctx.lineTo(x(point.seconds), y(values[index - 1][key]));
          ctx.lineTo(x(point.seconds), y(point[key]));
        }
      });
      ctx.stroke();
      ctx.setLineDash([]);
      const last = values.at(-1);
      ctx.fillStyle = color;
      ctx.beginPath();
      ctx.arc(x(last.seconds), y(last[key]), 3, 0, Math.PI * 2);
      ctx.fill();
    }
    series("rto", "#2354cb", [], true);
    series("srtt", "#7655aa", [5, 4], false);
    for (const point of points.filter((point) => point.backoff)) {
      ctx.fillStyle = "#a74725";
      ctx.beginPath();
      ctx.arc(x(point.seconds), y(point.rto), 3.5, 0, Math.PI * 2);
      ctx.fill();
    }
  }

  function drawTiming(timing, mode) {
    const signature = JSON.stringify(timing);
    if (signature === timingSignature) return;
    timingSignature = signature;
    points = timing;
    node("trace-plot").hidden = !timing.length;
    node("trace-empty").hidden = !!timing.length;
    put("trace-mode", mode === "adaptive" ? "自适应" : mode === "fixed" ? "固定" : "");
    node("trace-srtt-legend").hidden = !timing.some((point) => point.srtt != null);
    node("trace-backoff-legend").hidden = !timing.some((point) => point.backoff);
    if (timing.length) {
      const latest = timing.at(-1);
      canvas.setAttribute("aria-label", "RTO 时序图，当前 RTO " + latest.rto + " 毫秒"
        + (latest.srtt != null ? "，平滑 RTT " + latest.srtt + " 毫秒" : ""));
      canvas.dataset.points = timing.length;
    } else {
      delete canvas.dataset.points;
    }
    paintGraph();
  }

  new ResizeObserver(paintGraph).observe(canvas);

  return (active, send, receive) => {
    const session = active.session;
    const sender = session && send.trace?.session === session ? send.trace : null;
    const receiver = session && receive.trace?.session === session ? receive.trace : null;
    drawPackets(sender, receiver, active.ack ?? null, active.window);
    put("trace-session", session ? session.slice(0, 8) : "");
    put("trace-drops", sender ? sender.counts.drop ?? 0 : "—");
    put("trace-retries", sender ? sender.counts.retransmit ?? 0 : "—");
    put("trace-buffered", receiver ? receiver.counts.buffered ?? 0 : "—");
    put("trace-duplicates", receiver ? receiver.counts.duplicate ?? 0 : "—");
    drawTiming(sender?.timing || [], sender ? send.rto_mode : null);
    const additionalEvents = new Set(["buffered", "duplicate", "reorder_delay", "duplicate_fault", "bad_packet"]);
    return [...(sender?.faults || []), ...(receiver?.faults || [])].filter((row) => additionalEvents.has(row.event));
  };
})();
