"use strict";

const $ = id => document.getElementById(id);
const esc = value => String(value ?? "").replace(/[&<>"']/g, c => (
  {"&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;"}[c]
));
const when = seconds => new Date(seconds * 1000).toLocaleTimeString("zh-CN", {hour12:false});
const stamp = seconds => new Date(seconds * 1000).toLocaleString("zh-CN", {hour12:false});
const ms = value => value == null ? "—" : Number(value).toFixed(value < 10 ? 2 : 1) + " ms";
const pct = value => value == null ? "—" : Number(value).toFixed(2) + "%";
const labels = {portal:"课程门户", api:"课程 API", dns:"共享 DNS"};
const agents = ["A", "B"];
const layers = ["dns", "tcp", "tls", "http"];
const modes = {normal:"正常", dns:"域名不存在", tcp:"端口拒绝", tls:"证书名称错误",
  http:"HTTP 503", delay:"增加 750 ms 延迟", down:"DNS 无响应"};
const eventNames = {center_started:"中心端启动", agent_connected:"探测点上线", agent_offline:"探测点离线",
  agent_recovered:"探测点恢复", alert_opened:"触发告警", target_recovered:"服务恢复", diagnosis_changed:"故障层变化",
  settings_changed:"设置更新", fault_injected:"注入故障", fixture_reset:"恢复实验目标",
  reporting_paused:"暂停上报", reporting_resumed:"恢复上报", path_changed:"路径变化",
  stop_requested:"请求停止进程", start_requested:"请求启动进程"};
const pages = {overview:"监控总览", metrics:"指标分析", paths:"网络路径", events:"告警事件", replay:"实验复盘"};
const icons = {
  grid:"M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z",
  chart:"M3 3v18h18 M6 15l5-6 4 4 6-9",
  route:"M6 8a3 3 0 1 1 0-6 3 3 0 1 1 0 6 M18 22a3 3 0 1 1 0-6 3 3 0 1 1 0 6 M9 5h8a3.5 3.5 0 0 1 0 7H7a3.5 3.5 0 0 0 0 7h8",
  bell:"M5 10a7 7 0 1 1 14 0c0 4 2 5 2 7H3c0-2 2-3 2-7M10 21h4",
  history:"M3 11a9 9 0 1 1 2 7 M3 5v6h6 M12 7v5l3 2",
  settings:"M3 6h4m4 0h10M3 12h11m4 0h3M3 18h6m4 0h8 M7 4v4h4V4z M14 10v4h4v-4z M9 16v4h4v-4z",
  flask:"M8 3h8m-6 0v7L4 19q-1 2 2 2h12q3 0 2-2l-6-9V3M8 14h8",
  download:"M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5",
  close:"M5 5l14 14M5 19 19 5", arrow:"M5 12h14m-5-5 5 5-5 5", reset:"M4 5v6h6M4 11a8 8 0 1 1 2 7",
  play:"M6 4v16l14-8z", server:"M3 3h18v7H3zM3 14h18v7H3zM7 6v1m0 10v1",
  monitor:"M3 4h18v13H3z M12 17v4m-5 0h10", pulse:"M2 12h5l3-9 4 18 3-9h5",
  check:"M4 12l5 5L20 6", globe:"M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M3 12h18M12 3c-5 5-5 13 0 18 5-5 5-13 0-18",
  api:"M8 6l-6 6 6 6m8-12 6 6-6 6M14 3l-4 18", next:"M9 5l7 7-7 7",
  clock:"M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M12 6v6l4 2"
};
function icon(name) {
  return `<svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="${icons[name]}"/></svg>`;
}
document.querySelectorAll("[data-icon]").forEach(item => item.insertAdjacentHTML("afterbegin", icon(item.dataset.icon)));

let data, archive, frameIndex = 0, target = "portal", duration = 600, eventFilter = "all";
let page, busy = false, polling = false, toastTimer, evidenceRequest = 0;
const rowsFor = key => data.pairs.filter(row => row.target === key);
const activeRows = () => data.pairs.filter(row => data.settings.enabled.includes(row.target));
const evidenceLink = (id, label) => `<button class="link" data-evidence="${esc(id)}">${label}${icon("next")}</button>`;
const badge = (label, tone = "") => `<span class="badge ${tone}">${esc(label)}</span>`;
const tag = agent => `<span class="tag ${agent}">${agent}</span>`;
const targetIcon = id => `<span class="target-icon ${id}">${icon(id === "portal" ? "globe" : "api")}</span>`;

function diagnosis(value) {
  if (!value) return "";
  const [cause, layer] = value.split("/");
  return cause === "dns_dependency" ? "共享 DNS 依赖" : layer.toUpperCase() + " 层";
}

function summary() {
  const rows = activeRows();
  const online = agents.filter(id => data.agents[id]?.online).length;
  const healthy = data.settings.enabled.filter(id => data.consensus[id].state === "healthy").length;
  const missing = data.settings.enabled.filter(id => ["single", "unknown", "unaligned"].includes(data.consensus[id].state)).length;
  const alerts = rows.filter(row => row.verdict?.active).length;
  const samples = rows.reduce((sum, row) => sum + row.metrics.total, 0);
  const good = rows.reduce((sum, row) => sum + row.metrics.good, 0);
  const availability = samples ? 100 * good / samples : null;
  const items = [
    ["globe", "双点确认正常", healthy, " / " + data.settings.enabled.length, missing ? missing + " 项待双点确认" : "两点均探测成功", "blue"],
    ["server", "在线探测点", online, " / 2", "每 2 秒心跳", "teal"],
    ["pulse", "窗口可用性", pct(availability), "", "SLO " + data.settings.slo + "%", "violet"],
    ["bell", "活动告警", alerts, "", "按目标与探测点统计", alerts ? "red" : "orange"]
  ];
  return `<section class="summary" aria-label="最近十分钟概况">${items.map(([name,title,value,unit,caption,tone]) =>
    `<div><span class="metric-icon ${tone}">${icon(name)}</span><div><span>${title}</span><strong>${value}<small>${unit}</small></strong><small>${caption}</small></div></div>`
  ).join("")}</section>`;
}

function chart() {
  return `<section class="panel trend">
    <div class="panel-head"><h2>探测耗时趋势</h2><div class="seg">
      ${data.targets.map(item => `<button data-target="${item.id}" aria-pressed="${target === item.id}">${item.label}</button>`).join("")}
    </div></div>
    <div class="legend"><span>毫秒</span><span class="series A">Agent A</span><span class="series B">Agent B</span>
      ${rowsFor(target).some(row => row.trend.some(p => p.failed_layer)) ? '<span class="series fail">失败</span>' : ""}
      <select id="duration" aria-label="趋势时间范围">${[60,300,600].map(value =>
        `<option value="${value}" ${duration === value ? "selected" : ""}>近 ${value / 60} 分钟</option>`).join("")}</select></div>
    <div class="plot"><canvas id="chart" aria-label="两个探测点的总耗时，包含失败样本"></canvas><div class="tooltip" hidden></div></div>
  </section>`;
}

function agentsView() {
  return `<section class="panel agent-box"><div class="panel-head"><h2>探测点状态</h2>
    <a href="#paths">网络路径 ${icon("arrow")}</a></div>
    ${agents.map(id => {
      const agent = data.agents[id];
      const online = agent?.online;
      const label = agent?.label || "尚未收到心跳";
      const backlog = online && agent.queued > 4 && !data.settings.enabled.some(key => data.consensus[key].agents.includes(id));
      const status = !agent ? "未连接" : !online ? "心跳离线" : backlog ? "在线 · 待报积压" : "在线";
      return `<div class="agent">
        <div class="agent-head">${tag(id)}<div><strong>Agent ${id}</strong><small>${esc(label)}</small></div>${badge(status, backlog ? "warn" : agent ? online ? "good" : "bad" : "")}</div>
        <div class="heartbeat">上次心跳 <b>${agent ? when(agent.seen) : "—"}</b><span>${online ? "待报" : "上次待报"} <b>${agent?.queued ?? "—"}</b></span></div>
      </div>`;
    }).join("")}</section>`;
}

function conclusion(entry) {
  switch (entry.state) {
    case "healthy": return ["双点正常","good"];
    case "confirmed": return [diagnosis(entry.diagnosis) + "异常","bad"];
    case "pending": return ["双点异常 · 待确认","warn"];
    case "single": return ["仅 " + entry.agents[0] + " 有效","warn"];
    case "disagree": return ["两点结果不一致","warn"];
    case "unaligned": return ["采样时间错开","warn"];
    case "disabled": return ["已停用",""];
    default: return ["等待新样本",""];
  }
}

function stageCell(stage, name) {
  const state = stage?.state || "skipped";
  let value = state === "ok" ? ms(stage.ms) : state === "failed" ? "失败" : stage ? "未执行" : "—";
  return `<span class="stage ${state}"><small>${name.toUpperCase()}</small>${value}</span>`;
}

function matrix(snapshot = data, replay = false) {
  return `<section class="panel matrix"><div class="panel-head"><h2>分层探测</h2>${replay ? "" : '<a href="#metrics">查看指标 ' + icon("arrow") + '</a>'}</div>
    ${data.targets.map(item => {
      const agreement = snapshot.consensus[item.id];
      const summary = agreement ? badge(...conclusion(agreement)) : "";
      return `<article class="target"><div class="target-head">${targetIcon(item.id)}<strong>${item.label}</strong><code>${item.host}:${item.port}</code>${summary}</div>
        ${snapshot.pairs.filter(row => row.target === item.id).map(row => {
          const sample = row.latest;
          const stale = !snapshot.agents[row.agent]?.online || (!replay && (!data.settings.enabled.includes(item.id)
            || data.now - (sample?.observed_at ?? 0) > Math.max(data.settings.interval * 2, 8) || sample?.late));
          const result = !sample ? "等待采样" : stale ? "历史记录" : sample.status_code ? "HTTP " + sample.status_code :
            (sample.failed_layer || "").toUpperCase() + " 失败";
          return `<button class="lane ${stale ? "stale" : ""}" ${sample ? 'data-evidence="' + sample.result_id + '"' : "disabled"}>
            <span class="agent-id">${tag(row.agent)}<span>Agent ${row.agent}</span></span>
            ${layers.map(name => stageCell(sample?.stages[name], name)).join("")}
            <span class="status ${!stale && sample?.failed_layer ? "bad" : ""}">${result}</span>${icon("next")}</button>`;
        }).join("")}</article>`;
    }).join("")}</section>`;
}

function category(event) {
  if (/alert|diagnosis|target_recovered/.test(event.kind)) return "alert";
  if (/agent|reporting|requested/.test(event.kind)) return "agent";
  return "system";
}
function eventList(items, compact = false) {
  if (!items.length) return '<p class="empty">当前筛选条件下暂无记录</p>';
  return items.map(item => {
    const details = item.details;
    const detail = [labels[item.target], item.agent && "Agent " + item.agent, modes[details.mode],
      diagnosis(details.diagnosis || details.previous), details.threshold && "阈值 " + details.threshold,
      details.interval && "周期 " + details.interval + " 秒", details.enabled?.map(key => labels[key]).join("、")].filter(Boolean);
    const tone = /recovered|connected|resumed|reset/.test(item.kind) ? "good" :
      /offline|alert|fault|paused|stop_requested/.test(item.kind) ? "bad" : "";
    const interactive = item.evidence && (page !== "replay" || archive[frameIndex].evidence[item.evidence]);
    const element = interactive ? "button" : "div";
    return `<${element} class="event ${tone}" ${interactive ? 'data-evidence="' + esc(item.evidence) + '"' : ""}>
      <span><strong>${esc(eventNames[item.kind] || item.kind)}</strong><time>${compact ? when(item.at) : stamp(item.at)}</time></span>
      <small>${esc(detail.join(" · ") || "监控中心")}${interactive ? icon("next") : ""}</small>
    </${element}>`;
  }).join("");
}

function overview() {
  return summary() + `<div class="grid">${chart()}${agentsView()}${matrix()}
    <section class="panel events"><div class="panel-head"><h2>近期事件</h2><a href="#events">全部事件 ${icon("arrow")}</a></div>
    <div id="event-list">${eventList(data.events.slice(0, 6), true)}</div></section></div>`;
}

function metricsView() {
  return chart() + `<section class="panel"><div class="panel-head"><h2>分位数与错误预算</h2><span>近 10 分钟 · SLO ${data.settings.slo}%</span></div>
    <div class="table-wrap"><table><thead><tr><th>目标</th><th>探测点</th><th>成功 / 总数</th><th>缺测估计</th><th>可用性</th><th>p50</th><th>p95</th><th>p99</th><th>剩余 / 预算</th></tr></thead>
    <tbody>${data.pairs.map(row => {
      const m = row.metrics;
      return `<tr><th>${labels[row.target]}</th><td>Agent ${row.agent}</td><td>${m.good} / ${m.total}</td><td>${m.missing}</td>
        <td>${pct(m.availability)}</td>${[50,95,99].map(p => `<td>${ms(m["p" + p])}</td>`).join("")}
        <td class="${m.remaining < 0 ? "bad" : ""}">${m.total ? m.remaining + " / " + m.budget : "—"}</td></tr>`;
    }).join("")}</tbody></table></div>
    <p>分位数只统计成功请求。可用性按已收到的样本计算，预算为允许失败的整数次数，负值表示超支。切换周期或停用目标会影响缺测估计。</p></section>
    <section class="panel"><div class="panel-head"><h2>采样记录</h2><span>点击色块查看证据</span></div>
    ${data.pairs.map(row => `<div class="tape"><strong>${labels[row.target]} · ${row.agent}</strong>
      <div>${row.trend.slice(-60).map(s => {
        const label = when(s.observed_at) + " " + (s.failed_layer?.toUpperCase() || "成功") + (s.late ? " · 历史补报" : "");
        return `<button title="${label}" aria-label="${label}" data-evidence="${s.result_id}" class="${s.failed_layer ? "fail" : ""} ${s.late ? "late" : ""}"></button>`;
      }).join("") || "等待采样"}</div></div>`).join("")}
    <p>从左到右为最近 60 次采样。绿色表示成功，红色表示失败，斜纹表示延迟或乱序补报。</p></section>`;
}

function routeView() {
  return `<div class="seg">${data.targets.map(t => `<button data-target="${t.id}" aria-pressed="${t.id === target}">${t.label}</button>`).join("")}</div>
  <div class="routes">${rowsFor(target).map(row => {
    const route = row.path;
    const hops = new Map();
    for (const hop of route?.hops || []) {
      const group = hops.get(hop.hop) || {addresses:new Set(), rtts:[], timeouts:0};
      hop.addresses.forEach(address => group.addresses.add(address));
      group.rtts.push(...hop.rtt);
      group.timeouts += hop.timeouts;
      hops.set(hop.hop, group);
    }
    const reached = route && route.exit_code === 0 && route.hops.some(hop => hop.addresses.includes(route.ip));
    return `<article class="panel"><div class="panel-head"><h2>Agent ${row.agent}</h2>
      ${route ? badge(reached ? "已到达" : "未确认到达", reached ? "good" : "warn") : badge("等待路径")}</div>
      <div class="route"><div><strong>${esc(data.agents[row.agent]?.label || "等待连接")}</strong><small>探测起点</small></div>
      ${[...hops].map(([index, hop]) => `<div><strong>第 ${index} 跳　${esc([...hop.addresses].join(" / ") || "无响应")}</strong>
        <small>${hop.rtts.map(r => (r.upper_bound ? "&lt;" : "") + r.ms + " ms").join("　")}　超时 ${hop.timeouts} 次</small></div>`).join("")}
      <div><strong>${labels[target]}</strong><small>${esc(data.targets.find(t => t.id === target).host)}</small></div></div>
      <div class="path-footer">${route ? when(route.observed_at) + evidenceLink(route.result_id, "命令与原始输出") : "等待路径采样"}</div>
    </article>`;
  }).join("")}</div>${agentsView()}`;
}

function eventView() {
  return `<section class="panel log"><div class="panel-head"><h2>事件时间线</h2><div class="seg">
    ${Object.entries({all:"全部",alert:"告警与恢复",agent:"探测点",system:"系统"}).map(([value,label]) =>
      `<button data-filter="${value}" aria-pressed="${value === eventFilter}">${label}</button>`).join("")}</div></div>
    ${eventList(data.events.filter(item => eventFilter === "all" || category(item) === eventFilter))}</section>`;
}

function replayView() {
  if (!archive) return '<div class="panel empty">正在读取实测归档…</div>';
  const names = {"baseline-paths":"正常基线","idempotent-ack-retry":"重复上报去重","portal-dns":"域名解析失败",
    "portal-tcp":"端口拒绝","portal-tls":"证书校验失败","api-http":"API 返回 503","dns-down":"共享 DNS 故障",
    "http-delay":"HTTP 延迟升高","compound-layer-evidence":"双重故障","compound-b-offline":"B 上报中断",
    "compound-b-backfill":"恢复补报","compound-portal-recovered":"门户恢复","compound-api-recovered":"API 恢复",
    "center-restart-persistent-backfill":"中心重启与补报"};
  const frame = archive[frameIndex];
  return `<section class="panel replay"><div class="panel-head"><h2>${esc(names[frame.name] || frame.name)}</h2>${badge("实测归档 · 只读","archive")}</div>
    <div class="playback"><button data-step="-1" ${frameIndex ? "" : "disabled"}>上一步</button>
      <select aria-label="选择复盘步骤" id="frame">${archive.map((item,i) =>
        `<option value="${i}" ${i === frameIndex ? "selected" : ""}>${i+1}. ${esc(names[item.name] || item.name)} · ${when(item.at)}</option>`).join("")}</select>
      <button data-step="1" ${frameIndex === archive.length - 1 ? "disabled" : ""}>下一步</button></div>
      <p>${stamp(frame.at)}　连续失败阈值 ${frame.threshold} 次　·　${agents.map(id => "Agent " + id + (frame.agents[id]?.online ? " 在线" : " 离线")).join("　")}　<a href="/diagnosis.html">查看分层证据与指标变化 ↗</a></p></section>
    <div class="grid">${matrix(frame, true)}<section class="panel events"><div class="panel-head"><h2>当时的事件</h2></div>
      ${eventList(frame.events,true)}</section></div>
    ${frame.late.length ? `<section class="panel"><div class="panel-head"><h2>补报样本</h2></div><div class="late-list">${frame.late.map(s =>
      evidenceLink(s.result_id, `Agent ${s.agent} · ${labels[s.target]} · ${when(s.observed_at)}`)).join("")}</div></section>` : ""}`;
}

function drawChart() {
  const canvas = $("chart");
  if (canvas && data) plotLatency(canvas, rowsFor(target), data.now, data.settings.interval, duration, showEvidence);
}

function render() {
  if (!data) return;
  const display = {overview, metrics:metricsView, events:eventView, paths:routeView, replay:replayView};
  $("title").textContent = pages[page];
  $("subtitle").textContent = page === "replay" ? "Windows 和 node4 实机演练 · 历史快照" :
    `校园服务　/　${data.settings.interval} 秒探测一次　/　更新于 ${when(data.now)}`;
  $("lab").hidden = page === "replay";
  $("export").disabled = page === "replay" && !archive;
  $("lab").disabled = busy;
  document.querySelector('[data-open="settings"]').hidden = page === "replay";
  for (const link of $("nav").children) {
    if (link.hash === "#" + page) link.setAttribute("aria-current","page");
    else link.removeAttribute("aria-current");
  }
  const focus = document.activeElement;
  if ($("view").contains(focus) && focus.tagName === "SELECT") return;
  const area = $("view").querySelector(".table-wrap");
  const scroll = area?.scrollLeft || 0;
  const key = ["target","filter","evidence"].find(k => focus.dataset[k]);
  $("view").innerHTML = display[page]();
  if (scroll && document.querySelector(".table-wrap")) document.querySelector(".table-wrap").scrollLeft = scroll;
  if (key) $("view").querySelector(`[data-${key}="${CSS.escape(focus.dataset[key])}"]`)?.focus({preventScroll:true});
  drawChart();
}

async function json(path, options) {
  const response = await fetch(path, {cache:"no-store", signal:AbortSignal.timeout(6000), ...options});
  if (!response.ok) throw Error(response.status === 403 ? "请在中心端电脑上操作" : "请求失败（HTTP " + response.status + "）");
  return response.json();
}
function toast(text) {
  clearTimeout(toastTimer);
  $("toast").textContent = text;
  $("toast").showPopover();
  toastTimer = setTimeout(() => $("toast").hidePopover(), 3200);
}

async function showEvidence(id) {
  const ticket = ++evidenceRequest;
  const dialog = $("evidence");
  $("detail").textContent = "正在读取证据…";
  if (!dialog.open) dialog.showModal();
  try {
    let record;
    if (page === "replay") {
      const frame = archive[frameIndex];
      record = frame.evidence[id] || [...frame.pairs.map(row => row.latest), ...frame.late].find(s => s?.result_id === id);
    } else record = await json("/api/evidence/" + encodeURIComponent(id));
    if (ticket !== evidenceRequest) return;
    const s = record;
    $("evidence-title").textContent = `${labels[s.target]} · Agent ${s.agent} · ${s.raw == null ? "探测证据" : "路径证据"}`;
    const facts = [["探测时间",stamp(s.observed_at)],["记录 ID",s.result_id]];
    if (s.received_at) facts.push(["收到时间",stamp(s.received_at) + (s.late ? " · 历史补报" : "")]);
    if (s.clock_offset != null && Math.abs(s.clock_offset) > 1) facts.push(["时钟校准",s.clock_offset.toFixed(2) + " 秒"]);
    if (s.resolved_ip) facts.push(["解析地址",s.resolved_ip]);
    if (s.status_code) facts.push(["HTTP 状态",s.status_code]);
    if (s.dns_reference) facts.push(["参考域名",s.dns_reference === "ok" ? "解析正常" : "解析异常"]);
    if (s.failed_layer) {
      facts.push(["定位",diagnosis(s.cause + "/" + s.failed_layer)]);
      facts.push(["失败原因",s.stages[s.failed_layer].reason]);
    }
    if (s.total_ms != null) facts.push(["总耗时",ms(s.total_ms)]);
    if (s.certificate) facts.push(["证书到期",s.certificate.not_after]);
    $("detail").innerHTML = (s.stages ? `<div class="stage-detail">${layers.map(key => stageCell(s.stages[key],key)).join("")}</div>` : "") +
      `<dl>${facts.map(([k,v]) => `<dt>${k}</dt><dd>${esc(v)}</dd>`).join("")}</dl>` +
      (s.raw != null ? `<pre>${esc(s.command.join(" ") + "\n\n" + s.raw)}</pre>` : "") +
      `<details><summary>原始 JSON</summary><pre>${esc(JSON.stringify(s,null,2))}</pre></details>`;
  } catch (error) {
    $("detail").textContent = error.message;
  }
}

function controls(reset = false) {
  if (!$("controls").open) return;
  if (reset) {
    $("faults").innerHTML = Object.keys(labels).map(key => {
      const allowed = key === "dns" ? ["normal","down"] : Object.keys(modes).filter(mode => mode !== "down");
      return `<div class="control"><strong>${labels[key]}</strong>
        <select aria-label="${labels[key]}模拟状态" id="mode-${key}">${allowed.map(mode =>
          `<option value="${mode}" ${data.fixtures[key] === mode ? "selected" : ""}>${modes[mode]}</option>`).join("")}</select>
        <button data-fault="${key}">应用</button></div>`;
    }).join("");
  }
  const buttons = agents.map(id => {
    const muted = data.settings.paused.includes(id);
    const stopped = data.stopped.includes(id);
    return `<div class="control"><strong>Agent ${id}</strong>${badge(data.agents[id]?.online ? "在线" : "离线", data.agents[id]?.online ? "good" : "warn")}
      <button data-gate="${id}">${muted ? "恢复上报" : "暂停上报"}</button>
      ${data.local_controls ? `<button data-process="${id}">${stopped ? "启动进程" : "停止进程"}</button>` : ""}</div>`;
  }).join("");
  if ($("agents-control").dataset.rendered !== buttons) {
    $("agents-control").innerHTML = buttons;
    $("agents-control").dataset.rendered = buttons;
  }
  $("live-check").textContent = Object.entries(data.fixtures).map(([key,mode]) => labels[key] + " · " + modes[mode]).join("　") || "实验服务控制端未连接";
}
const post = (path, payload, method = "POST") => json("/api/" + path, {
  method, headers:{"Content-Type":"application/json"}, body:JSON.stringify(payload)
});
const setFault = (key, mode) => post("lab/fault", {target:key, mode});
const toggle = (kind,agent,paused) => post("lab/" + kind,{agent,paused});
async function preset(compound) {
  if (!compound) {
    for (const key of Object.keys(labels)) await setFault(key, "normal");
    for (const id of data.settings.paused) await toggle("gate",id,false);
    for (const id of data.stopped) await toggle("process",id,false);
    return;
  }
  if (data.settings.enabled.length < 2 || data.fixtures.dns !== "normal") {
    throw Error("请先启用两个目标，并将共享 DNS 恢复正常");
  }
  const previous = data.fixtures.portal;
  await setFault("portal","tls");
  try {
    await setFault("api","http");
  } catch (error) {
    await setFault("portal",previous);
    throw error;
  }
}

async function change(operation) {
  if (busy) return;
  busy = true;
  const form = document.querySelector("dialog[open]");
  form?.setAttribute("inert","");
  try {
    await operation();
    toast("已应用，等待探测结果更新");
  } catch (error) {
    toast(error.message);
  } finally {
    busy = false;
    form?.removeAttribute("inert");
    await refresh(true);
    controls(true);
  }
}

async function refresh(force = false) {
  if (!force && (polling || document.hidden || busy || page === "replay")) return;
  const ticket = Symbol();
  polling = ticket;
  try {
    const response = await json("/api/dashboard");
    if (ticket !== polling) return;
    data = response;
    if (page !== "replay") {
      $("connection").textContent = "实时监控";
      $("connection").className = "online";
    }
    $("warning").hidden = true;
    render();
    controls();
  } catch (error) {
    if (ticket !== polling) return;
    $("warning").hidden = false;
    $("warning").textContent = "中心端暂时无法连接，页面保留上次结果，正在重试。";
    $("connection").textContent = "连接中断";
    $("connection").className = "offline";
  } finally {
    if (ticket === polling) polling = false;
  }
}
async function navigate() {
  const section = location.hash.slice(1);
  page = Object.hasOwn(pages, section) ? section : "overview";
  document.title = pages[page] + " · PulseLab";
  if (page === "replay") {
    $("connection").textContent = "历史回放";
    $("connection").className = "";
    if (!data) await refresh(true);
    if (!archive) {
      try {
        archive = await json("/api/replay");
        frameIndex = Math.max(0, archive.findIndex(frame => frame.name === "compound-layer-evidence"));
      } catch (error) {
        $("view").innerHTML = '<div class="panel empty">无法读取实验归档，请核对 evidence/vm/steps.jsonl。<a href="#overview">返回总览</a></div>';
        return;
      }
    }
    render();
  } else {
    await refresh(true);
  }
  window.scrollTo(0,0);
}

$("config").onsubmit = event => {
  event.preventDefault();
  const form = new FormData(event.currentTarget);
  const enabled = form.getAll("enabled");
  if (!enabled.length) return toast("请至少启用一个目标");
  change(async () => {
    await post("settings", {interval:Number(form.get("interval")), threshold:Number(form.get("threshold")), enabled}, "PUT");
    $("settings").close();
  });
};

function openPanel(name) {
  if (!data) return;
  if (name === "settings") {
    const form = $("config");
    for (const field of ["threshold","interval"]) form.elements[field].value = data.settings[field];
    for (const box of form.elements.enabled) box.checked = data.settings.enabled.includes(box.value);
  }
  $(name).showModal();
  controls(true);
}

document.addEventListener("click", event => {
  const button = event.target.closest("button");
  if (!button) return;
  const d = button.dataset;
  if ("close" in d) button.closest("dialog").close();
  if (d.open) openPanel(d.open);
  if (d.evidence) showEvidence(d.evidence);
  if (d.target) { target = d.target; render(); }
  if (d.filter) { eventFilter = d.filter; render(); }
  if (d.step) { frameIndex += Number(d.step); render(); }
  if (d.fault) change(() => setFault(d.fault,$("mode-" + d.fault).value));
  if (d.gate) change(() => toggle("gate",d.gate,!data.settings.paused.includes(d.gate)));
  if (d.process) change(() => toggle("process",d.process,!data.stopped.includes(d.process)));
  if (d.preset) change(() => preset(d.preset === "compound"));
});
$("view").onchange = event => {
  const node = event.target;
  if (node.id === "duration") duration = Number(node.value);
  if (node.id === "frame") frameIndex = Number(node.value);
  node.blur();
  render();
};
$("export").onclick = () => {
  const replay = page === "replay";
  const payload = replay ? archive[frameIndex] : data;
  const url = URL.createObjectURL(new Blob([JSON.stringify(payload,null,2)], {type:"application/json"}));
  const link = document.createElement("a");
  link.href = url;
  link.download = "PulseLab-" + (replay ? "replay-" : "live-") + Math.floor(payload.at || payload.now) + ".json";
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
};
window.addEventListener("hashchange",navigate);
window.addEventListener("resize",drawChart);
document.addEventListener("visibilitychange", () => refresh());
navigate();
setInterval(() => refresh(), 2000);
