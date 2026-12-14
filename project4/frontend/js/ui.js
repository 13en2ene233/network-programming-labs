// User-controlled text is always assigned via textContent, never parsed as HTML.
export function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === null || value === undefined || value === false) continue;
    if (key === 'class') node.className = value;
    else if (key === 'text') node.textContent = value;
    else if (key.startsWith('on')) node.addEventListener(key.slice(2).toLowerCase(), value);
    else if (key === 'dataset') Object.assign(node.dataset, value);
    else if (key === 'style') Object.assign(node.style, value);
    else if (key in node && !key.startsWith('aria')) node[key] = value;
    else node.setAttribute(key, value === true ? '' : value);
  }
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}
export function button(text, action, kind = '', props = {}) {
  return el('button', { type: 'button', class: `button ${kind}`, text, onClick: action, ...props });
}
export function field(label, input, hint = '') {
  const id = input.id || `field-${Math.random().toString(36).slice(2)}`;
  input.id = id;
  const hintNode = hint ? el('small', { id: `${id}-hint`, class: 'field-hint', text: hint }) : null;
  if (hintNode) input.setAttribute('aria-describedby', hintNode.id);
  return el('div', { class: 'field' }, el('label', { htmlFor: id, text: label }), input, hintNode);
}
export function input(name, props = {}) { return el('input', { name, ...props }); }
export function select(name, choices, value, props = {}) {
  const s = el('select', { name, ...props }, choices.map(([v, label]) => el('option', { value: v, text: label })));
  s.value = value;
  return s;
}
export function empty(title, detail = '', art = false) {
  return el('div', { class: 'empty-state' }, art && el('img', { class: 'empty-art', src: '/assets/knowledge-art.png', alt: '' }), el('h3', { text: title }), detail && el('p', { text: detail }));
}
export function avatar(user, small = false) {
  const name = user?.nickname || '玩家';
  let hash = 0;
  for (const char of user?.id || name) hash = (hash * 31 + char.charCodeAt(0)) >>> 0;
  return el('span', { class: `avatar ${small ? 'small' : ''} tone-${hash % 5}`, text: [...name][0], 'aria-hidden': 'true' });
}
export function modeName(mode) { return mode === 'manual' ? '人工主持' : '自动竞赛'; }
export function statusName(status) { return ({ RUNNING: '进行中', COMPLETED: '已完成', INTERRUPTED: '已中断', WAITING: '等待加入', waiting: '等待加入', playing: '进行中' })[status] || '等待加入'; }
export function dateText(value) {
  if (!value) return '—';
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? '—' : d.toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' });
}
export function toast(message, tone = '') {
  const item = el('div', { class: `toast ${tone}`, text: message });
  document.querySelector('#toasts').append(item);
  setTimeout(() => item.remove(), 4800);
}
export function dialog(title, content, options = {}) {
  const prior = document.activeElement;
  const d = el('dialog', { class: `dialog ${options.class || ''}`, 'aria-label': title });
  const close = () => d.close();
  d.append(el('div', { class: 'dialog-heading' }, el('h2', { text: title }), button('×', close, 'icon-button', { 'aria-label': '关闭弹窗' })), content);
  d.addEventListener('click', event => { if (event.target === d) { const r = d.getBoundingClientRect(); if (event.clientX < r.left || event.clientX > r.right || event.clientY < r.top || event.clientY > r.bottom) close(); } });
  d.addEventListener('close', () => { d.remove(); if (prior?.isConnected) prior.focus(); options.onClose?.(); }, { once: true });
  document.body.append(d);
  d.showModal();
  return { node: d, close };
}
export async function busy(control, task) {
  if (control.disabled) return;
  const before = control.textContent;
  control.disabled = true;
  control.classList.add('is-busy');
  try { return await task(); }
  catch (error) { toast(error.message || '操作未完成，请重试。', 'error'); }
  finally { control.disabled = false; control.classList.remove('is-busy'); if (control.textContent === '处理中…') control.textContent = before; }
}
export function pager(offset, limit, total, action) {
  return el('div', { class: 'pager' }, button('← 上一页', () => action(Math.max(0, offset - limit)), 'subtle', { disabled: offset <= 0 }), el('span', { text: total ? `第 ${offset + 1}–${Math.min(offset + limit, total)} 条 · 共 ${total} 条` : '暂无记录' }), button('下一页 →', () => action(offset + limit), 'subtle', { disabled: offset + limit >= total }));
}
export function pageHeading(title, subtitle, action) {
  return el('div', { class: 'page-heading' }, el('div', {}, el('h1', { text: title }), subtitle && el('p', { text: subtitle })), action);
}
export function categoryChoices(categories) { return [['', '全部分类'], ...(categories || []).map(c => [c, c])]; }
