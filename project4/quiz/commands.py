"""Authenticated commands. Called while the core state lock is held."""
import asyncio
import json
import time
from uuid import uuid4

from .errors import AppError
from .game import QuizMatch
from .models import Room


def text_field(value, name, maximum):
    if not isinstance(value, str) or not value.strip() or len(value) > maximum or any(ord(c) < 32 and c not in '\n\t' for c in value):
        raise AppError('INVALID_FIELD', f'{name}需要1—{maximum}个有效字符')
    return value.strip()


def page(payload, default, maximum):
    offset, limit = payload.get('offset', 0), payload.get('limit', default)
    if type(offset) is not int or type(limit) is not int or offset < 0 or not 1 <= limit <= maximum:
        raise AppError('INVALID_FIELD', '分页参数无效')
    return offset, limit


def frame_page(data, field, maximum_bytes=54000):
    """Leave headroom for the envelope; never return an unencodable page."""
    values = data[field]
    while len(json.dumps(data, ensure_ascii=False).encode('utf-8')) > maximum_bytes and len(values) > 1:
        values.pop()
        data['limit'] = len(values)
    return data


class Commands:
    def room_for(self, session):
        room = self.rooms.get(session.room_id)
        if not room:
            raise AppError('NOT_IN_ROOM', '请先进入房间')
        return room

    def is_online(self, session):
        return bool(session and session.connection and not session.connection.closed)

    def summaries(self):
        return [{'id': r.id, 'name': r.name, 'mode': r.mode, 'category': r.category,
                 'host_id': r.host_id, 'count': len(r.members),
                 'status': r.match.status if r.match else 'WAITING'} for r in self.rooms.values()]

    def state(self, session):
        room = self.rooms.get(session.room_id)
        data = None
        if room:
            data = {'id': room.id, 'name': room.name, 'mode': room.mode, 'category': room.category,
                    'host_id': room.host_id, 'version': room.version, 'chat': list(room.chat),
                    'members': [{'id': s.user['id'], 'nickname': s.user['nickname'],
                                 'online': self.is_online(s), 'ready': s.user['id'] in room.ready}
                                for s in room.members.values()],
                    'match': room.match.public(time.monotonic(), session.user['id']) if room.match else None}
        state = {'user': session.user, 'room': data, 'rooms': self.summaries(),
                 'categories': self.categories, 'server_time': int(time.time() * 1000)}
        # Chat already has individual events. Trim only old snapshot history to
        # keep a legal long question/result encodable along with room metadata.
        while data and data['chat'] and len(json.dumps(state, ensure_ascii=False).encode()) > 54000:
            data['chat'].pop(0)
        return state

    def emit(self, session, event, data, room=None):
        if self.is_online(session):
            session.connection.send({'type': 'EVENT', 'event': event, 'event_id': uuid4().hex,
                                     'room_id': room.id if room else None,
                                     'state_version': room.version if room else 0, 'data': data})

    def publish(self, room):
        room.version += 1
        for session in list(room.members.values()):
            self.emit(session, 'STATE', self.state(session), room)

    def lobby(self):
        data = {'rooms': self.summaries()}
        for session in list(self.sessions.values()):
            self.emit(session, 'LOBBY', data)

    async def settled(self, room):
        if room.match and room.match.status != 'RUNNING' and not room.persisted:
            await asyncio.to_thread(self.store.finish_match, room.match.match_id, room.match.result())
            room.persisted = True
            room.ready.clear()
            self.log.emit('match_finished', room_id=room.id, match_id=room.match.match_id, status=room.match.status)
            self.lobby()

    async def leave(self, session):
        room = self.rooms.get(session.room_id)
        if not room:
            session.room_id = None
            return
        uid = session.user['id']
        room.members.pop(uid, None)
        room.ready.discard(uid)
        session.room_id = None
        if room.match and room.match.status == 'RUNNING':
            room.match.remove_player(uid, time.monotonic())
            await self.settled(room)
        if room.host_id == uid:
            room.host_id = next((k for k, s in room.members.items() if self.is_online(s)), next(iter(room.members), ''))
        if not room.members:
            self.rooms.pop(room.id, None)
        else:
            self.publish(room)
            await self.maybe_auto(room)
        self.lobby()

    async def maybe_auto(self, room):
        if room.mode != 'auto' or room.match and room.match.status == 'RUNNING':
            return
        online = {uid for uid, s in room.members.items() if self.is_online(s)}
        if len(online) >= 2 and online <= room.ready:
            try:
                await self.begin_match(room)
            except AppError:
                # A depleted category must not break disconnect cleanup.
                room.ready.clear()
                self.publish(room)

    async def begin_match(self, room):
        candidates = [s for s in room.members.values() if self.is_online(s)
                      and (room.mode != 'manual' or s.user['id'] != room.host_id)]
        if len(candidates) < 2:
            raise AppError('NEED_PLAYERS', '需要至少两名在线参赛玩家（人工主持人不参赛）')
        questions = await asyncio.to_thread(self.store.select_questions, room.category or None, 10)
        match_id = uuid4().hex
        match = QuizMatch(match_id, room.mode, room.host_id, [s.user['id'] for s in candidates], questions,
                          time.monotonic(), self.config.question_seconds, self.config.answer_seconds,
                          self.config.reveal_seconds)
        await asyncio.to_thread(self.store.create_match, match_id, room.id, room.mode, room.host_id,
                                [s.user for s in candidates], questions)
        # Persistent snapshot must exist before the live question clock starts.
        match = QuizMatch(match_id, room.mode, room.host_id, [s.user['id'] for s in candidates], questions,
                          time.monotonic(), self.config.question_seconds, self.config.answer_seconds,
                          self.config.reveal_seconds)
        room.match, room.persisted = match, False
        room.ready.clear()
        self.publish(room)
        self.lobby()
        self.log.emit('match_started', room_id=room.id, match_id=match_id, mode=room.mode,
                      participants=[s.user['id'] for s in candidates])

    async def dispatch(self, session, kind, payload):
        uid = session.user['id']
        if kind == 'GET_STATE':
            return self.state(session)
        if kind == 'LIST_ROOMS':
            return {'rooms': self.summaries(), 'categories': self.categories}
        if kind == 'LIST_USERS':
            return {'users': [s.user for s in self.sessions.values() if self.is_online(s)]}
        if kind == 'CREATE_ROOM':
            if len(self.rooms) >= self.config.max_rooms:
                raise AppError('ROOM_LIMIT', '房间数量已达上限')
            name = text_field(payload.get('name'), '房间名称', 32)
            mode, category = self.room_settings(payload)
            await self.leave(session)
            room = Room(uuid4().hex[:10], name, mode, category, uid)
            self.rooms[room.id] = room
            room.members[uid] = session
            session.room_id = room.id
            self.publish(room)
            self.lobby()
            return self.state(session)
        if kind == 'JOIN_ROOM':
            room_id = payload.get('room_id')
            if not isinstance(room_id, str) or room_id not in self.rooms:
                raise AppError('ROOM_NOT_FOUND', '房间不存在或已经关闭')
            room = self.rooms[room_id]
            if session.room_id == room_id:
                return self.state(session)
            if len(room.members) >= self.config.max_members:
                raise AppError('ROOM_FULL', '房间人数已满')
            await self.leave(session)
            room.members[uid] = session
            session.room_id = room_id
            self.publish(room)
            self.lobby()
            return self.state(session)
        if kind == 'LEAVE_ROOM':
            await self.leave(session)
            return self.state(session)
        if kind == 'CONFIG_ROOM':
            room = self.room_for(session)
            self.require_host(room, uid)
            if room.match and room.match.status == 'RUNNING':
                raise AppError('MATCH_RUNNING', '比赛进行中不能修改设置')
            room.mode, room.category = self.room_settings(payload)
            room.ready.clear()
            room.match = None
            self.publish(room)
            self.lobby()
            return self.state(session)
        if kind in {'READY', 'START'}:
            room = self.room_for(session)
            if room.match and room.match.status == 'RUNNING':
                raise AppError('MATCH_RUNNING', '比赛已开始，中途加入仅可观战')
            if kind == 'START':
                self.require_host(room, uid)
                if room.mode != 'manual':
                    raise AppError('AUTO_MODE', '自动模式请所有玩家准备')
                await self.begin_match(room)
            else:
                if room.mode != 'auto':
                    raise AppError('MANUAL_MODE', '人工模式由主持人开始')
                ready = payload.get('ready', True)
                if type(ready) is not bool:
                    raise AppError('INVALID_FIELD', 'ready必须是布尔值')
                room.ready.add(uid) if ready else room.ready.discard(uid)
                online = {k for k, s in room.members.items() if self.is_online(s)}
                if len(online) >= 2 and online <= room.ready:
                    await self.begin_match(room)
                else:
                    self.publish(room)
            return self.state(session)
        if kind in {'BUZZ', 'ANSWER', 'NEXT'}:
            room = self.room_for(session)
            if not room.match:
                raise AppError('NO_MATCH', '比赛尚未开始')
            try:
                room.match.command(kind, uid, payload, time.monotonic())
            finally:
                await self.settled(room)
                self.publish(room)
            return self.state(session)
        if kind in {'CHAT', 'WHISPER'}:
            text = text_field(payload.get('text'), '消息', 1000)
            item = {'id': uuid4().hex, 'user_id': uid, 'nickname': session.user['nickname'],
                    'text': text, 'created_at': int(time.time() * 1000)}
            if kind == 'CHAT':
                room = self.room_for(session)
                room.chat.append(item)
                for target in room.members.values():
                    self.emit(target, 'CHAT', item, room)
                self.log.emit('chat', connection_id=session.connection.id, room_id=room.id,
                              message_id=item['id'], user_id=uid,
                              recipients=[s.user['id'] for s in room.members.values() if self.is_online(s)])
            else:
                target_id = payload.get('user_id')
                if not isinstance(target_id, str):
                    raise AppError('INVALID_FIELD', '收件人无效')
                target = self.by_user.get(target_id)
                if not self.is_online(target):
                    raise AppError('USER_OFFLINE', '对方当前不在线')
                item['to_user_id'] = target_id
                self.emit(target, 'WHISPER', item)
                if target != session:
                    self.emit(session, 'WHISPER', item)
            return {'sent': True, 'message_id': item['id']}
        if kind == 'HISTORY':
            return await asyncio.to_thread(self.store.history, uid)
        if kind == 'MATCH_DETAIL':
            mid = payload.get('match_id')
            if not isinstance(mid, str):
                raise AppError('INVALID_FIELD', '比赛编号无效')
            data = await asyncio.to_thread(self.store.match_detail, mid)
            if not data:
                raise AppError('MATCH_NOT_FOUND', '比赛记录不存在')
            allowed = {p['id'] for p in data['players']} | {data['host_id']}
            if uid not in allowed and session.user['role'] != 'admin':
                raise AppError('FORBIDDEN', '只能查看自己参与或主持的比赛')
            if data['status'] == 'RUNNING':
                raise AppError('MATCH_RUNNING', '比赛结束后才能查看答案与复盘')
            offset, limit = page(payload, 3, 3)
            data.pop('questions', None)
            rounds = (data.get('result') or {}).get('rounds', [])
            data.update(total_rounds=len(rounds), offset=offset, limit=limit)
            if data.get('result'):
                data['result']['rounds'] = rounds[offset:offset + limit]
                while len(json.dumps(data, ensure_ascii=False).encode()) > 54000 and len(data['result']['rounds']) > 1:
                    data['result']['rounds'].pop()
                    data['limit'] = len(data['result']['rounds'])
            return data
        if kind.startswith('ADMIN_'):
            if session.user['role'] != 'admin':
                raise AppError('FORBIDDEN', '仅管理员可使用此功能')
            if kind == 'ADMIN_QUESTIONS':
                offset, limit = page(payload, 10, 10)
                questions = await asyncio.to_thread(self.store.list_questions)
                return frame_page({'questions': questions[offset:offset + limit], 'categories': self.categories,
                                   'offset': offset, 'limit': limit, 'total': len(questions)}, 'questions')
            if kind == 'ADMIN_SAVE_QUESTION':
                qid = payload.get('question_id')
                if qid is not None and not isinstance(qid, str):
                    raise AppError('INVALID_FIELD', '题目编号无效')
                result = await asyncio.to_thread(self.store.save_question, payload, qid)
                self.categories = await asyncio.to_thread(self.store.categories)
                return result
            if kind == 'ADMIN_REPORTS':
                return await asyncio.to_thread(self.reports)
        if kind == 'LOGOUT':
            await self.expire(session)
            return {'logged_out': True}
        raise AppError('UNKNOWN_TYPE', '未知消息类型')

    def reports(self):
        items = []
        if self.config.reports_dir.exists():
            for path in sorted(self.config.reports_dir.glob('*/summary.json'), reverse=True)[:20]:
                try:
                    if path.stat().st_size <= 200000:
                        data = json.loads(path.read_text(encoding='utf-8'))
                        items.append({'run_id': path.parent.name, 'summary': data,
                                      'log_path': str(path.relative_to(self.config.reports_dir))})
                except (OSError, ValueError):
                    continue
        return {'reports': items, 'server_log': self.log.path.name}

    def room_settings(self, payload):
        mode, category = payload.get('mode', 'manual'), payload.get('category', '')
        if mode not in ('manual', 'auto') or not isinstance(category, str) or category and category not in self.categories:
            raise AppError('INVALID_FIELD', '模式或题目分类无效')
        return mode, category

    @staticmethod
    def require_host(room, uid):
        if room.host_id != uid:
            raise AppError('HOST_ONLY', '仅房主可执行此操作')
