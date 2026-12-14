const TOKEN_KEY = 'pixel-quiz-session';
const publicTypes = new Set(['LOGIN', 'REGISTER', 'RESUME', 'PONG']);
function uuid() {
  if (crypto.randomUUID) return crypto.randomUUID();
  const a = crypto.getRandomValues(new Uint8Array(16));
  a[6] = (a[6] & 15) | 64; a[8] = (a[8] & 63) | 128;
  const h = [...a].map(x => x.toString(16).padStart(2, '0')).join('');
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`;
}
export class QuizConnection extends EventTarget {
  constructor() {
    super();
    this.socket = null; this.session = null; this.seq = 1;
    this.pending = new Map(); this.events = new Set();
    this.status = 'connecting'; this.stopped = false; this.retry = 0;
    this.token = sessionStorage.getItem(TOKEN_KEY);
  }
  emit(name, detail) { this.dispatchEvent(new CustomEvent(name, { detail })); }
  setStatus(status) { this.status = status; this.emit('status', status); }
  connect() {
    if (this.socket && [WebSocket.CONNECTING, WebSocket.OPEN].includes(this.socket.readyState)) return;
    this.stopped = false;
    this.setStatus(this.token ? 'reconnecting' : 'connecting');
    const protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
    const socket = new WebSocket(`${protocol}//${location.host}/ws`);
    this.socket = socket;
    socket.addEventListener('open', async () => {
      if (socket !== this.socket) return;
      this.retry = 0;
      if (this.token) {
        this.setStatus('restoring');
        try {
          await this.request('RESUME', { token: this.token }, true);
          for (const request of this.pending.values()) if (!publicTypes.has(request.envelope.type)) this.sendPending(request);
        } catch (error) {
          if (socket.readyState !== WebSocket.OPEN) return;
          this.clearSession(); this.emit('expired', error.message || '登录已失效，请重新登录。');
        }
      }
      if (socket.readyState === WebSocket.OPEN) this.setStatus('online');
    });
    socket.addEventListener('message', event => this.receive(event.data));
    socket.addEventListener('error', () => { /* close provides the reconnect path */ });
    socket.addEventListener('close', () => {
      if (socket !== this.socket) return;
      for (const [id, request] of this.pending) {
        clearTimeout(request.timer);
        if (publicTypes.has(request.envelope.type) || !this.token) {
          request.reject(new Error('连接已断开，请重试。')); this.pending.delete(id);
        }
      }
      if (this.stopped) { this.setStatus('offline'); return; }
      this.setStatus('reconnecting');
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = setTimeout(() => this.connect(), Math.min(8000, 750 * 2 ** this.retry++));
    });
  }
  request(type, payload = {}, internal = false) {
    if (this.socket?.readyState !== WebSocket.OPEN || (!internal && this.status !== 'online')) return Promise.reject(new Error('正在连接，请稍候再试。'));
    if (!publicTypes.has(type) && !this.session) return Promise.reject(new Error('请先登录。'));
    const envelope = { version: 1, type, request_id: uuid(), payload };
    if (!publicTypes.has(type)) Object.assign(envelope, { session_id: this.session, seq: this.seq++ });
    return new Promise((resolve, reject) => {
      const request = { envelope, resolve, reject, attempts: 0, timer: null };
      this.pending.set(envelope.request_id, request); this.sendPending(request);
    });
  }
  sendPending(request) {
    if (this.socket?.readyState !== WebSocket.OPEN) return;
    clearTimeout(request.timer);
    this.socket.send(JSON.stringify(request.envelope));
    request.attempts++;
    request.timer = setTimeout(() => {
      if (!this.pending.has(request.envelope.request_id)) return;
      if (request.attempts < 3 && this.socket?.readyState === WebSocket.OPEN) this.sendPending(request);
      else {
        this.pending.delete(request.envelope.request_id);
        request.reject(new Error('响应超时，正在重新同步房间。'));
        if (this.session) this.emit('resync');
      }
    }, 6000);
  }
  receive(raw) {
    let packet;
    try { packet = JSON.parse(raw); } catch { return; }
    if (packet.type === 'PING') {
      this.socket?.send(JSON.stringify({ version: 1, type: 'PONG', request_id: uuid(), payload: { nonce: packet.nonce } }));
      return;
    }
    if (packet.type === 'RESPONSE') {
      const pending = this.pending.get(packet.request_id);
      if (!pending) return;
      this.pending.delete(packet.request_id); clearTimeout(pending.timer);
      if (packet.ok) {
        const data = packet.data;
        if (['LOGIN', 'RESUME'].includes(pending.envelope.type)) {
          this.session = data.session_id; this.token = data.token;
          this.seq = Math.max(data.next_seq, ...[...this.pending.values()].filter(p => !publicTypes.has(p.envelope.type)).map(p => p.envelope.seq + 1));
          sessionStorage.setItem(TOKEN_KEY, data.token); this.emit('authenticated', data);
        }
        pending.resolve(data);
      } else {
        const error = Object.assign(new Error(packet.error?.message || '请求未完成。'), { code: packet.error?.code });
        pending.reject(error);
        if (/STALE|OUT_OF_ORDER|SEQ|ROUND_MISMATCH|REQUEST_CONFLICT/.test(error.code || '')) this.emit('resync', error);
        if (/SESSION_EXPIRED|AUTH_REQUIRED|INVALID_SESSION/.test(error.code || '') && this.session) this.emit('expired', error.message);
      }
      return;
    }
    if (packet.type === 'EVENT') {
      if (packet.event_id && this.events.has(packet.event_id)) return;
      if (packet.event_id) this.events.add(packet.event_id);
      if (this.events.size > 1200) this.events.delete(this.events.values().next().value);
      this.emit('event', packet);
    }
  }
  clearSession() {
    this.session = null; this.token = null; this.seq = 1;
    sessionStorage.removeItem(TOKEN_KEY);
    for (const pending of this.pending.values()) { clearTimeout(pending.timer); pending.reject(new Error('登录已结束。')); }
    this.pending.clear();
  }
  async logout() {
    try { await this.request('LOGOUT'); } finally {
      this.clearSession(); this.stopped = true; clearTimeout(this.reconnectTimer); this.socket?.close();
      this.socket = null; this.connect();
    }
  }
}
