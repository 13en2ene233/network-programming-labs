import { QuizConnection } from './transport.js';
import { SwirlBackground } from './swirl.js';
import { RoomView } from './room.js';
import { historyPage, matchDetail, adminPage, reportsPage } from './records.js';
import { el, button, field, input, select, categoryChoices, empty, avatar, modeName, statusName, dateText, toast, dialog, busy, pageHeading } from './ui.js';

class QuizApp {
  constructor() {
    this.root = document.querySelector('#app'); this.connection = new QuizConnection();
    this.state = { user: null, room: null, rooms: [], categories: [] };
    this.names = new Map(); this.users = []; this.whispers = []; this.screen = 'lobby'; this.unread = 0;
    this.reduce = localStorage.getItem('pixel-quiz-motion') === 'reduce' || (localStorage.getItem('pixel-quiz-motion') === null && matchMedia('(prefers-reduced-motion: reduce)').matches);
    document.documentElement.classList.toggle('reduced-motion', this.reduce);
    this.connection.addEventListener('status', event => this.connectionStatus(event.detail));
    this.connection.addEventListener('authenticated', event => { this.state = event.detail.state; this.state.user = event.detail.user; this.screen = this.state.room ? 'room' : 'lobby'; this.rememberNames(); this.renderShell(); this.renderScreen(); });
    this.connection.addEventListener('expired', event => { this.connection.clearSession(); this.connection.socket?.close(); this.state.user = null; this.disposeRoom(); this.renderAuth(); toast(event.detail || '请重新登录。', 'error'); });
    this.connection.addEventListener('resync', () => this.sync());
    this.connection.addEventListener('event', event => this.onEvent(event.detail));
    this.renderAuth(); this.connection.connect();
    setInterval(() => { if (this.state.user && this.connection.status === 'online') this.fetchUsers(); }, 12000);
    document.addEventListener('visibilitychange', () => { if (!document.hidden && this.state.user) this.sync(); });
  }
  disposeRoom() { this.roomView?.destroy(); this.roomView = null; }
  rememberNames() { if (this.state.user) this.names.set(this.state.user.id, this.state.user.nickname); for (const m of this.state.room?.members || []) this.names.set(m.id, m.nickname); }
  connectionStatus(status) {
    const labels = { online: '连接正常', connecting: '正在连接…', reconnecting: '连接中断，正在重连…', restoring: '正在恢复会话…', offline: '离线' };
    document.querySelectorAll('[data-connection]').forEach(node => { node.textContent = labels[status] || status; node.classList.toggle('connected', status === 'online'); });
    if (this.state.user && status === 'online') this.fetchUsers();
    if (this.roomView) { this.roomView.matchKey = ''; this.roomView.update(this.state.room); }
    if (this.authSubmit) this.authSubmit.disabled = status !== 'online';
  }
  async sync() {
    if (!this.state.user || this.connection.status !== 'online' || this.syncing) return;
    this.syncing = true;
    try { this.applyState(await this.connection.request('GET_STATE')); }
    catch (error) { toast(error.message, 'error'); }
    finally { this.syncing = false; }
  }
  async command(type, payload = {}) {
    const data = await this.connection.request(type, payload);
    if (data && Object.hasOwn(data, 'room') && Object.hasOwn(data, 'user')) this.applyState(data);
    return data;
  }
  applyState(state) {
    const before = this.state.room;
    if (before?.id === state.room?.id && (state.room?.version ?? 0) < (before?.version ?? 0)) return;
    this.state = { ...this.state, ...state }; this.rememberNames();
    if (state.room && (!before || before.id !== state.room.id)) { this.screen = 'room'; this.renderScreen(); }
    else if (!state.room && before) { this.screen = 'lobby'; this.renderScreen(); }
    else if (this.screen === 'room' && this.roomView && state.room) this.roomView.update(state.room);
    else if (this.screen === 'lobby') this.renderLobby();
    this.updateNav();
  }
  onEvent(packet) {
    // RESUME may publish room events before its authentication response. Its
    // returned state is authoritative and builds the shell before live events.
    if (!this.connection.session) return;
    if (packet.event === 'STATE') { this.applyState(packet.data); return; }
    if (packet.event === 'LOBBY') { this.state.rooms = packet.data.rooms; if (this.screen === 'lobby' && this.state.user) this.renderLobby(); return; }
    if (packet.event === 'CHAT') {
      if (this.state.room?.id !== packet.room_id) return;
      const chat = this.state.room.chat;
      if (!chat.some(m => m.id === packet.data.id)) chat.push(packet.data);
      if (chat.length > 100) chat.shift();
      this.roomView?.updateChat(chat); return;
    }
    if (packet.event === 'WHISPER') {
      if (!this.whispers.some(m => m.id === packet.data.id)) this.whispers.push(packet.data);
      if (this.whispers.length > 300) this.whispers.shift();
      this.names.set(packet.data.user_id, packet.data.nickname);
      const incoming = packet.data.user_id !== this.state.user?.id;
      if (incoming && this.dmTarget !== packet.data.user_id) { this.unread++; this.updateNav(); toast(`${packet.data.nickname} 发来一条私信。`); }
      this.renderDm?.();
    }
  }
  motionButton() { return button(this.reduce ? '动效：精简' : '动效：完整', event => { this.reduce = !this.reduce; localStorage.setItem('pixel-quiz-motion', this.reduce ? 'reduce' : 'full'); document.documentElement.classList.toggle('reduced-motion', this.reduce); event.currentTarget.textContent = this.reduce ? '动效：精简' : '动效：完整'; }, 'text-button motion-toggle'); }
  brand() { return el('a', { class: 'brand', href: '#', onClick: event => { event.preventDefault(); if (this.state.user) this.navigate('lobby'); } }, el('span', { class: 'brand-mark pixel', text: '?', 'aria-hidden': 'true' }), el('span', {}, el('strong', {}, '像素', el('em', { text: '抢答' })), el('small', { class: 'pixel', text: 'PIXEL QUIZ CLUB' }))); }
  renderAuth(register = false, username = '') {
    this.disposeRoom(); this.authSubmit = null;
    const user = input('username', { value: username, required: true, minLength: 3, maxLength: 32, pattern: '[A-Za-z0-9_]{3,32}', autocomplete: 'username', placeholder: '输入用户名' });
    const nickname = input('nickname', { required: true, maxLength: 24, autocomplete: 'nickname', placeholder: '大家会在房间里看到这个名字' });
    const password = input('password', { type: 'password', required: true, minLength: 8, maxLength: 128, autocomplete: register ? 'new-password' : 'current-password', placeholder: '至少 8 个字符' });
    const error = el('p', { class: 'form-error', role: 'alert' });
    const submit = button(register ? '创建账号 →' : '进入大厅 →', null, 'primary large full', { type: 'submit', disabled: this.connection.status !== 'online' }); this.authSubmit = submit;
    const form = el('form', { class: 'auth-form', onSubmit: async event => {
      event.preventDefault(); error.textContent = ''; submit.disabled = true; submit.classList.add('is-busy');
      try {
        if (register) { await this.connection.request('REGISTER', { username: user.value.trim(), nickname: nickname.value.trim(), password: password.value }); this.renderAuth(false, user.value.trim()); toast('注册成功！请使用新账号登录。'); }
        else await this.connection.request('LOGIN', { username: user.value.trim(), password: password.value });
      } catch (e) { error.textContent = e.message; }
      finally { submit.disabled = this.connection.status !== 'online'; submit.classList.remove('is-busy'); }
    } }, el('div', { class: 'auth-tabs' }, button('登录', () => this.renderAuth(false, user.value), register ? '' : 'active'), button('注册', () => this.renderAuth(true, user.value), register ? 'active' : '')), el('h2', { text: register ? '为自己留一个座位。' : '欢迎回到知识牌桌。' }), field('用户名', user, register ? '3–32 位英文字母、数字或下划线' : ''), register && field('玩家昵称', nickname, '1–24 个字符，昵称不能与其他玩家重复'), field('密码', password, register ? '8–128 个字符' : ''), error, submit, el('p', { class: 'auth-footnote', text: register ? '账号仅用于此竞赛服务器，昵称会在房间中公开。' : '和同一网络中的朋友一起，让知识碰个面。' }));
    const top = el('header', { class: 'auth-header' }, this.brand(), this.motionButton());
    const scene = el('section', { class: 'welcome-scene' }, el('div', { class: 'welcome-copy' }, el('h1', {}, '好奇心，', el('br'), '请入座。'), el('p', {}, '一张题卡，一次抢答。', el('br'), '和朋友一起，把知道的变成得分。')), el('img', { class: 'welcome-art', src: '/assets/knowledge-art.png', alt: '书本、问号题卡与橙色台灯的原创像素插画' }), el('div', { class: 'welcome-bottom' }, el('span', { class: 'pixel', text: 'STAY CURIOUS.' }), el('p', { text: '人工主持 / 自动竞赛 / 实时抢答' })));
    this.root.replaceChildren(top, el('main', { id: 'main', class: 'auth-layout' }, scene, el('section', { class: 'auth-card' }, form)), el('footer', { class: 'auth-footer' }, el('span', { text: '每场 10 题 · 每题 45 秒 · 答对得 10 分' }), el('span', { class: 'connection-status', dataset: { connection: '' }, text: '正在连接…' })));
    this.connectionStatus(this.connection.status);
  }
  renderShell() {
    this.authSubmit = null;
    const nav = el('nav', { class: 'main-nav', 'aria-label': '主要导航' });
    for (const [screen, label] of [['lobby', '对战大厅'], ['room', '当前房间'], ['history', '我的战绩'], ...(this.state.user.role === 'admin' ? [['admin', '管理中心']] : [])]) nav.append(button(label, () => this.navigate(screen), 'nav-button', { dataset: { screen } }));
    this.dmButton = button('私信', () => this.openOnline(), 'text-button');
    const logout = button('退出登录', () => { const content = el('div', {}, el('p', { text: this.state.room ? '退出登录会离开当前房间。确定退出吗？' : '确定退出当前账号吗？' })); const yes = button('退出登录', () => busy(yes, async () => { await this.connection.logout(); this.state = { user: null, room: null, rooms: [], categories: [] }; this.whispers = []; this.unread = 0; modal.close(); this.renderAuth(); }), 'primary'); content.append(el('div', { class: 'form-actions' }, yes)); const modal = dialog('退出登录', content); }, 'text-button');
    this.main = el('main', { id: 'main', class: 'main-content' });
    this.root.replaceChildren(el('header', { class: 'app-header' }, this.brand(), nav, el('div', { class: 'account-area' }, this.dmButton, avatar(this.state.user, true), el('span', { class: 'account-name', text: this.state.user.nickname }), logout)), el('div', { class: 'connection-bar' }, el('span', { class: 'connection-status', dataset: { connection: '' } }), this.motionButton()), this.main, el('footer', { class: 'app-footer' }, el('span', { text: '像素抢答 · 知识在此相遇' }), el('span', { text: '本地联机，同桌竞技' })));
    this.updateNav(); this.connectionStatus(this.connection.status);
  }
  updateNav() {
    document.querySelectorAll('[data-screen]').forEach(b => { b.classList.toggle('active', b.dataset.screen === this.screen || (b.dataset.screen === 'admin' && this.screen === 'reports')); b.hidden = b.dataset.screen === 'room' && !this.state.room; b.setAttribute('aria-current', b.classList.contains('active') ? 'page' : 'false'); });
    if (this.dmButton) this.dmButton.textContent = this.unread ? `私信 (${this.unread})` : '私信';
  }
  navigate(screen) {
    if (!this.state.user) return;
    if (screen === 'room' && !this.state.room) screen = 'lobby';
    this.screen = screen; this.renderScreen(); this.updateNav();
  }
  async renderScreen() {
    this.disposeRoom();
    this.main.className = `main-content screen-${this.screen}`;
    const requested = this.screen;
    if (this.screen === 'room' && this.state.room) { this.roomView = new RoomView(this); this.main.replaceChildren(this.roomView.node); this.roomView.update(this.state.room); return; }
    if (this.screen === 'lobby') { this.renderLobby(); this.fetchUsers(); return; }
    const page = el('section', { class: 'page-body' }, el('p', { class: 'loading-text', text: '正在读取…' })); this.main.replaceChildren(page);
    try {
      if (requested === 'history') await historyPage(this, page);
      else if (requested === 'admin') await adminPage(this, page);
      else if (requested === 'reports') await reportsPage(this, page);
    } catch (error) { page.replaceChildren(el('p', { class: 'notice error', text: error.message }), button('重试', () => this.navigate(requested), 'outline')); }
  }
  renderLobby() {
    if (!this.main || !this.state.user) return;
    const rooms = this.state.rooms;
    const list = el('div', { class: 'room-list' });
    for (const room of rooms) {
      const mine = room.id === this.state.room?.id; const running = ['RUNNING', 'playing'].includes(room.status);
      const join = button(mine ? '回到房间 →' : running ? '进入观战 →' : '加入房间 →', () => busy(join, async () => { if (mine) this.navigate('room'); else { await this.command('JOIN_ROOM', { room_id: room.id }); this.navigate('room'); } }), mine ? 'primary' : 'outline');
      list.append(el('article', { class: 'lobby-room' }, el('div', { class: `room-tile ${room.mode}`, 'aria-hidden': 'true' }, el('span', { class: 'pixel', text: room.mode === 'manual' ? 'M' : 'A' })), el('div', { class: 'lobby-room-info' }, el('h3', { text: room.name }), el('p', { text: `${modeName(room.mode)} · ${room.category || '全部分类'}` })), el('div', { class: 'lobby-room-status' }, el('span', { class: `status-label ${running ? 'orange' : 'success'}`, text: running ? '竞赛进行中' : '等待入座' }), el('small', { text: `${room.count} 人在房间` })), join));
    }
    if (!rooms.length) list.append(empty('牌桌已经铺好，等你开第一局。', '创建一个房间，再邀请同一网络中的朋友加入。', true), button('创建第一个房间', () => this.createRoom(), 'primary'));
    this.onlineList = el('div', { class: 'online-list' });
    const refresh = button('刷新', () => busy(refresh, async () => { const data = await this.connection.request('LIST_ROOMS'); this.state.rooms = data.rooms; this.state.categories = data.categories; this.renderLobby(); }), 'text-button');
    this.main.replaceChildren(el('section', { class: 'lobby-page' }, pageHeading('对战大厅', `欢迎入座，${this.state.user.nickname}。今天来点什么知识？`, button('＋ 创建房间', () => this.createRoom(), 'primary')), el('div', { class: 'lobby-layout' }, el('section', { class: 'panel rooms-panel' }, el('div', { class: 'section-heading' }, el('h2', { text: '正在开放的房间' }), el('div', { class: 'inline-actions' }, el('small', { text: `${rooms.length} 个房间` }), refresh)), list), el('aside', { class: 'lobby-sidebar' }, el('section', { class: 'panel' }, el('div', { class: 'section-heading' }, el('h2', { text: '在线玩家' }), button('刷新', () => this.fetchUsers(), 'text-button')), this.onlineList), el('section', { class: 'how-to-panel' }, el('h2', { text: '玩法很简单。' }), el('ol', {}, el('li', {}, el('strong', { text: '加入一张牌桌' }), el('p', { text: '自动模式全员准备；人工模式由主持人开始。' })), el('li', {}, el('strong', { text: '抢到你的答题权' }), el('p', { text: '点击抢答，获得最多 8 秒作答时间。' })), el('li', {}, el('strong', { text: '让知识变成得分' }), el('p', { text: '答对 +10 分；答错后，其他人继续抢答。' }))))))));
    this.renderOnlineList();
  }
  async fetchUsers() {
    if (!this.state.user || this.connection.status !== 'online' || this.usersLoading) return;
    this.usersLoading = true;
    try { const data = await this.connection.request('LIST_USERS'); this.users = data.users; for (const u of this.users) this.names.set(u.id, u.nickname); this.renderOnlineList(); this.refreshOnlineDialog?.(); }
    catch { /* keep the most recent confirmed list during brief disconnects */ }
    finally { this.usersLoading = false; }
  }
  userRows(users, action = u => this.openDm(u)) {
    return users.map(user => el('div', { class: 'online-user' }, avatar(user, true), el('span', { class: 'member-name', text: user.nickname }), user.id === this.state.user.id ? el('small', { class: 'muted', text: '我' }) : button('私信', () => action(user), 'text-button'), el('span', { class: 'online-dot', 'aria-label': '在线' })));
  }
  renderOnlineList() { if (this.onlineList?.isConnected) this.onlineList.replaceChildren(...(this.users.length ? this.userRows(this.users) : [el('p', { class: 'small-empty', text: '正在获取在线玩家…' })])); }
  createRoom() {
    const name = input('name', { required: true, maxLength: 32, placeholder: '给这场相遇起个名字', value: `${this.state.user.nickname}的知识局`.slice(0, 32) });
    const mode = select('mode', [['auto', '自动竞赛'], ['manual', '人工主持']], 'auto');
    const category = select('category', categoryChoices(this.state.categories), '');
    const submit = button('创建并入座 →', null, 'primary', { type: 'submit' });
    const form = el('form', { class: 'create-form', onSubmit: e => { e.preventDefault(); busy(submit, async () => { await this.command('CREATE_ROOM', { name: name.value.trim(), mode: mode.value, category: category.value }); modal.close(); this.navigate('room'); }); } }, field('房间名称', name), field('竞赛模式', mode, '自动：全员准备后开赛。人工：房主担任主持人，不参与答题。'), field('题目分类', category, '所选分类至少需要 10 道启用题目。'), this.state.room && el('p', { class: 'notice', text: '创建新房间后，将自动离开当前房间。' }), el('div', { class: 'form-actions' }, submit));
    const modal = dialog('创建一张知识牌桌', form);
  }
  leaveRoom() {
    const running = this.state.room?.match?.status === 'RUNNING';
    const content = el('div', {}, el('p', { text: running ? '离开后将退出本场竞赛，重新加入只能观战。人工主持人离开会中断比赛。' : '确定离开当前房间，回到大厅吗？' }));
    const yes = button('离开房间', () => busy(yes, async () => { await this.command('LEAVE_ROOM'); modal.close(); this.navigate('lobby'); }), 'primary');
    const modal = dialog('离开当前房间', content); content.append(el('div', { class: 'form-actions' }, button('留下来', () => modal.close(), 'outline'), yes));
  }
  openOnline() {
    const list = el('div', { class: 'online-dialog-list' });
    const recent = el('div', { class: 'recent-conversations' });
    const modal = dialog('在线玩家与私信', el('div', {}, el('p', { class: 'muted', text: '私信可以跨房间发送，双方在线即可。' }), list, recent), { onClose: () => { this.refreshOnlineDialog = null; } });
    this.refreshOnlineDialog = () => {
      list.replaceChildren(...this.userRows(this.users, user => { modal.close(); this.openDm(user); }));
      const ids = [...new Set(this.whispers.map(m => m.user_id === this.state.user.id ? m.to_user_id : m.user_id))].filter(id => id !== this.state.user.id);
      recent.replaceChildren();
      if (ids.length) recent.append(el('h3', { text: '本次登录的最近会话' }), ...ids.map(id => button(this.names.get(id) || '玩家', () => { modal.close(); this.openDm({ id, nickname: this.names.get(id) || '玩家' }); }, 'outline')));
    };
    this.refreshOnlineDialog(); this.fetchUsers();
  }
  openDm(user) {
    this.dmTarget = user.id; this.unread = 0; this.updateNav();
    const log = el('div', { class: 'dm-log', role: 'log', 'aria-live': 'polite', 'aria-label': '私信消息' });
    const text = input('whisper', { required: true, maxLength: 1000, placeholder: '输入私信…', 'aria-label': '私信内容', autocomplete: 'off' });
    const send = button('发送', null, 'primary', { type: 'submit' });
    const form = el('form', { class: 'chat-form', onSubmit: e => { e.preventDefault(); const value = text.value.trim(); if (!value) return; busy(send, async () => { await this.connection.request('WHISPER', { user_id: user.id, text: value }); text.value = ''; text.focus(); }); } }, text, send);
    dialog(`私信 · ${user.nickname}`, el('div', {}, el('p', { class: 'muted', text: '消息仅保留在当前登录页面，刷新页面后清空。' }), log, form), { onClose: () => { this.dmTarget = null; this.renderDm = null; } });
    this.renderDm = () => { const messages = this.whispers.filter(m => (m.user_id === user.id && m.to_user_id === this.state.user.id) || (m.user_id === this.state.user.id && m.to_user_id === user.id)); log.replaceChildren(...messages.map(m => el('article', { class: `message ${m.user_id === this.state.user.id ? 'mine' : ''}` }, el('div', { class: 'message-meta' }, el('strong', { text: m.nickname }), el('time', { text: dateText(m.created_at) })), el('p', { text: m.text })))); if (!messages.length) log.append(empty('打个招呼吧。', '一条私信，开启一段交流。')); log.scrollTop = log.scrollHeight; };
    this.renderDm();
  }
  openDetail(id) { return matchDetail(this, id); }
}

new QuizApp();
const background = new SwirlBackground(document.querySelector('#swirl-background'));
addEventListener('pagehide', event => event.persisted ? background.stop() : background.destroy());
addEventListener('pageshow', event => { if (event.persisted) background.syncMotion(); });
