import {PlaybackStats, Ownership} from './playback-state.mjs';

const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
const abortError = () => new DOMException('Aborted', 'AbortError');

export class ApiError extends Error {
  constructor(status, message) { super(message); this.status = status; }
}

async function boundedRequest(url, options, read, timeout = 10000) {
  const controller = new AbortController();
  const abort = () => controller.abort(options.signal?.reason);
  if (options.signal?.aborted) throw abortError();
  options.signal?.addEventListener('abort', abort, {once: true});
  let timedOut = false;
  const timer = setTimeout(() => { timedOut = true; controller.abort(); }, timeout);
  try {
    const response = await fetch(url, {...options, signal: controller.signal});
    if (!response.ok) {
      let detail;
      try { detail = (await response.json()).detail; } catch { detail = `HTTP ${response.status}`; }
      throw new ApiError(response.status, typeof detail === 'string' ? detail : JSON.stringify(detail));
    }
    return await read(response);
  } catch (error) {
    if (timedOut) throw new ApiError(408, '请求超时，请检查节点状态后重试。');
    throw error;
  } finally {
    clearTimeout(timer);
    options.signal?.removeEventListener('abort', abort);
  }
}

export function api(path, options = {}) {
  return boundedRequest(path, {
    ...options, headers: {'Content-Type': 'application/json', ...(options.headers || {})},
  }, response => response.json());
}

function bytes(path, signal) {
  return boundedRequest(path, {signal}, async response => ({
    data: await response.arrayBuffer(), headers: response.headers,
  }), 45000);
}

function append(buffer, data, signal) {
  return new Promise((resolve, reject) => {
    if (signal.aborted) { reject(abortError()); return; }
    const cleanup = () => {
      buffer.removeEventListener('updateend', done);
      buffer.removeEventListener('error', bad);
      signal.removeEventListener('abort', abort);
    };
    const done = () => { cleanup(); resolve(); };
    const bad = () => { cleanup(); reject(Error('视频解码失败，请使用新版 Edge 或 Chrome。')); };
    const abort = () => { cleanup(); reject(abortError()); };
    buffer.addEventListener('updateend', done, {once: true});
    buffer.addEventListener('error', bad, {once: true});
    signal.addEventListener('abort', abort, {once: true});
    try { buffer.appendBuffer(data); } catch (error) { cleanup(); reject(error); }
  });
}

export class Player {
  constructor(video, callbacks, muted = false) {
    this.video = video;
    this.callbacks = callbacks;
    this.muted = muted;
    this.current = null;
    this.ownership = new Ownership();
    video.addEventListener('playing', () => this.current?.stats.playing());
    video.addEventListener('waiting', () => this.current?.stats.waiting(video));
    video.addEventListener('pause', () => this.current?.stats.pausedOrSeeking());
    video.addEventListener('seeking', () => this.current?.stats.pausedOrSeeking());
    video.addEventListener('ended', () => {
      this.current?.stats.end();
      void this.report();
      callbacks.status('放映结束。可以重播，或选择下一个片段。');
    });
    video.addEventListener('timeupdate', () => callbacks.buffer(this.buffered()));
    video.addEventListener('error', () => {
      const ctx = this.current;
      if (ctx && video.error) void this.fail(ctx, Error(`播放器错误 ${video.error.code}，请重新放映。`));
    });
    this.heartbeat = setInterval(() => {
      if (!this.current?.stats.ended) void this.report();
    }, 5000);
    window.addEventListener('pagehide', () => { void this.stop(); });
  }

  get sessionId() { return this.current?.sid; }
  owns(ctx) { return this.current === ctx && this.ownership.owns(ctx.version); }
  buffered() {
    const v = this.video;
    for (let i = 0; i < v.buffered.length; i++) {
      if (v.buffered.start(i) <= v.currentTime + .1 && v.buffered.end(i) >= v.currentTime)
        return Math.max(0, v.buffered.end(i) - v.currentTime);
    }
    return 0;
  }

  async deleteSession(sid) {
    if (!sid) return;
    try {
      await boundedRequest(`/api/sessions/${sid}`, {method: 'DELETE', keepalive: true}, r => r.json(), 3000);
    } catch { /* Server expires unreachable sessions after 120 seconds. */ }
  }

  async release(ctx) {
    if (!ctx) return;
    ctx.abort.abort();
    if (ctx.url) URL.revokeObjectURL(ctx.url);
    await this.deleteSession(ctx.sid);
  }

  async stop() {
    this.ownership.next();
    const old = this.current;
    this.current = null;
    this.video.pause();
    this.video.removeAttribute('src');
    this.video.load();
    await this.release(old);
  }

  async play(film) {
    const version = this.ownership.next();
    const old = this.current;
    this.current = null;
    this.video.pause();
    this.video.removeAttribute('src');
    this.video.load();
    await this.release(old);
    if (!this.ownership.owns(version)) return;
    const ctx = {version, film, abort: new AbortController(), sid: null, url: null,
      stats: new PlaybackStats(), reporting: false};
    this.current = ctx;
    this.callbacks.begin(film);
    // A play action returns promptly. The background transfer owns its errors and cleanup.
    void this.stream(ctx).catch(error => this.fail(ctx, error));
  }

  async fail(ctx, error) {
    if (!this.owns(ctx)) { await this.release(ctx); return; }
    if (error.name === 'AbortError') return;
    this.callbacks.error(error.message || '播放中断，请重新放映。');
    this.current = null;
    this.video.pause();
    await this.release(ctx);
  }

  async report() {
    const ctx = this.current;
    if (!ctx?.sid || !ctx.stats.started) return;
    if (ctx.reporting) { ctx.reportPending = true; return; }
    ctx.reporting = true;
    try {
      await api(`/api/sessions/${ctx.sid}/playback`, {
        method: 'POST', signal: ctx.abort.signal,
        body: JSON.stringify(ctx.stats.snapshot(this.video.currentTime)),
      });
    } catch (error) {
      if (error.status === 404 && this.owns(ctx)) await this.fail(ctx, Error('播放会话已过期，请重新放映。'));
    } finally {
      ctx.reporting = false;
      if (ctx.reportPending && this.owns(ctx)) {
        ctx.reportPending = false;
        void this.report();
      }
    }
  }

  async download(ctx, seq) {
    for (let attempt = 0; attempt < 3; attempt++) {
      if (!this.owns(ctx)) throw abortError();
      try {
        const begin = performance.now();
        const result = await bytes(`/api/sessions/${ctx.sid}/segments/${seq}`, ctx.abort.signal);
        result.elapsed = performance.now() - begin;
        const digest = await crypto.subtle.digest('SHA-256', result.data);
        const hex = [...new Uint8Array(digest)].map(b => b.toString(16).padStart(2, '0')).join('');
        if (hex !== result.headers.get('X-SHA256')) throw new ApiError(502, '分片校验失败，正在重试。');
        return result;
      } catch (error) {
        if (error.name === 'AbortError' || (error.status && ![408, 409, 502, 503].includes(error.status)) || attempt === 2)
          throw error;
        this.callbacks.status(`分片暂未取得，正在重试（${attempt + 1}/2）…`);
        await sleep(400 * (attempt + 1));
        // A fully sent response may have been lost before feedback. Re-fetch the same sequence.
        try { await api(`/api/sessions/${ctx.sid}/cancel`, {method: 'POST', signal: ctx.abort.signal}); }
        catch (cancelError) { if (cancelError.name === 'AbortError') throw cancelError; }
      }
    }
  }

  async acknowledge(ctx, payload) {
    for (let attempt = 0; attempt < 3; attempt++) {
      try {
        return await api(`/api/sessions/${ctx.sid}/feedback`, {
          method: 'POST', signal: ctx.abort.signal, body: JSON.stringify(payload),
        });
      } catch (error) {
        const retry = !error.status || error.status === 408 || error.message.includes('TRANSFER_NOT_COMPLETE');
        if (error.name === 'AbortError' || !retry || attempt === 2) throw error;
        await sleep(150 * (attempt + 1));
      }
    }
  }

  async stream(ctx) {
    const {film} = ctx, signal = ctx.abort.signal;
    if (!window.MediaSource || !MediaSource.isTypeSupported(film.mime))
      throw Error('当前浏览器不支持此分片格式，请用桌面版 Edge / Chrome 打开。');
    // Do not abort session creation: retain a late ID so it can be explicitly closed.
    const opened = await api('/api/sessions', {method: 'POST', body: JSON.stringify({content_id: film.id,
      quality_mode: this.callbacks.qualityMode?.() || 'auto'})});
    ctx.sid = opened.session_id;
    if (!this.owns(ctx)) { await this.deleteSession(ctx.sid); return; }
    const media = new MediaSource();
    ctx.url = URL.createObjectURL(media);
    this.video.src = ctx.url;
    this.video.muted = this.muted;
    await new Promise((resolve, reject) => {
      const cleanup = () => { media.removeEventListener('sourceopen', ready); signal.removeEventListener('abort', abort); };
      const ready = () => { cleanup(); resolve(); };
      const abort = () => { cleanup(); reject(abortError()); };
      media.addEventListener('sourceopen', ready, {once: true});
      signal.addEventListener('abort', abort, {once: true});
    });
    const buffer = media.addSourceBuffer(film.mime);
    let previous = null;
    for (let seq = 0; seq < film.segments; seq++) {
      while (this.owns(ctx) && this.buffered() > 12) await sleep(150);
      if (!this.owns(ctx)) return;
      const chunk = await this.download(ctx, seq);
      if (!this.owns(ctx)) return;
      const quality = chunk.headers.get('X-Quality');
      if (previous !== quality) {
        const init = await bytes(`/api/sessions/${ctx.sid}/init/${quality}`, signal);
        await append(buffer, init.data, signal);
        previous = quality;
      }
      await append(buffer, chunk.data, signal);
      if (seq === 0) {
        try { await this.video.play(); }
        catch { if (this.owns(ctx)) this.callbacks.status('点击视频播放按钮继续。'); }
      }
      if (!this.owns(ctx)) return;
      const {ended, ...telemetry} = ctx.stats.snapshot(this.video.currentTime);
      const reply = await this.acknowledge(ctx, {
        ...telemetry, request_id: chunk.headers.get('X-Request-ID'),
        bytes_received: chunk.data.byteLength, elapsed_ms: chunk.elapsed, buffer_seconds: this.buffered(),
      });
      if (!this.owns(ctx)) return;
      this.callbacks.segment({film, sid: ctx.sid, seq, quality, reply, bytes: chunk.data.byteLength,
        elapsed: chunk.elapsed, node: chunk.headers.get('X-Node'), cache: chunk.headers.get('X-Cache')});
    }
    if (this.owns(ctx) && media.readyState === 'open') {
      media.endOfStream();
      this.callbacks.status('全部分片已取得，可完整播放。');
    }
  }
}
