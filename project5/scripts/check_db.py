"""只检查 MySQL 登录与版本，不创建数据库、不改密码、不输出密码。"""
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError
from backend.config import DATABASE_URL


def main():
    engine = create_engine(DATABASE_URL.set(database=''), connect_args={'connect_timeout': 3})
    try:
        with engine.connect() as connection:
            version = connection.execute(text('SELECT VERSION()')).scalar_one()
            print(f'MySQL 连接成功，版本 {version}')
            if not version.startswith('8.'):
                print('当前版本不是任务书要求的 MySQL 8，请先确认版本。')
                return 2
            exists = connection.execute(text('SELECT SCHEMA_NAME FROM information_schema.SCHEMATA '
                'WHERE SCHEMA_NAME = :name'), {'name': DATABASE_URL.database}).scalar_one_or_none()
            print('项目数据库已存在。' if exists else '项目数据库尚未创建；连接通过后由初始化阶段创建。')
        return 0
    except SQLAlchemyError as exc:
        code = getattr(getattr(exc, 'orig', None), 'args', [None])[0]
        if code == 1045:
            print('登录被拒绝（1045）。请检查 project5/.env 的 MYSQL_USER 和 MYSQL_PASSWORD。')
        elif code in (2003, 2002):
            print('无法连接 MySQL。请检查服务是否运行，以及 MYSQL_HOST / MYSQL_PORT。')
        else:
            print(f'连接失败，MySQL 错误编号：{code}。没有修改数据库。')
        return 1
    finally:
        engine.dispose()


if __name__ == '__main__':
    sys.exit(main())
