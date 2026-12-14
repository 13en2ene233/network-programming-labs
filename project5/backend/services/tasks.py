import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
import threading
from backend.config import RAW_DIR
from backend.database import Session
from backend.models import CollectionRun, Source, now
from backend.services.evidence import FileEvidence, new_run_id
from backend.services.persistence import DatabaseEvidence
from backend.services.locking import exclusive_work

pool=ThreadPoolExecutor(max_workers=1,thread_name_prefix='joblens')
guard=threading.Lock()
state={'active':False,'action':None,'error':None}


def submit(action, function, *args):
    with guard:
        if state['active']:
            raise RuntimeError('已有实验任务运行中，请等待完成')
        from backend.services.boss_campaign import read_state
        if read_state().get('status')=='running':
            raise RuntimeError('BOSS累计任务正在运行，请先暂停并等待当前组完成')
        state.update(active=True,action=action,error=None)
    def work():
        try:
            function(*args)
        except Exception as exc:
            with guard:
                state['error']=f'{type(exc).__name__}：任务失败，请查看批次记录及服务日志'
            import logging
            logging.getLogger('joblens').exception('Background task failed: %s',action)
        finally:
            with guard:
                state['active']=False
    pool.submit(work)
    return {'accepted':True,'action':action}


def collect(endpoint=None,scope='first_page_snapshot',max_pages=100):
    raise RuntimeError('当前阶段禁止联网采集，仅允许本地MOHRSS样本导入')
