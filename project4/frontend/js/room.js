import { el, button, avatar, modeName, field, select, categoryChoices, toast, busy, dateText, empty } from './ui.js';

export class RoomView {
  constructor(app) {
    this.app = app; this.matchKey = ''; this.chatKey = ''; this.scores = {}; this.lastPhase = '';
    this.node = el('section', { class: 'room-layout' });
    this.scoreList = el('div', { class: 'score-list' });
    this.scorePanel = el('aside', { class: 'score-panel panel' }, el('h2', { class: 'panel-title', text: '实时积分榜' }), this.scoreList, el('div', { class: 'score-foot' }, el('span', { class: 'pixel', text: 'PLAY. LEARN.' }), el('p', { text: '每一次抢答，都让知识更近一步。' }), el('img', { src: '/assets/knowledge-art.png', alt: '', class: 'score-art' })));
    this.title = el('h1'); this.subtitle = el('p');
    this.leave = button('离开房间', () => app.leaveRoom(), 'outline orange');
    this.head = el('div', { class: 'room-heading' }, el('div', {}, this.title, this.subtitle), this.leave);
    this.playArea = el('div', { class: 'play-area' });
    this.center = el('section', { class: 'room-center' }, this.head, this.playArea);
    this.chatLog = el('div', { class: 'chat-log', role: 'log', 'aria-label': '房间消息', 'aria-live': 'polite' });
    this.chatInput = el('input', { name: 'chat', placeholder: '和大家说点什么…', maxLength: 1000, 'aria-label': '房间聊天消息', autocomplete: 'off' });
    this.chatSend = button('发送', null, 'primary', { type: 'submit' });
    this.chatForm = el('form', { class: 'chat-form', onSubmit: event => {
      event.preventDefault(); const text = this.chatInput.value.trim(); if (!text) return;
      busy(this.chatSend, async () => { await app.command('CHAT', { text }); this.chatInput.value = ''; this.chatInput.focus(); });
    } }, this.chatInput, this.chatSend);
    this.members = el('div', { class: 'member-list' });
    this.node.append(this.scorePanel, this.center, el('aside', { class: 'room-social' }, el('section', { class: 'panel chat-panel' }, el('h2', { class: 'panel-title', text: '房间聊天' }), this.chatLog, this.chatForm), el('section', { class: 'panel members-panel' }, el('h2', { class: 'panel-title', text: '房间成员' }), this.members), button('查看全部在线玩家与私信', () => app.openOnline(), 'subtle full')));
    this.timer = setInterval(() => this.updateTimer(), 100);
    this.keyHandler = event => {
      if (event.code !== 'Space' || event.repeat || document.querySelector('dialog[open]') || /INPUT|TEXTAREA|SELECT|BUTTON/.test(document.activeElement?.tagName || '')) return;
      if (this.buzz && !this.buzz.disabled) { event.preventDefault(); this.buzz.click(); }
    };
    document.addEventListener('keydown', this.keyHandler);
  }
  destroy() { clearInterval(this.timer); document.removeEventListener('keydown', this.keyHandler); }
  name(id) { return this.room?.members.find(m => m.id === id)?.nickname || this.app.names.get(id) || '离房玩家'; }
  update(room) {
    this.room = room; const match = room.match; const me = this.app.state.user.id;
    this.title.textContent = room.name;
    this.subtitle.textContent = `${modeName(room.mode)} · ${room.category || '全部分类'} · ${room.members.length} 人在房间`;
    this.scorePanel.querySelector('h2').textContent = match ? '实时积分榜' : '入座玩家';
    const list = match ? Object.entries(match.scores).map(([id, score]) => ({ id, score })).sort((a, b) => b.score - a.score) : room.members.filter(m => !(room.mode === 'manual' && m.id === room.host_id)).map(m => ({ id: m.id, score: 0 }));
    const scoreKey = JSON.stringify([match?.match_id, list, room.members.map(m => [m.id, m.nickname])]);
    if (scoreKey !== this.scoreKey) {
    const oldPositions = new Map([...this.scoreList.children].map(node => [node.dataset.userId, node.getBoundingClientRect().top]));
    let previousScore = null, rank = 0;
    this.scoreList.replaceChildren(...list.map((entry, index) => {
      if (entry.score !== previousScore) rank = index + 1; previousScore = entry.score;
      const member = room.members.find(m => m.id === entry.id) || { id: entry.id, nickname: this.name(entry.id) };
      const changed = this.scores[entry.id] !== undefined && entry.score > this.scores[entry.id];
      return el('div', { class: `score-row ${entry.id === me ? 'is-you' : ''} ${changed ? 'score-gain' : ''}`, dataset: { userId: entry.id } }, el('span', { class: `rank pixel rank-${rank}`, text: String(rank).padStart(2, '0') }), avatar(member, true), el('span', { class: 'score-name', text: member.nickname }), el('strong', { class: 'score-value pixel', text: entry.score }), changed && el('span', { class: 'score-delta', text: '+10' }));
    }));
    if (!list.length) this.scoreList.append(el('p', { class: 'small-empty', text: '等待玩家入座' }));
    if (!this.app.reduce) for (const row of this.scoreList.children) {
      const prior = oldPositions.get(row.dataset.userId);
      const delta = prior === undefined ? 0 : prior - row.getBoundingClientRect().top;
      if (delta) row.animate([{ transform: `translateY(${delta}px)` }, { transform: 'translateY(0)' }], { duration: 450, easing: 'cubic-bezier(.2,.8,.2,1)' });
    }
    this.scoreKey = scoreKey;
    this.scores = { ...(match?.scores || {}) };
    }
    this.members.replaceChildren(...room.members.map(m => el('div', { class: 'member-row' }, avatar(m, true), el('span', { class: 'member-name', text: m.nickname }), el('small', { text: room.mode === 'manual' && m.id === room.host_id ? '主持' : m.id === room.host_id ? '房主' : match?.status === 'RUNNING' && !match.players.includes(m.id) ? '观战' : m.ready ? '已准备' : '' }), el('span', { class: `online-dot ${m.online ? '' : 'offline'}`, title: m.online ? '在线' : '离线', 'aria-label': m.online ? '在线' : '离线' }))));
    this.updateChat(room.chat || []);
    // Countdown packets do not replace controls; typing and keyboard focus survive.
    const key = JSON.stringify([room.mode, room.category, room.host_id, room.members.map(m => [m.id, m.ready, m.online]), match && [match.match_id, match.round_id, match.phase, match.status, match.holder_id, match.eligible, match.last_result]]);
    if (key !== this.matchKey) {
      const roundChanged = match && match.round_id !== this.previousRound;
      const reopened = match?.phase === 'BUZZ_OPEN' && this.lastPhase === 'ANSWERING' && !roundChanged;
      this.matchKey = key;
      this.renderPlay();
      if (roundChanged) this.playArea.querySelector('.question-card')?.classList.add('deal-in');
      if (reopened) { this.playArea.classList.remove('rebuzz'); void this.playArea.offsetWidth; this.playArea.classList.add('rebuzz'); toast('本题重新开放抢答，其他玩家可以继续！'); }
      this.previousRound = match?.round_id; this.lastPhase = match?.phase;
    }
    if (match) { this.questionDeadline = performance.now() + match.remaining_ms; this.answerDeadline = performance.now() + match.answer_remaining_ms; }
    this.updateTimer();
  }
  updateChat(messages) {
    const key = messages.map(m => m.id).join(','); if (key === this.chatKey) return;
    this.chatKey = key; const nearBottom = this.chatLog.scrollHeight - this.chatLog.scrollTop - this.chatLog.clientHeight < 90;
    this.chatLog.replaceChildren(...messages.map(message => el('article', { class: `message ${message.user_id === this.app.state.user.id ? 'mine' : ''}` }, el('div', { class: 'message-meta' }, el('strong', { text: message.nickname }), el('time', { text: dateText(message.created_at) })), el('p', { text: message.text }))));
    if (!messages.length) this.chatLog.append(el('p', { class: 'chat-empty', text: '还没有消息。向同桌的朋友打个招呼吧。' }));
    if (nearBottom) this.chatLog.scrollTop = this.chatLog.scrollHeight;
  }
  async action(type, payload = {}, control) { return busy(control, () => this.app.command(type, payload)); }
  renderPlay() {
    const { room } = this; const match = room.match; const me = this.app.state.user.id;
    this.buzz = null; this.timerText = null; this.timerFill = null; this.answerTime = null;
    if (!match || match.status !== 'RUNNING') {
      const content = [];
      if (match) {
        const sorted = Object.entries(match.scores).sort((a, b) => b[1] - a[1]);
        const leaders = sorted.filter(p => p[1] === sorted[0]?.[1]).map(p => this.name(p[0]));
        content.push(el('div', { class: 'match-finish' }, el('span', { class: 'finish-symbol', 'aria-hidden': 'true', text: match.status === 'COMPLETED' ? '✦' : '◇' }), el('h2', { text: match.status === 'COMPLETED' ? '本场竞赛结束' : '本场竞赛已中断' }), el('p', { text: match.status === 'COMPLETED' ? `恭喜 ${leaders.join('、')} 获得本场第一！` : '本场成绩不会计入长期战绩。' }), button('查看本场复盘', () => this.app.openDetail(match.match_id), 'primary')));
      } else {
        content.push(el('div', { class: 'waiting-art' }, el('img', { src: '/assets/knowledge-art.png', alt: '', width: 240 }), el('span', { class: 'pixel', text: 'READY WHEN YOU ARE' })), el('h2', { text: '好问题，等你开场。' }), el('p', { class: 'waiting-description', text: room.mode === 'auto' ? '至少两名在线玩家全部准备后，竞赛自动开始。' : '至少两名参赛玩家加入后，由主持人开始竞赛。主持人不参赛。' }));
      }
      const controls = el('div', { class: 'waiting-actions' });
      if (room.mode === 'auto') {
        const ready = room.members.find(m => m.id === me)?.ready;
        const b = button(ready ? '取消准备' : match ? '准备下一场' : '我准备好了', () => this.action('READY', { ready: !ready }, b), ready ? 'outline' : 'primary large'); controls.append(b);
      } else if (room.host_id === me) {
        const enough = room.members.filter(m => m.online && m.id !== me).length >= 2;
        const b = button(match ? '开始下一场' : '开始竞赛', () => this.action('START', {}, b), 'primary large', { disabled: !enough });
        controls.append(b); if (!enough) controls.append(el('small', { text: '还需要至少两名在线参赛玩家' }));
      } else controls.append(el('p', { class: 'waiting-host', text: '已入座，等待主持人开始…' }));
      content.push(controls);
      if (room.host_id === me) content.push(this.configForm());
      content.push(el('div', { class: 'rule-strip' }, el('div', {}, el('b', { class: 'pixel', text: '10' }), '道题 / 场'), el('div', {}, el('b', { class: 'pixel', text: '45' }), '秒 / 题'), el('div', {}, el('b', { class: 'pixel', text: '+10' }), '分 / 答对')));
      this.playArea.replaceChildren(el('section', { class: 'waiting-table' }, content)); return;
    }
    const host = room.mode === 'manual' && room.host_id === me;
    const participant = match.players.includes(me);
    const eligible = match.eligible.includes(me);
    const mine = match.holder_id === me;
    const revealed = match.phase === 'REVEAL';
    const card = el('section', { class: 'question-card', 'aria-label': '当前题目' });
    card.append(el('div', { class: 'question-topline' }, el('span', { class: 'category-ribbon', text: match.question.category }), el('span', { class: 'round-count' }, el('strong', { class: 'pixel', text: String(match.round_index).padStart(2, '0') }), el('span', { text: ` / ${match.total_questions} 题` }))), el('h2', { class: 'question-prompt', text: match.question.prompt }));
    const options = el('div', { class: 'answer-grid' });
    match.question.options.forEach((answer, i) => {
      const correct = revealed && match.last_result?.answer_index === i;
      const b = button('', () => this.action('ANSWER', { round_id: match.round_id, answer_index: i }, b), `answer-option ${correct ? 'correct' : ''}`, { disabled: !mine || match.phase !== 'ANSWERING', 'aria-label': `${'ABCD'[i]}：${answer}` });
      b.append(el('span', { class: 'answer-letter pixel', text: 'ABCD'[i] }), el('span', { text: answer }));
      if (correct) b.append(el('span', { class: 'correct-mark', text: '✓', 'aria-label': '正确答案' }));
      options.append(b);
    });
    card.append(options);
    const explanation = match.last_result;
    if (revealed && explanation) card.append(el('div', { class: 'reveal-answer', role: 'status' }, el('strong', { text: explanation.winner_id ? `${this.name(explanation.winner_id)} 答对了，获得 10 分！` : '本题无人答对' }), el('p', { text: explanation.explanation })));
    let status = '抢答开始！抢到答题权后再选择答案。';
    if (host) status = revealed ? '答案已揭晓。确认后开始下一题。' : '你是本场主持人，可观察答题进度。';
    else if (!participant) status = '你正在观战。本场结束后可加入下一场。';
    else if (mine) status = '抢答成功！请在答题时间内选择答案。';
    else if (match.phase === 'ANSWERING') status = `${this.name(match.holder_id)} 正在作答，等待结果…`;
    else if (!eligible && !revealed) status = '你本题已失去答题资格，下一题再接再厉。';
    else if (revealed) status = room.mode === 'auto' ? '答案已揭晓，即将自动进入下一题。' : '答案已揭晓，等待主持人进入下一题。';
    this.timerText = el('strong', { class: 'pixel', text: '45' });
    this.timerFill = el('div', { class: 'timer-fill' });
    const timer = el('div', { class: 'question-timer', 'aria-label': '本题剩余时间' }, el('div', { class: 'timer-number' }, this.timerText, el('span', { text: '秒' })), el('div', { class: 'timer-track' }, this.timerFill));
    const actionArea = el('div', { class: 'buzz-area' });
    if (host && revealed) {
      const b = button(match.round_index === match.total_questions ? '结束并结算' : '下一题 →', () => this.action('NEXT', { round_id: match.round_id }, b), 'primary large'); actionArea.append(b);
    } else if (mine) {
      this.answerTime = el('strong', { class: 'pixel', text: '8' });
      actionArea.append(el('div', { class: 'answer-countdown', role: 'status' }, el('span', { text: '你来回答' }), this.answerTime, el('span', { text: '秒' })));
    } else {
      this.buzz = button(host ? '主持观察中' : !participant ? '观战中' : revealed ? '等待下一题' : match.phase === 'ANSWERING' ? '等待作答' : !eligible ? '本题已作答' : '抢 答', () => this.action('BUZZ', { round_id: match.round_id }, this.buzz), 'buzz-button', { disabled: host || !participant || !eligible || match.phase !== 'BUZZ_OPEN' || this.app.connection.status !== 'online' });
      actionArea.append(this.buzz);
      if (!this.buzz.disabled) actionArea.append(el('small', {}, '按下 ', el('kbd', { text: 'Space' }), ' 或点击按钮抢答'));
    }
    this.playArea.replaceChildren(card, el('div', { class: 'game-controls' }, timer, actionArea, el('p', { class: 'game-note', text: '知识\n让相遇更有意思' })), el('p', { class: `round-status ${mine ? 'has-turn' : ''}`, role: 'status', text: status }));
  }
  configForm() {
    const room = this.room;
    const mode = select('mode', [['auto', '自动竞赛'], ['manual', '人工主持']], room.mode);
    const category = select('category', categoryChoices(this.app.state.categories), room.category);
    const save = button('更新设置', null, 'subtle', { type: 'submit' });
    return el('form', { class: 'room-config', onSubmit: event => { event.preventDefault(); this.action('CONFIG_ROOM', { mode: mode.value, category: category.value }, save); } }, field('竞赛模式', mode), field('题目分类', category), save);
  }
  updateTimer() {
    const match = this.room?.match; if (!match || !this.timerText) return;
    const remaining = Math.max(0, this.questionDeadline - performance.now());
    this.timerText.textContent = Math.ceil(remaining / 1000);
    this.timerFill.style.width = `${Math.min(100, remaining / 450)}%`;
    this.timerText.parentElement.classList.toggle('urgent', remaining < 10000 && match.phase !== 'REVEAL');
    if (this.answerTime) this.answerTime.textContent = Math.ceil(Math.max(0, Math.min(this.answerDeadline, this.questionDeadline) - performance.now()) / 1000);
    if (remaining === 0 && this.buzz) this.buzz.disabled = true;
  }
}
