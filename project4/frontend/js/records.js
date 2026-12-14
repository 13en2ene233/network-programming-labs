import { el, button, field, input, select, empty, modeName, statusName, dateText, dialog, busy, pager, pageHeading, toast, avatar } from './ui.js';

const outcomeName = value => ({ correct: '答对', wrong: '答错', timeout: '答题超时', disconnected: '掉线', left: '离开房间', question_timeout: '本题时间到', no_eligible_players: '无人可继续抢答', finished: '全部题目完成' })[value] || value || '—';

export async function historyPage(app, container) {
  const data = await app.connection.request('HISTORY');
  const summary = data.summary;
  container.replaceChildren(pageHeading('我的战绩', '每一场认真作答，都值得记录。', button('刷新战绩', () => app.navigate('history'), 'outline')));
  container.append(el('div', { class: 'stats-strip' }, [['完成场次', summary.matches], ['获胜场次', summary.wins], ['累计积分', summary.points], ['作答正确率', `${summary.accuracy}%`]].map(([title, value]) => el('div', {}, el('span', { text: title }), el('strong', { class: 'pixel', text: value })))));
  const records = el('section', { class: 'panel history-panel' }, el('div', { class: 'section-heading' }, el('h2', { text: '最近的竞赛' }), el('small', { text: '显示最近 50 场，长期统计仅计已完成比赛' })));
  if (!data.matches.length) records.append(empty('第一场故事，等你来写。', '加入一个房间，完成竞赛后即可查看积分与逐题复盘。', true), button('去对战大厅', () => app.navigate('lobby'), 'primary'));
  else {
    const body = el('tbody');
    for (const match of data.matches) body.append(el('tr', {}, el('td', {}, el('strong', { text: dateText(match.created_at) }), el('small', { class: 'muted block', text: modeName(match.mode) })), el('td', {}, el('span', { class: `status-label ${match.status === 'COMPLETED' ? 'success' : ''}`, text: statusName(match.status) })), el('td', { class: 'pixel table-number', text: match.score }), el('td', { text: match.rank ? `第 ${match.rank} 名${match.winner ? ' · 胜者' : ''}` : '—' }), el('td', { text: `${match.correct} / ${match.attempts}` }), el('td', {}, button('逐题复盘 →', () => app.openDetail(match.match_id), 'text-button', { disabled: match.status === 'RUNNING' }))));
    records.append(el('div', { class: 'table-scroll' }, el('table', {}, el('thead', {}, el('tr', {}, ['时间 / 模式', '状态', '积分', '排名', '答对 / 作答', '复盘'].map(t => el('th', { scope: 'col', text: t })))), body)));
  }
  container.append(records);
}

export async function matchDetail(app, matchId) {
  const content = el('div', { class: 'detail-content' }, el('p', { text: '正在读取比赛记录…' }));
  const modal = dialog('比赛复盘', content, { class: 'wide-dialog' });
  async function load(offset = 0) {
    try {
      const data = await app.connection.request('MATCH_DETAIL', { match_id: matchId, offset, limit: 3 });
      if (!modal.node.isConnected) return;
      const names = new Map(data.players.map(p => [p.id, p.nickname]));
      const result = data.result || { players: [], rounds: [] };
      const meta = el('div', { class: 'detail-meta' }, el('span', { text: modeName(data.mode) }), el('span', { text: statusName(data.status) }), el('time', { text: dateText(data.created_at) }));
      const ranks = el('div', { class: 'result-ranking' }, result.players.map(p => el('div', { class: `result-player ${p.winner ? 'winner' : ''}` }, el('span', { class: 'pixel', text: `#${p.rank}` }), el('strong', { text: names.get(p.user_id) || '玩家' }), el('span', { class: 'pixel', text: p.score }), el('small', { text: `${p.correct} 次答对 / ${p.attempts} 次作答` }))));
      const rounds = result.rounds.map(round => {
        const q = round.question;
        const row = el('article', { class: 'review-round' }, el('div', { class: 'review-heading' }, el('span', { class: 'pixel', text: String(round.round_index).padStart(2, '0') }), el('small', { text: q.category })), el('h3', { text: q.prompt }), el('div', { class: 'review-options' }, q.options.map((o, i) => el('p', { class: q.answer_index === i ? 'correct' : '', text: `${'ABCD'[i]}. ${o}${q.answer_index === i ? ' ✓' : ''}` }))), el('p', { class: 'review-explanation', text: `解析：${q.explanation}` }));
        if (round.attempts.length) row.append(el('ul', { class: 'attempts' }, round.attempts.map(a => el('li', { text: `${names.get(a.user_id) || '玩家'} · ${a.answer_index === null ? '未作答' : `选择 ${'ABCD'[a.answer_index]}`} · ${outcomeName(a.outcome)}` }))));
        else row.append(el('small', { class: 'muted', text: '本题没有作答记录。' }));
        return row;
      });
      content.replaceChildren(...[meta, data.status === 'INTERRUPTED' && el('p', { class: 'notice', text: `比赛已中断：${outcomeName(result.reason)}。不计入长期统计。` }), ranks, ...rounds, !rounds.length && empty('没有可复盘的题目', '该场比赛在产生完整题目记录前已结束。'), pager(data.offset, data.limit, data.total_rounds, load)].filter(Boolean));
    } catch (error) { content.replaceChildren(el('p', { class: 'notice error', text: error.message })); }
  }
  await load();
}

export async function adminPage(app, container, initialOffset = 0) {
  let offset = initialOffset;
  const head = pageHeading('题库管理', '修改保存为新版本，已完成比赛保留原题快照。', button('＋ 新增题目', () => editQuestion(app, null, () => load(offset)), 'primary'));
  const tabs = el('div', { class: 'admin-tabs' }, button('题库', () => app.navigate('admin'), 'active'), button('实验报告', () => app.navigate('reports'), 'subtle'));
  const body = el('div'); container.replaceChildren(head, tabs, body);
  async function load(at = 0) {
    try {
      const data = await app.connection.request('ADMIN_QUESTIONS', { offset: at, limit: 10 }); offset = data.offset;
      const list = el('div', { class: 'question-list panel' });
      for (const q of data.questions) {
        const toggle = button(q.active ? '停用' : '启用', () => busy(toggle, async () => { await app.connection.request('ADMIN_SAVE_QUESTION', { question_id: q.id, category: q.category, prompt: q.prompt, options: q.options, answer_index: q.answer_index, explanation: q.explanation, active: !q.active }); toast(q.active ? '题目已停用。' : '题目已启用。'); await load(offset); }), 'text-button');
        list.append(el('article', { class: `admin-question ${q.active ? '' : 'inactive'}` }, el('div', { class: 'admin-question-main' }, el('div', { class: 'question-meta' }, el('span', { text: q.category }), el('small', { text: `版本 ${q.version}` }), el('span', { class: `status-label ${q.active ? 'success' : ''}`, text: q.active ? '启用中' : '已停用' })), el('h3', { text: q.prompt }), el('p', { class: 'muted', text: `正确答案：${'ABCD'[q.answer_index]}. ${q.options[q.answer_index]}` })), el('div', { class: 'row-actions' }, button('编辑', () => editQuestion(app, q, () => load(offset)), 'outline'), toggle)));
      }
      if (!data.questions.length) list.append(empty('题库还没有题目', '新增至少 10 道启用题目后即可开始一场竞赛。'));
      body.replaceChildren(list, pager(data.offset, data.limit, data.total, load));
    } catch (error) { body.replaceChildren(el('p', { class: 'notice error', text: error.message })); }
  }
  await load();
}

function editQuestion(app, question, afterSave) {
  const q = question || { category: '', prompt: '', options: ['', '', '', ''], answer_index: 0, explanation: '', active: true };
  const category = input('category', { value: q.category, required: true, maxLength: 40 });
  const prompt = el('textarea', { name: 'prompt', value: q.prompt, required: true, maxLength: 2000, rows: 3 });
  const options = q.options.map((value, i) => el('textarea', { name: `option-${i}`, value, required: true, maxLength: 500, rows: 2 }));
  const answer = select('answer', ['A', 'B', 'C', 'D'].map((v, i) => [i, v]), q.answer_index);
  const explanation = el('textarea', { name: 'explanation', value: q.explanation, required: true, maxLength: 3000, rows: 4 });
  const active = input('active', { type: 'checkbox', checked: q.active });
  const save = button('保存题目', null, 'primary', { type: 'submit' });
  const form = el('form', { class: 'question-form', onSubmit: event => {
    event.preventDefault(); busy(save, async () => {
      await app.connection.request('ADMIN_SAVE_QUESTION', { ...(question ? { question_id: question.id } : {}), category: category.value.trim(), prompt: prompt.value.trim(), options: options.map(o => o.value.trim()), answer_index: Number(answer.value), explanation: explanation.value.trim(), active: active.checked });
      modal.close(); toast('题目已保存。'); await afterSave();
    });
  } }, field('题目分类', category), field('题干', prompt), el('div', { class: 'form-grid' }, options.map((o, i) => field(`选项 ${'ABCD'[i]}`, o))), field('正确答案', answer), field('答案解析', explanation), el('label', { class: 'checkbox-label' }, active, '启用此题'), el('div', { class: 'form-actions' }, save));
  const modal = dialog(question ? '编辑题目' : '新增题目', form, { class: 'wide-dialog' });
}

export async function reportsPage(app, container) {
  const data = await app.connection.request('ADMIN_REPORTS');
  container.replaceChildren(pageHeading('实验报告', '来自实际运行的实验记录与统计。', button('刷新报告', () => app.navigate('reports'), 'outline')), el('div', { class: 'admin-tabs' }, button('题库', () => app.navigate('admin'), 'subtle'), button('实验报告', () => app.navigate('reports'), 'active')));
  const reports = data.reports || [];
  if (!reports.length) { container.append(el('section', { class: 'panel' }, empty('还没有实验记录', '执行项目实验脚本后，真实报告会出现在这里。'))); return; }
  for (const report of reports) {
    const s = report.summary || {};
    const rounded = n => typeof n === 'number' ? Number(n.toFixed(2)) : n;
    const stats = [['客户端', s.clients], ['时长（秒）', rounded(s.duration ?? s.duration_seconds)], ['发送消息', s.sent], ['预期投递', s.expected_deliveries], ['实际接收', s.received], ['丢失', s.missing], ['重复', s.duplicates], ['错误', s.errors], ['错误率', typeof s.error_rate === 'number' ? `${rounded(s.error_rate * 100)}%` : s.error_rate], ['延迟中位数（毫秒）', rounded(s.latency_ms?.p50)], ['延迟 95 分位（毫秒）', rounded(s.latency_ms?.p95)]];
    const details = el('details', {}, el('summary', { text: '查看完整原始统计' }), el('pre', { class: 'report-json', text: JSON.stringify(s, null, 2) }));
    container.append(el('article', { class: 'panel report-panel' }, el('div', { class: 'section-heading' }, el('h2', { text: report.run_id }), el('span', { class: 'status-label', text: ({ normal: '正常通信', slow: '慢客户端', partial: '不完整帧' })[s.scenario] || '真实实验' })), el('dl', { class: 'report-stats' }, stats.filter(([, v]) => v !== undefined && v !== null).map(([label, value]) => el('div', {}, el('dt', { text: label }), el('dd', { class: 'pixel', text: typeof value === 'object' ? JSON.stringify(value) : value })))), el('p', { class: 'muted', text: `报告位置：${report.log_path}` }), details));
  }
  container.append(el('p', { class: 'muted', text: `当前服务器日志：${data.server_log || '未提供'}` }));
}
