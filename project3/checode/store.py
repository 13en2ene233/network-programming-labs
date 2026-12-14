import hashlib
import json
import secrets
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from .verdict import summarize

VERSION = '1.1.0-py311'
ACTIVE = ('QUEUED', 'RUNNING')


class ClosingConnection(sqlite3.Connection):
    def __exit__(self, *args):
        try:
            return super().__exit__(*args)
        finally:
            self.close()


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


class Conflict(Exception):
    def __init__(self, message, status=409):
        self.message, self.status = message, status


class Store:
    def __init__(self, root, lease=15, max_attempts=3):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        for directory in ('inputs', 'results', 'tmp'):
            (self.root / directory).mkdir(exist_ok=True)
        self.path = self.root / 'checode.sqlite3'
        self.lease, self.max_attempts = lease, max_attempts
        with self.connect() as db:
            db.executescript('''
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS users(token TEXT PRIMARY KEY, created REAL);
                CREATE TABLE IF NOT EXISTS tasks(
                    id TEXT PRIMARY KEY, owner TEXT NOT NULL, fingerprint TEXT NOT NULL,
                    name TEXT NOT NULL, input_hash TEXT NOT NULL, input_path TEXT NOT NULL,
                    types TEXT NOT NULL, rules TEXT NOT NULL, version TEXT NOT NULL,
                    state TEXT NOT NULL, attempt INTEGER NOT NULL DEFAULT 0,
                    worker TEXT, lease_token TEXT, expires REAL,
                    progress TEXT NOT NULL DEFAULT '{}', error TEXT,
                    result_path TEXT, result_hash TEXT, created REAL NOT NULL, updated REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS task_owner ON tasks(owner, created);
                CREATE INDEX IF NOT EXISTS task_queue ON tasks(state, created);
                CREATE INDEX IF NOT EXISTS task_content ON tasks(owner, fingerprint, state);
                CREATE TABLE IF NOT EXISTS requests(
                    owner TEXT, request_id TEXT, fingerprint TEXT, task_id TEXT,
                    PRIMARY KEY(owner, request_id));
                CREATE TABLE IF NOT EXISTS workers(
                    id TEXT PRIMARY KEY, label TEXT NOT NULL, seen REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS attempts(
                    task_id TEXT, number INTEGER, worker TEXT, started REAL, ended REAL,
                    outcome TEXT, reason TEXT, PRIMARY KEY(task_id,number));
                CREATE TABLE IF NOT EXISTS events(
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT,
                    at REAL, attempt INTEGER, kind TEXT, detail TEXT);
            ''')

            if 'verdict' not in {row['name'] for row in db.execute('PRAGMA table_info(tasks)')}:
                db.execute("ALTER TABLE tasks ADD COLUMN verdict TEXT NOT NULL DEFAULT '{}'")

    def connect(self):
        db = sqlite3.connect(self.path, timeout=15, factory=ClosingConnection)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('PRAGMA synchronous=FULL')
        return db

    @contextmanager
    def transaction(self):
        db = self.connect()
        try:
            db.execute('BEGIN IMMEDIATE')
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def event(self, db, task, kind, detail):
        db.execute('INSERT INTO events(task_id,at,attempt,kind,detail) VALUES(?,?,?,?,?)',
                   (task['id'], time.time(), task['attempt'], kind, detail))

    def session(self):
        token = secrets.token_urlsafe(32)
        with self.transaction() as db:
            db.execute('INSERT INTO users VALUES(?,?)', (digest(token), time.time()))
        return token

    def authorize(self, token):
        owner = digest(token)
        with self.connect() as db:
            if not db.execute('SELECT 1 FROM users WHERE token=?', (owner,)).fetchone():
                raise Conflict('访问凭据无效，请恢复凭据或建立新工作空间。', 401)
        return owner

    def submit(self, owner, request_id, name, sha, path, types, rules):
        payload = [sha, sorted(types), sorted(rules)]
        fingerprint = digest(json.dumps([*payload, VERSION]))
        with self.transaction() as db:
            previous = db.execute('''SELECT r.task_id, r.fingerprint, t.version
                                     FROM requests r JOIN tasks t ON t.id=r.task_id
                                     WHERE r.owner=? AND r.request_id=?''',
                                  (owner, request_id)).fetchone()
            if previous:
                # An exact retry also works after the checker has been upgraded.
                if previous['fingerprint'] != digest(json.dumps([*payload, previous['version']])):
                    raise Conflict('相同 request_id 的文件或检查选项不一致。')
                return previous['task_id'], True
            old = db.execute("SELECT id FROM tasks WHERE owner=? AND fingerprint=? AND state IN ('QUEUED','RUNNING','SUCCEEDED') ORDER BY created DESC LIMIT 1",
                             (owner, fingerprint)).fetchone()
            if old:
                task_id, reused = old['id'], True
            else:
                total = db.execute("SELECT count(*) FROM tasks WHERE state IN ('QUEUED','RUNNING')").fetchone()[0]
                personal = db.execute("SELECT count(*) FROM tasks WHERE owner=? AND state IN ('QUEUED','RUNNING')", (owner,)).fetchone()[0]
                if total >= 100 or personal >= 20:
                    raise Conflict('等待任务已达到上限，请稍后提交。', 429)
                task_id, reused, now = uuid.uuid4().hex, False, time.time()
                db.execute('''INSERT INTO tasks(id,owner,fingerprint,name,input_hash,input_path,types,rules,version,state,created,updated)
                              VALUES(?,?,?,?,?,?,?,?,?,'QUEUED',?,?)''',
                           (task_id, owner, fingerprint, name, sha, str(path), json.dumps(types), json.dumps(rules), VERSION, now, now))
                self.event(db, {'id': task_id, 'attempt': 0}, 'QUEUED', '文件已保存，等待执行')
            db.execute('INSERT INTO requests VALUES(?,?,?,?)', (owner, request_id, fingerprint, task_id))
            if reused:
                task = db.execute('SELECT * FROM tasks WHERE id=?', (task_id,)).fetchone()
                self.event(db, task, 'REUSED', '相同内容和规则，复用已有任务')
            return task_id, reused

    def get(self, task_id, owner=None):
        with self.connect() as db:
            row = db.execute('SELECT * FROM tasks WHERE id=?', (task_id,)).fetchone()
        if not row or (owner is not None and row['owner'] != owner):
            raise Conflict('任务不存在或不属于当前工作空间。', 404)
        return dict(row)

    def public(self, task, detail=False):
        visible = {k: v for k, v in task.items() if k not in ('owner', 'fingerprint', 'lease_token', 'input_path', 'result_path')}
        for key in ('types', 'rules', 'progress', 'verdict'):
            visible[key] = json.loads(visible[key])
        if detail:
            with self.connect() as db:
                visible['events'] = [dict(r) for r in db.execute('SELECT * FROM events WHERE task_id=? ORDER BY seq', (task['id'],))]
                visible['attempts'] = [dict(r) for r in db.execute('SELECT * FROM attempts WHERE task_id=? ORDER BY number', (task['id'],))]
        return visible

    def expire(self):
        with self.transaction() as db:
            now = time.time()
            for task in db.execute("SELECT * FROM tasks WHERE state='RUNNING' AND expires<=?", (now,)).fetchall():
                state = 'FAILED' if task['attempt'] >= self.max_attempts else 'QUEUED'
                reason = '租约到期，执行节点未及时续租'
                db.execute('UPDATE attempts SET ended=?,outcome=?,reason=? WHERE task_id=? AND number=?',
                           (now, 'EXPIRED', reason, task['id'], task['attempt']))
                db.execute("UPDATE tasks SET state=?,worker=NULL,lease_token=NULL,expires=NULL,progress='{}',error=?,updated=? WHERE id=?",
                           (state, reason, now, task['id']))
                self.event(db, task, 'LEASE_EXPIRED', reason + ('；重新排队' if state == 'QUEUED' else '；已达重试上限'))

    def claim(self, worker, label):
        self.expire()
        with self.transaction() as db:
            now = time.time()
            db.execute('INSERT INTO workers VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET seen=excluded.seen,label=excluded.label', (worker, label, now))
            # A retry after a lost claim response returns the original live lease.
            task = db.execute("SELECT * FROM tasks WHERE state='RUNNING' AND worker=?", (worker,)).fetchone()
            if task:
                return dict(task)
            task = db.execute("SELECT * FROM tasks WHERE state='QUEUED' ORDER BY created,id LIMIT 1").fetchone()
            if not task:
                return None
            attempt = task['attempt'] + 1
            db.execute("UPDATE tasks SET state='RUNNING',attempt=?,worker=?,lease_token=?,expires=?,error=NULL,progress='{}',updated=? WHERE id=?",
                       (attempt, worker, secrets.token_urlsafe(24), now + self.lease, now, task['id']))
            db.execute('INSERT INTO attempts VALUES(?,?,?,?,NULL,NULL,NULL)', (task['id'], attempt, worker, now))
            result = dict(db.execute('SELECT * FROM tasks WHERE id=?', (task['id'],)).fetchone())
            self.event(db, result, 'RUNNING', f'{label} 领取第 {attempt} 轮执行')
            return result

    def valid(self, task, worker, attempt, token):
        return (task and task['state'] == 'RUNNING' and task['worker'] == worker
                and task['attempt'] == attempt and secrets.compare_digest(task['lease_token'] or '', token)
                and task['expires'] > time.time())

    def heartbeat(self, task_id, worker, attempt, token, progress):
        with self.transaction() as db:
            task = db.execute('SELECT * FROM tasks WHERE id=?', (task_id,)).fetchone()
            if not self.valid(task, worker, attempt, token):
                raise Conflict('执行资格已失效，请停止本轮处理。')
            now = time.time()
            db.execute('UPDATE workers SET seen=? WHERE id=?', (now, worker))
            db.execute('UPDATE tasks SET expires=?,progress=?,updated=? WHERE id=?',
                       (now + self.lease, json.dumps(progress, ensure_ascii=False), now, task_id))
            return now + self.lease

    def finish(self, task_id, worker, attempt, token, result=None, error=None, retryable=False):
        # Immutable candidate written before publishing its index. Orphans are never downloadable.
        sha = path = None
        if result is not None:
            raw = json.dumps(result, ensure_ascii=False, sort_keys=True).encode()
            sha = hashlib.sha256(raw).hexdigest()
            path = self.root / 'results' / f'{task_id}-{attempt}-{sha}.json'
            tmp = self.root / 'tmp' / uuid.uuid4().hex
            with tmp.open('wb') as stream:
                stream.write(raw)
                stream.flush()
                import os
                os.fsync(stream.fileno())
            tmp.replace(path)
        rejected = False
        with self.transaction() as db:
            task = db.execute('SELECT * FROM tasks WHERE id=?', (task_id,)).fetchone()
            if (task and task['state'] == 'SUCCEEDED' and task['attempt'] == attempt
                    and task['worker'] == worker and secrets.compare_digest(task['lease_token'] or '', token)
                    and sha == task['result_hash']):
                return {'accepted': True, 'duplicate': True}
            if not self.valid(task, worker, attempt, token):
                if task:
                    self.event(db, task, 'RESULT_REJECTED', f'拒绝第 {attempt} 轮的迟到或冲突结果')
                rejected = True
            else:
                now = time.time()
                state = 'SUCCEEDED' if result is not None else ('QUEUED' if retryable and attempt < self.max_attempts else 'FAILED')
                db.execute('UPDATE tasks SET state=?,error=?,result_path=?,result_hash=?,updated=? WHERE id=?',
                           (state, error, str(path) if path else None, sha, now, task_id))
                if result is not None:
                    db.execute('UPDATE tasks SET verdict=? WHERE id=?', (json.dumps(summarize(result), ensure_ascii=False), task_id))
                db.execute('UPDATE attempts SET ended=?,outcome=?,reason=? WHERE task_id=? AND number=?',
                           (now, 'SUCCEEDED' if result is not None else 'FAILED', error, task_id, attempt))
                self.event(db, task, state, '完整结果已接受' if result is not None else error)
        if rejected:
            raise Conflict('结果被拒绝：任务终止、租约过期或执行轮次已改变。')
        return {'accepted': True, 'duplicate': False}

    def cancel(self, task_id, owner):
        with self.transaction() as db:
            task = db.execute('SELECT * FROM tasks WHERE id=? AND owner=?', (task_id, owner)).fetchone()
            if not task:
                raise Conflict('任务不存在。', 404)
            if task['state'] not in ACTIVE:
                return task['state']
            now = time.time()
            db.execute("UPDATE tasks SET state='CANCELLED',updated=?,error='用户取消任务' WHERE id=?", (now, task_id))
            db.execute("UPDATE attempts SET ended=?,outcome='CANCELLED',reason='用户取消任务' WHERE task_id=? AND ended IS NULL", (now, task_id))
            self.event(db, task, 'CANCELLED', '用户取消任务，后续结果不再接受')
            return 'CANCELLED'
