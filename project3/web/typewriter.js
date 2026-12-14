(() => {
  'use strict';
  const examples = [
    'print("hello world")',
    'name = "Checode"',
    'print(f"Hello, {name}!")',
    'result = sum([1, 2, 3])',
    'assert 2 + 2 == 4'
  ];
  const stage = document.querySelector('.code-stage');
  const target = document.querySelector('#typed-code');
  const counter = document.querySelector('#code-position');
  const status = document.querySelector('#typing-status');
  const toggle = document.querySelector('#typing-toggle');
  const reduced = matchMedia('(prefers-reduced-motion: reduce)');
  let index = 0, length = 0, deleting = false, timer = null, paused = reduced.matches;
  // Render only text nodes, including partial strings; never execute snippets.
  function paint() {
    const text = examples[index].slice(0, length);
    const fragment = document.createDocumentFragment();
    const tokens = /("[^"\n]*(?:"|$)|'[^'\n]*(?:'|$)|\b(?:print|sum)\b|\b(?:assert|for|in|def|return)\b|\b\d+\b)/g;
    let last = 0;
    for (const m of text.matchAll(tokens)) {
      fragment.append(document.createTextNode(text.slice(last, m.index)));
      const span = document.createElement('span');
      span.className = /^['"]/.test(m[0]) ? 'syntax-string' : /^\d/.test(m[0]) ? 'syntax-number' : /^(print|sum)$/.test(m[0]) ? 'syntax-builtin' : 'syntax-keyword';
      span.textContent = m[0]; fragment.append(span); last = m.index + m[0].length;
    }
    fragment.append(document.createTextNode(text.slice(last)));
    target.replaceChildren(fragment);
    counter.textContent = `Ln 1, Col ${length + 1}`;
    status.textContent = paused ? '已暂停 · 仅动效演示' : deleting ? '正在删除 · 仅动效演示' : length === examples[index].length ? '输入完成 · 仅动效演示' : '正在输入 · 仅动效演示';
    stage.classList.toggle('paused', paused);
    toggle.textContent = paused ? '播放动效' : '暂停动效';
    toggle.setAttribute('aria-pressed', String(paused));
  }
  function schedule(ms) {
    clearTimeout(timer);
    if (!paused && !document.hidden) timer = setTimeout(step, ms);
  }
  function step() {
    if (paused || document.hidden) return;
    if (deleting) {
      length = Math.max(0, length - 1);
      if (!length) { deleting = false; index = (index + 1) % examples.length; paint(); schedule(500); return; }
      paint(); schedule(43); return;
    }
    length++;
    paint();
    if (length === examples[index].length) { deleting = true; schedule(2100); }
    else schedule(/[ (",=]/.test(examples[index][length - 1]) ? 160 : 95);
  }
  toggle.addEventListener('click', () => { paused = !paused; paint(); schedule(250); });
  document.addEventListener('visibilitychange', () => { clearTimeout(timer); if (!document.hidden) schedule(350); });
  reduced.addEventListener('change', e => {
    paused = e.matches;
    if (paused) { index = 0; length = examples[0].length; deleting = true; }
    paint(); schedule(500);
  });
  window.addEventListener('pagehide', () => clearTimeout(timer));
  if (paused) { length = examples[0].length; deleting = true; }
  paint(); schedule(600);
})();
