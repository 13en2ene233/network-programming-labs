"use strict";

(() => {
  const dateFormat = new Intl.DateTimeFormat("zh-CN", {dateStyle: "short", timeStyle: "medium"});
  const historyList = $("history-list");
  const logSource = $("log-source");
  const logFilter = $("log-filter");
  let offset = 0;
  let previousHistory = [];
  let historyData;
  let selected;
  let currentRequested = false;
  let historyRequest = 0;
  let logRequest = 0;
  let logCursors = [null];

  const timestamp = (seconds) => dateFormat.format(new Date(seconds * 1000));
  const phaseLabel = (phase) => phase === "incomplete" ? "未完成" : phases[phase] || "未知";
  const roleLabel = (name) => name.startsWith("send-") ? "发送端" : "接收端";

  function renderHistoryList() {
    const records = historyData?.items || [];
    historyList.replaceChildren(...records.map((item) => {
      const li = document.createElement("li");
      const button = document.createElement("button");
      const name = document.createElement("span");
      const line = document.createElement("span");
      button.type = "button";
      button.setAttribute("aria-pressed", String(item.session === selected?.session));
      name.className = "session-name";
      name.textContent = item.name || "未命名文件";
      line.className = "session-line";
      line.textContent = timestamp(item.updated) + " · " + phaseLabel(item.phase) + " · " + item.session.slice(0, 8);
      button.append(name, line);
      button.addEventListener("click", () => selectSession(item));
      li.append(button);
      return li;
    }));
  }

  function renderDetail() {
    $("session-detail").hidden = !selected;
    if (!selected) return;
    text("detail-phase", phaseLabel(selected.phase));
    $("detail-phase").classList.toggle("active", selected.phase === "complete");
    const rows = [
      ["文件名", selected.name || "—", true],
      ["开始时间", timestamp(selected.started)],
      ["文件大小", selected.total == null ? "—" : format.format(selected.total) + " B"],
      ["累计重传", format.format(selected.retransmissions) + " 次"],
      ["完成轮耗时", selected.elapsed_s == null ? "—" : selected.elapsed_s.toFixed(3) + " s"],
      ["完成轮吞吐量", selected.throughput_mib_s == null ? "—" : selected.throughput_mib_s.toFixed(3) + " MiB/s"],
      ["续传起点", selected.resume_chunk ?? "—"],
      ["RTO 模式", selected.rto_mode ? (selected.rto_mode === "adaptive" ? "自适应" : "固定") : "—"],
      ["最终 RTO", selected.current_rto_ms == null ? "—" : selected.current_rto_ms + " ms"],
      ["SHA-256 校验", selected.ok === true ? "一致" : selected.ok === false ? "不一致" : "待校验"],
      ["会话 ID", selected.session, true],
    ];
    $("history-detail").replaceChildren(...rows.map(([label, value, wide]) => {
      const row = document.createElement("div");
      const term = document.createElement("dt");
      const detail = document.createElement("dd");
      if (wide) row.className = "wide";
      term.textContent = label;
      detail.textContent = value;
      row.append(term, detail);
      return row;
    }));
  }

  function setSources(preferred) {
    const metadata = new Map((historyData?.sources || []).map((source) => [source.file, source]));
    const names = selected?.logs || [...metadata.keys()];
    logSource.replaceChildren(...names.map((name) => {
      const option = document.createElement("option");
      const source = metadata.get(name);
      option.value = name;
      option.textContent = roleLabel(name) + " · " + (source ? timestamp(source.updated) + " · " : "") + name;
      return option;
    }));
    if (names.includes(preferred)) logSource.value = preferred;
    logSource.disabled = !names.length;
    $("log-scope").hidden = !selected;
    $("all-logs").hidden = !selected;
  }

  function selectSession(item, preferred) {
    selected = item;
    logFilter.checked = !!item;
    renderHistoryList();
    renderDetail();
    setSources(preferred);
    firstLogPage();
  }

  async function loadHistory() {
    const request = ++historyRequest;
    const preferred = logSource.value;
    $("refresh-history").disabled = true;
    $("history-prev").disabled = true;
    $("history-next").disabled = true;
    text("history-state", "正在读取传输历史…");
    try {
      const data = await api("/api/history?offset=" + offset);
      if (request !== historyRequest) return;
      historyData = data;
      const active = state?.send.session ? state.send : state?.receive;
      const session = currentRequested ? active?.session : selected?.session;
      const item = data.items.find((record) => record.session === session);
      const source = currentRequested ? active?.log || state?.send.log : preferred;
      if (currentRequested || !selected || item) {
        selectSession(item || (!currentRequested && !selected ? data.items[0] : undefined), source);
      } else {
        renderHistoryList();
      }
      currentRequested = false;
      text("history-state", data.total
        ? "显示 " + (offset + 1) + "–" + (offset + data.items.length) + "，共 " + data.total + " 个会话"
        : "暂无传输会话。可在右侧查看监听和错误日志。");
      $("history-prev").disabled = !previousHistory.length;
      $("history-next").disabled = data.next_offset == null;
    } catch (error) {
      if (request === historyRequest) text("history-state", error.message);
    } finally {
      if (request === historyRequest) $("refresh-history").disabled = false;
    }
  }

  async function loadLog() {
    const request = ++logRequest;
    const file = logSource.value;
    const cursors = logCursors;
    const list = $("log-rows");
    $("log-prev").disabled = true;
    $("log-next").disabled = true;
    list.replaceChildren();
    if (!file) {
      text("log-state", "暂无可用日志文件。");
      return;
    }
    const query = new URLSearchParams({file});
    const cursor = cursors.at(-1);
    if (cursor != null) query.set("offset", cursor);
    if (logFilter.checked && selected) query.set("session", selected.session);
    text("log-state", "正在读取日志…");
    try {
      const result = await api("/api/log?" + query);
      if (request !== logRequest) return;
      list.replaceChildren(...result.rows.map((row) => {
        const li = document.createElement("li");
        const when = document.createElement("time");
        const raw = document.createElement("code");
        when.textContent = timestamp(row.unix_s) + " · " + row.event;
        raw.textContent = JSON.stringify(row);
        li.append(when, raw);
        return li;
      }));
      list.scrollTop = 0;
      const description = result.rows.length ? "本页 " + result.rows.length + " 条" : "本页暂无匹配记录";
      text("log-state", "第 " + cursors.length + " 页 · " + description);
      $("log-prev").disabled = cursors.length < 2;
      $("log-next").disabled = result.next_offset == null;
      $("log-next").onclick = () => {
        logCursors.push(result.next_offset);
        loadLog();
      };
    } catch (error) {
      if (request !== logRequest) return;
      text("log-state", error.message);
      $("log-prev").disabled = cursors.length < 2;
    }
  }

  function firstLogPage() {
    logCursors = [null];
    loadLog();
  }

  function showView() {
    const history = location.hash === "#history";
    $("history-view").hidden = !history;
    $("transfer-view").hidden = history;
    $("history-link").setAttribute("aria-current", history ? "page" : "false");
    $("transfer-link").setAttribute("aria-current", history ? "false" : "page");
    if (history) loadHistory();
  }

  $("open-current-logs").addEventListener("click", () => {
    currentRequested = true;
    offset = 0;
    previousHistory = [];
    if (location.hash === "#history") loadHistory();
    else location.hash = "history";
  });
  $("refresh-history").addEventListener("click", () => {
    offset = 0;
    previousHistory = [];
    loadHistory();
  });
  $("history-next").addEventListener("click", () => {
    if (historyData?.next_offset == null) return;
    previousHistory.push(offset);
    offset = historyData.next_offset;
    selected = undefined;
    loadHistory();
  });
  $("history-prev").addEventListener("click", () => {
    offset = previousHistory.pop() ?? 0;
    selected = undefined;
    loadHistory();
  });
  $("all-logs").addEventListener("click", () => selectSession(undefined, logSource.value));
  $("log-prev").addEventListener("click", () => {
    if (logCursors.length > 1) logCursors.pop();
    loadLog();
  });
  logSource.addEventListener("change", firstLogPage);
  logFilter.addEventListener("change", firstLogPage);
  window.addEventListener("hashchange", showView);
  showView();
  document.documentElement.dataset.historyReady = "true";
})();
