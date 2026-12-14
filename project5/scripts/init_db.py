"""创建项目库和缺失表，不删除现有数据。"""
from pathlib import Path
import re
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sqlalchemy import create_engine, text, select
from backend.config import DATABASE_URL, SOURCE_BASE_URL
from backend.database import engine, Session
from backend.models import Base, Source


def main():
    name = DATABASE_URL.database
    if not re.fullmatch(r'[A-Za-z0-9_]+', name):
        raise ValueError('数据库名只允许字母、数字与下划线')
    server = create_engine(DATABASE_URL.set(database=''))
    with server.begin() as connection:
        connection.execute(text(f'CREATE DATABASE IF NOT EXISTS `{name}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci'))
    server.dispose()
    Base.metadata.create_all(engine)
    from scripts.migrate_mohrss import migrate
    migrate()
    print(f'Initialized {name}: {len(Base.metadata.tables)} tables (existing data preserved).')


if __name__ == '__main__':
    main()
