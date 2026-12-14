"""真实 MySQL 索引实验；只操作本项目约定的 city/salary 索引。"""
import hashlib
import json
import platform
import statistics
import time
from sqlalchemy import text
from backend.config import LOG_DIR
from backend.database import Session,engine
from backend.models import BenchmarkRun
from backend.services.evidence import new_run_id
from backend.services.locking import exclusive_work

INDEX='idx_jobs_city_salary'
SQL='SELECT * FROM jobs WHERE city = %(city)s AND salary_min >= %(salary_min)s'
PARAMS={'city':'杭州','salary_min':15000}


def index_columns(connection):
    return list(connection.execute(text('SELECT COLUMN_NAME FROM information_schema.STATISTICS '
        'WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=\'jobs\' AND INDEX_NAME=:name ORDER BY SEQ_IN_INDEX'),
        {'name':INDEX}).scalars())


def measure(connection):
    plan=[dict(r) for r in connection.exec_driver_sql('EXPLAIN '+SQL,PARAMS).mappings()]
    for _ in range(3):
        connection.exec_driver_sql(SQL,PARAMS).fetchall()
    samples=[]
    ids=None
    for _ in range(20):
        start=time.perf_counter_ns()
        rows=connection.exec_driver_sql(SQL,PARAMS).fetchall()
        samples.append((time.perf_counter_ns()-start)/1_000_000)
        current=sorted(row[0] for row in rows)
        if ids is not None and current!=ids:
            raise RuntimeError('测量期间结果变化，实验作废')
        ids=current
    return dict(explain=plan,samples_ms=samples,mean_ms=statistics.mean(samples),
        median_ms=statistics.median(samples),min_ms=min(samples),max_ms=max(samples),
        returned_rows=len(ids),result_hash=hashlib.sha256(json.dumps(ids).encode()).hexdigest(),
        target_index_exists=bool(index_columns(connection)))


def run_benchmark():
    with exclusive_work():
        run_id=new_run_id()
        with Session.begin() as db:
            db.add(BenchmarkRun(id=run_id,status='running'))
        try:
            with engine.connect().execution_options(isolation_level='AUTOCOMMIT') as connection:
                count=connection.scalar(text('SELECT COUNT(*) FROM jobs'))
                if count<1000:
                    raise ValueError('请先导入至少 1000 个岗位')
                existing=index_columns(connection)
                if existing and existing!=['city','salary_min']:
                    raise RuntimeError('同名索引定义不同，未作修改')
                if existing:
                    connection.exec_driver_sql(f'DROP INDEX {INDEX} ON jobs')
                try:
                    before=measure(connection)
                    connection.exec_driver_sql(f'CREATE INDEX {INDEX} ON jobs(city,salary_min)')
                    connection.exec_driver_sql('ANALYZE TABLE jobs').fetchall()
                    after=measure(connection)
                    if before['result_hash']!=after['result_hash']:
                        raise RuntimeError('前后查询结果不一致，实验作废')
                finally:
                    if existing and not index_columns(connection):
                        connection.exec_driver_sql(f'CREATE INDEX {INDEX} ON jobs(city,salary_min)')
                result=dict(id=run_id,row_count=count,sql=SQL,parameters=PARAMS,index=INDEX,
                    warmups=3,repetitions=20,before=before,after=after,
                    mysql_version=connection.scalar(text('SELECT VERSION()')),python=platform.python_version(),
                    platform=platform.platform(),measurement='客户端执行并完整读取结果的耗时；不含 EXPLAIN、建索引与 hash 计算',
                    caveat='MySQL 与操作系统缓存、CPU/内存负载、本机性能、数据规模、重复执行预热均影响耗时。只比较当前环境相对变化；索引未必更快，也可能不被优化器采用。')
            with Session.begin() as db:
                run=db.get(BenchmarkRun,run_id)
                run.status,run.result='completed',result
            LOG_DIR.mkdir(exist_ok=True)
            (LOG_DIR/f'benchmark-{run_id}.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
            return result
        except Exception as exc:
            with Session.begin() as db:
                run=db.get(BenchmarkRun,run_id)
                run.status,run.error='failed',f'{type(exc).__name__}：{exc}' if isinstance(exc,(ValueError,RuntimeError)) else f'{type(exc).__name__}：性能实验失败'
            raise
