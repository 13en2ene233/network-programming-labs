"""MySQL 会话级互斥，覆盖采集、导入及索引 DDL 实验。"""
from contextlib import contextmanager
from sqlalchemy import text
from backend.database import engine


@contextmanager
def exclusive_work():
    with engine.connect() as connection:
        key = 'joblens:' + str(engine.url.database)
        acquired = connection.scalar(text('SELECT GET_LOCK(:key, 0)'), {'key':key})
        if acquired != 1:
            raise RuntimeError('另一采集、导入或性能实验正在运行')
        try:
            yield
        finally:
            connection.execute(text('SELECT RELEASE_LOCK(:key)'), {'key':key})
