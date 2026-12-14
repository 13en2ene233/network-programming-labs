"""把 Collector 真实请求与未经清洗的记录放入同一页级事务。"""
from dataclasses import asdict
from datetime import datetime
import hashlib
import json
from sqlalchemy import insert
from backend.database import Session
from backend.models import CollectionRun, RawRequest, RawRecord
from backend.services.evidence import FileEvidence
from backend.services.arbeitnow import source_job_id
from backend.services.ncss import source_job_id as ncss_id, ENDPOINT as NCSS_ENDPOINT


def stamp(value):
    return datetime.fromisoformat(value).replace(tzinfo=None) if value else None


class DatabaseEvidence:
    def __init__(self, store: FileEvidence):
        self.store = store

    def record(self, attempt):
        self.store.record(attempt)
        self.persist(attempt)

    def persist(self, attempt):
        values = asdict(attempt)
        body = values.pop('body')
        values['collected_at'] = stamp(values['collected_at'])
        with Session.begin() as session:
            request = RawRequest(collection_run_id=self.store.run_id, **values)
            session.add(request)
            session.flush()
            if attempt.success:
                ncss = attempt.request_url.split('?')[0] == NCSS_ENDPOINT
                payload = json.loads(body)
                records = payload['data']['list'] if ncss else payload['data']
                if records:
                    session.execute(insert(RawRecord), [dict(raw_request_id=request.id, ordinal=i,
                        source_job_id=ncss_id(r) if ncss else str(r['job_id'])[:100] if r.get('job_id') else source_job_id(r), raw_json=r,
                        content_hash=hashlib.sha256(json.dumps(r, ensure_ascii=False,
                            sort_keys=True, separators=(',', ':')).encode()).hexdigest())
                        for i, r in enumerate(records)])

    def progress(self, state):
        with Session.begin() as session:
            run = session.get(CollectionRun, self.store.run_id)
            for key in ['status','total_pages','success_pages','failed_pages','processed_pages','raw_record_count']:
                setattr(run, key, state[key])
            run.started_at = stamp(state['started_at'])
            run.ended_at = stamp(state['ended_at'])
            if 'stop_reason' in state:
                run.config = {**run.config, 'stop_reason':state['stop_reason']}
            config = run.config
        self.store.progress({**state, 'config': config})
