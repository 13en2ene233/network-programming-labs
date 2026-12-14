"use strict";

const $ = (id) => document.getElementById(id);
const sendForm = $("send-form");
const receiveForm = $("receive-form");
const fileInput = $("source-file");
const dropZone = $("drop-zone");
const format = new Intl.NumberFormat("zh-CN");
const timeFormat = new Intl.DateTimeFormat("zh-CN", { timeStyle: "medium" });
const phases = {
  idle: "等待发送", starting: "正在准备", listening: "等待文件", hashing: "计算文件摘要",
  transferring: "传输中", verifying: "校验中", complete: "传输完成", stopping: "正在停止",
  paused: "已暂停", failed: "传输失败", stopped: "已停止",
};

let state;
let uploading = false;
let acting = false;
let online = false;
let lastEvents = "";

function text(id, value) {
  const node = $(id);
  if (node.textContent !== String(value)) node.textContent = value;
}

function notice(message = "") {
  text("notice", message);
  $("notice").hidden = !message;
}

async function api(path, data) {
  const options = data === undefined ? {} : {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Project2": "1" },
    body: JSON.stringify(data),
  };
  const response = await fetch(path, options);
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || "请求失败");
  return result;
}

function readFields(form) {
  const data = {};
  for (const input of form.elements) {
    if (!input.name) continue;
    data[input.name] = input.type === "number" ? input.valueAsNumber : input.value.trim();
  }
  return data;
}

for (const form of [sendForm, receiveForm]) {
  const key = "project2-" + form.id;
  try {
    const saved = JSON.parse(localStorage.getItem(key) || "{}");
    for (const [name, value] of Object.entries(saved)) {
      if (form.elements.namedItem(name)) form.elements.namedItem(name).value = value;
    }
  } catch (_) { /* The page also works without browser storage. */ }
  form.addEventListener("change", () => {
    if (form.checkValidity()) {
      try { localStorage.setItem(key, JSON.stringify(readFields(form))); } catch (_) {}
    }
  });
}

function buttons() {
  const sending = !!state?.send.busy;
  const listening = !!state?.receive.busy;
  const blockSend = !online || sending || uploading || acting;
  $("start").disabled = blockSend || !state?.file;
  $("resume").disabled = blockSend || !state?.file;
  $("pause").disabled = !online || !sending || acting || state?.send.phase === "stopping";
  fileInput.disabled = blockSend;
  for (const input of sendForm.querySelectorAll('input:not([type="file"]), select')) input.disabled = sending || acting;
  $("listen").disabled = !online || listening || acting;
  $("stop-listening").disabled = !online || !listening || acting || state?.receive.phase === "stopping";
  for (const input of receiveForm.querySelectorAll("input, select")) input.disabled = listening || acting;
}

function eventText(row) {
  switch (row.event) {
    case "accepted": return "握手完成 · 从分片 " + row.offset + " 开始";
    case "drop": return "模拟丢弃 DATA " + row.seq;
    case "retransmit": return "超时重传 DATA " + row.seq;
    case "buffered": return "接收端缓存乱序 DATA " + row.seq;
    case "duplicate": return "接收端去重 DATA " + row.seq;
    case "reorder_delay": return "模拟延后 " + row.kind + " " + row.seq + " · " + row.extra_ms + " ms";
    case "duplicate_fault": return "模拟复制 " + row.kind + " " + row.seq;
    case "bad_packet": return "接收端拒收错误报文";
    case "paused": return "传输暂停";
    case "verified": return row.ok ? "接收端校验通过" : "接收端校验失败";
    case "complete": return "发送端收到校验结果";
    case "listening": return "接收端开始监听";
    default: return row.message || "传输失败";
  }
}

function renderEvents(rows) {
  const signature = JSON.stringify(rows);
  if (signature === lastEvents) return;
  lastEvents = signature;
  const nodes = rows.map((row) => {
    const line = document.createElement("li");
    const stamp = document.createElement("time");
    const label = document.createElement("span");
    stamp.textContent = timeFormat.format(new Date(row.unix_s * 1000));
    label.textContent = eventText(row);
    label.className = row.event;
    line.append(stamp, label);
    return line;
  });
  $("event-list").replaceChildren(...nodes);
  $("empty-events").hidden = !!rows.length;
}

function render() {
  const { file, send, receive, output_directory: directory } = state;
  if (!uploading) {
    text("file-name", file?.name || "选择源文件");
    text("file-meta", file ? format.format(file.size) + " B · 已就绪" : "点击选择或将文件拖到这里");
  }
  const useSender = send.busy || (send.phase !== "idle" && (
    !receive.session || send.session === receive.session || send.last_started >= receive.last_started
  ));
  const active = useSender ? send : receive;
  const session = active.session;
  const total = active.total;
  const confirmed = active.confirmed ?? (active.phase === "complete" ? total ?? 0 : 0);
  const percent = active.phase === "complete" && active.ok ? 100 : total ? confirmed * 100 / total : 0;
  $("progress").value = percent;
  text("percent", Number(percent.toFixed(1)));
  text("bytes", format.format(confirmed) + " / " + (total == null ? "—" : format.format(total)) + " B");
  text("sender-tag", phases[active.phase] || "等待发送");
  $("sender-tag").classList.toggle("active", active.phase === "transferring" || active.phase === "complete");
  text("receiver-tag", receive.busy ? receive.address || phases[receive.phase] : "未监听");
  $("receiver-tag").classList.toggle("active", !!receive.address && receive.busy);
  text("ack", active.ack ?? "—");
  text("offset", active.resume_chunk ?? "—");
  text("current-rto", active.current_rto_ms == null ? "—" : active.current_rto_ms + " ms");
  text("retry", useSender ? send.retransmissions ?? (session ? 0 : "—") : "—");
  text("speed", send.throughput_mib_s?.toFixed(3) ?? "—");
  text("elapsed", send.elapsed_s?.toFixed(3) ?? "—");
  text("source-hash", useSender ? send.sha256 || "—" : receive.expected_sha256 || "—");
  text("received-hash", useSender ? send.receiver_sha256 || (session === receive.session && receive.sha256) || "—" : receive.sha256 || "—");
  const verified = useSender ? send.ok : receive.ok;
  text("verify-tag", verified === true ? "校验一致" : verified === false ? "校验失败" : "待校验");
  $("verify-tag").classList.toggle("active", verified === true);
  $("download").hidden = !receive.ok || !receive.output;
  if (receive.ok && receive.output) $("download").href = "/api/download?name=" + encodeURIComponent(receive.output);
  text("output-path", receive.output ? directory + " / " + receive.output : directory);
  text("session-id", session ? "会话 " + session.slice(0, 8) : "");
  for (const [id, error] of [["sender-error", send.message], ["receiver-error", receive.message]]) {
    text(id, error || "");
    $(id).hidden = !error;
  }
  const traceEvents = renderTransferTrace(active, send, receive);
  const events = [...send.timeline, ...receive.timeline, ...traceEvents]
    .filter((row) => !row.session || row.session === session)
    .sort((a, b) => b.unix_s - a.unix_s).slice(0, 25);
  renderEvents(events);
  buttons();
}

async function refresh() {
  try {
    state = await api("/api/state");
    if (!online) notice();
    online = true;
    render();
  } catch (_) {
    online = false;
    notice("本地服务已断开，请检查启动窗口。");
    buttons();
  }
}

async function act(path, data) {
  if (acting || !online) return;
  acting = true;
  buttons();
  notice();
  try {
    await api(path, data);
    await refresh();
  } catch (error) {
    notice(error.message);
  } finally {
    acting = false;
    buttons();
  }
}

function upload(file) {
  if (!file || fileInput.disabled) return;
  uploading = true;
  buttons();
  notice();
  text("file-name", file.name);
  text("file-meta", "正在载入 0%");
  const request = new XMLHttpRequest();
  request.open("POST", "/api/upload?name=" + encodeURIComponent(file.name));
  request.setRequestHeader("X-Project2", "1");
  request.setRequestHeader("Content-Type", "application/octet-stream");
  request.responseType = "json";
  request.upload.onprogress = (event) => {
    if (event.lengthComputable && event.total) text("file-meta", "正在载入 " + Math.round(100 * event.loaded / event.total) + "%");
  };
  request.onloadend = async () => {
    uploading = false;
    fileInput.value = "";
    await refresh();
    if (request.status !== 201 && online) notice(request.response?.error || "文件载入失败，请重新选择。");
  };
  request.send(file);
}

sendForm.addEventListener("submit", (event) => {
  event.preventDefault();
  act("/api/send", { ...readFields(sendForm), file_id: state?.file?.id });
});
receiveForm.addEventListener("submit", (event) => {
  event.preventDefault();
  act("/api/listen", readFields(receiveForm));
});
$("resume").addEventListener("click", () => {
  if (sendForm.reportValidity()) act("/api/resume", { ...readFields(sendForm), file_id: state?.file?.id });
});
$("pause").addEventListener("click", () => act("/api/pause", {}));
$("stop-listening").addEventListener("click", () => act("/api/stop-listening", {}));
fileInput.addEventListener("change", () => upload(fileInput.files[0]));
dropZone.addEventListener("dragover", (event) => {
  event.preventDefault();
  if (!fileInput.disabled) dropZone.classList.add("drag");
});
dropZone.addEventListener("dragleave", () => dropZone.classList.remove("drag"));
dropZone.addEventListener("drop", (event) => {
  event.preventDefault();
  dropZone.classList.remove("drag");
  upload(event.dataTransfer.files[0]);
});

async function poll() {
  if (!acting) await refresh();
  setTimeout(poll, 380);
}
buttons();
poll();

document.addEventListener("DOMContentLoaded", () => {
  if (document.documentElement.dataset.historyReady === "true") return;
  const showRestart = (event) => {
    event.preventDefault();
    notice("历史功能尚未载入。请关闭旧网页服务，重新运行 Start-Web.cmd，再刷新此页。");
  };
  $("history-link").addEventListener("click", showRestart);
  $("open-current-logs").addEventListener("click", showRestart);
});
