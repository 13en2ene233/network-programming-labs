import {Player, api} from './player.mjs';
const $ = id => document.getElementById(id);
const mini = new URLSearchParams(location.search).has('mini');
if (mini) document.body.classList.add('mini');
const safe = s => String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const mbps = n => n ? `${(n / 1e6).toFixed(2)} Mbps` : '—';
const label = q => q === 'high' ? '360p' : '240p';
let catalog = [], selected = null, token = '', clientLaunch = 0;
const status = message => { $('player-status').textContent = message; };

function choose(film) {
  selected = film;
  $('player').poster = film.poster;
  $('film-title').textContent = film.title;
  $('description').textContent = film.description;
  $('overlay').querySelector('h2').textContent = film.title;
  $('content-id').value = film.id;
  $('progress').textContent = `0 / ${film.segments}`;
  $('segment-strip').innerHTML = Array.from({length: film.segments}, () => '<i></i>').join('');
  $('quality').textContent = $('speed').textContent = $('source').textContent = '—';
  $('buffer').textContent = '0.0 s';
  $('screen-label').textContent = '等待放映';
}

const player = new Player($('player'), {
  qualityMode: () => $('quality-mode').value,
  begin(film) { choose(film); $('overlay').style.display = 'none'; status('正在建立放映会话…'); },
  status,
  buffer(seconds) { $('buffer').textContent = seconds.toFixed(1) + ' s'; },
  error(message) { status(message); $('screen-label').textContent = '播放暂时中断 · 可重新放映'; },
  segment({film, sid, seq, quality, reply, bytes, elapsed, node, cache}) {
    $('quality').textContent = label(quality);
    $('speed').textContent = mbps(bytes * 8000 / elapsed);
    $('source').textContent = `${node === 'node-a' ? '节点 A' : '节点 B'} / ${cache === 'HIT' ? '缓存' : cache === 'COALESCED' ? '合并' : '回源'}`;
    $('progress').textContent = `${seq + 1} / ${film.segments}`;
    $('segment-strip').children[seq].className = cache === 'HIT' ? 'done cached' : 'done';
    $('screen-label').textContent = `${sid.slice(0,6)} · ${label(quality)} · ${cache}`;
    status(`第 ${seq + 1} 片已抵达 · 下一片 ${label(reply.quality)}`);
  },
}, mini);

async function closeClients() {
  const frames = [...$('client-grid').children];
  await Promise.allSettled(frames.map(f => f.contentWindow?.stopFrame?.()));
  for (const frame of frames) frame.remove();
}
async function start(film = selected) {
  if (!film) return;
  const version = ++clientLaunch;
  await closeClients();
  if (version === clientLaunch) await player.play(film);
}
async function control(path, body = {}) {
  if (!token) throw Error('实验控制仅限本机访问。');
  try { return await api(path, {method: 'POST', headers: {'X-Admin-Token': token}, body: JSON.stringify(body)}); }
  catch (error) {
    if (error.status !== 403) throw error;
    token = (await api('/api/control-token')).token;
    return api(path, {method: 'POST', headers: {'X-Admin-Token': token}, body: JSON.stringify(body)});
  }
}

function renderMetrics(m) {
  $('connection').textContent = '本地服务在线';
  $('sessions-count').textContent = m.sessions.filter(s => !s.ended).length;
  const total = m.cache.hits + m.cache.misses;
  $('cache-rate').textContent = total ? Math.round(m.cache.hits / total * 100) + '%' : '—';
  $('cache-size').textContent = (m.cache.size / 1048576).toFixed(1) + ' MB';
  $('inflight').textContent = m.origin_inflight;
  $('nodes').innerHTML = m.nodes.map(n => `<div class="node"><div class="node-id">${n.id === 'node-a' ? 'NODE A' : 'NODE B'}<small>请求 ${n.requests} · 在途 ${n.active} · 失败 ${n.failures}</small></div><span class="node-status ${n.healthy ? '' : 'off'}">${n.healthy ? '● 正常服务' : '○ 不可用'}</span><button data-node="${n.id}" data-enabled="${!n.healthy}">${n.healthy ? '模拟停机' : '恢复服务'}</button></div>`).join('');
  const select = $('session-select'), old = select.value;
  if (document.activeElement !== select) {
    select.innerHTML = m.sessions.filter(s => !s.ended).map(s => `<option value="${safe(s.id)}">${safe(s.id.slice(0,8))}${s.id === player.sessionId ? ' · 当前放映' : ''}</option>`).join('');
    if (m.sessions.some(s => s.id === old && !s.ended)) select.value = old;
  }
  $('session-table').innerHTML = m.sessions.length ? m.sessions.map(s => {
    const film = catalog.find(f => f.id === s.content_id);
    return `<tr><td>${safe(s.id.slice(0,8))}${s.ended ? ' · 已结束' : ''}</td><td>${safe(s.content_id)}</td><td>${s.next_seq} / ${film?.segments ?? '—'}</td><td>${label(s.last_quality || s.quality)} · ${s.quality_mode === 'auto' ? '自动' : '固定 ' + label(s.quality_mode)}</td><td>${mbps(s.last_throughput)}</td><td>${s.limit_kbps ? s.limit_kbps + ' Kbps' : '不限速'}</td><td>${s.switches}</td><td>${s.stalls}</td></tr>`;
  }).join('') : '<tr><td colspan="8">尚无播放会话，点击开始放映。</td></tr>';
  $('events').innerHTML = m.events.slice(-14).reverse().map(e => `<div>${safe(new Date(e.time).toLocaleTimeString())}　${safe(e.event)}　${safe(e.session?.slice(0,8) || e.node || '')}　${safe(e.quality || '')} ${safe(e.cache || '')} ${e.seq !== undefined ? '#' + e.seq : ''} ${e.elapsed_ms !== undefined ? Number(e.elapsed_ms).toFixed(1) + ' ms' : ''} ${safe(e.error || '')}</div>`).join('');
}
async function action(fn) {
  try { await fn(); $('lab-message').textContent = '操作已生效。'; renderMetrics(await api('/api/metrics')); }
  catch (error) { $('lab-message').textContent = error.message; }
}
$('play').onclick = () => start();
$('restart').onclick = () => start();
$('content-form').onsubmit = async event => {
  event.preventDefault(); $('content-error').textContent = '';
  try {
    const film = await api('/api/content/' + encodeURIComponent($('content-id').value.trim()));
    await start(film); $('screening').scrollIntoView();
  } catch (error) { $('content-error').textContent = error.message; }
};
$('nodes').onclick = event => {
  const b = event.target.closest('button[data-node]');
  if (b) void action(() => control('/api/control/nodes/' + b.dataset.node, {enabled: b.dataset.enabled === 'true', delay_ms: 0}));
};
$('clear-cache').onclick = () => action(() => control('/api/control/cache/clear'));
$('strategy').onchange = () => action(() => control('/api/control/strategy', {name: $('strategy').value}));
$('apply-limit').onclick = () => action(() => {
  if (!$('session-select').value) throw Error('请先开始一次放映。');
  return control(`/api/control/sessions/${$('session-select').value}/limit`, {kbps: Number($('limit').value)});
});

$('quality-mode').onchange = async () => {
  const select = $('quality-mode');
  select.disabled = true;
  try {
    if (player.sessionId) await control(`/api/control/sessions/${player.sessionId}/quality`, {mode: select.value});
    $('quality-hint').textContent = player.sessionId
      ? '已设置：下一次分片请求生效；已缓冲画面保持原画质。全部下载完后请重播。'
      : '已设置：开始放映时使用所选画质。';
  } catch (error) { $('quality-hint').textContent = error.message; }
  finally { select.disabled = false; }
};
$('apply-quality').onclick = () => action(async () => {
  const sid = $('session-select').value;
  if (!sid) throw Error('请先开始一次放映。');
  await control(`/api/control/sessions/${sid}/quality`, {mode: $('client-quality').value});
  if (sid === player.sessionId) $('quality-mode').value = $('client-quality').value;
});
document.querySelectorAll('[data-clients]').forEach(button => button.onclick = async () => {
  const version = ++clientLaunch;
  await player.stop(); await closeClients();
  if (version !== clientLaunch) return;
  choose(selected); $('overlay').style.display = 'flex'; status('主放映已停止，下方客户端独立播放。');
  for (let i = 0; i < Number(button.dataset.clients); i++) {
    const frame = document.createElement('iframe');
    frame.src = `/?mini=1&autoplay=1&client=${i}`;
    frame.title = `独立播放客户端 ${i + 1}`; frame.allow = 'autoplay';
    $('client-grid').append(frame);
  }
  $('lab-message').textContent = `已创建 ${button.dataset.clients} 个真实播放器；全部默认静音。`;
});
$('close-clients').onclick = async () => { ++clientLaunch; await closeClients(); $('lab-message').textContent = '并发客户端已关闭。'; };
window.stopFrame = () => player.stop();

async function init() {
  try {
    catalog = await api('/api/catalog'); choose(catalog[0]);
    $('films').innerHTML = catalog.map((film,i) => `<button class="film-card" data-film="${i}" aria-label="播放${safe(film.title)}"><div class="film-image"><img src="${safe(film.poster)}" alt="${safe(film.title)}电影画面"><span>01:04</span></div><div class="film-caption"><h3>${safe(film.title)}</h3><span>0${i + 1} / BBB</span></div><p>${safe(film.description)}</p></button>`).join('');
    document.querySelectorAll('[data-film]').forEach(button => button.onclick = () => {
      void start(catalog[Number(button.dataset.film)]); $('screening').scrollIntoView();
    });
    try { token = (await api('/api/control-token')).token; } catch { /* Optional local controls. */ }
    const sources = await api('/api/sources');
    $('official-sources').innerHTML = sources.map(s => `<a href="${safe(s.url)}" target="_blank" rel="noopener"><strong>${safe(s.platform)}</strong><span>${safe(s.title)} ↗</span></a>`).join('');
    if (mini) { await start(); return; }
    async function poll() {
      try { renderMetrics(await api('/api/metrics')); } catch { $('connection').textContent = '服务连接中断'; }
      setTimeout(poll,1200);
    }
    void poll();
  } catch (error) { status(error.message); }
}
void init();
