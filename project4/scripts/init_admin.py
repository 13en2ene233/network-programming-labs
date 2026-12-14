import argparse
from getpass import getpass

from quiz.config import Config
from quiz.errors import AppError
from quiz.store import Store


def main():
    parser = argparse.ArgumentParser(description='本机创建管理员；不会提升已有普通账号')
    parser.add_argument('--username', default='admin')
    parser.add_argument('--nickname', default='题库管理员')
    args = parser.parse_args()
    password = getpass('管理员密码（至少8字符）: ')
    if password != getpass('再次输入: '):
        raise SystemExit('两次密码不一致')
    store = Store(Config.database)
    try:
        user = store.create_user(args.username, args.nickname, password, 'admin')
        print(f'已创建管理员：{user["username"]}')
    except AppError as exc:
        raise SystemExit(exc.message)
    finally:
        store.close()


if __name__ == '__main__':
    main()
