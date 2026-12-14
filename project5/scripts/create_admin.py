"""Create an administrator locally; public registration never grants this role."""
import sys
import getpass
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sqlalchemy import select
from backend.database import Session
from backend.models import User
from backend.routers.auth import Credentials, hash_password

if __name__ == '__main__':
    username=input('Administrator username: ').strip()
    password=getpass.getpass('Password (8+ characters): ')
    if password != getpass.getpass('Repeat password: '):
        raise SystemExit('Passwords do not match')
    body=Credentials(username=username,password=password)
    with Session.begin() as db:
        if db.scalar(select(User).where(User.username==body.username.lower())):
            raise SystemExit('Username exists; choose a new administrator username')
        db.add(User(username=body.username.lower(),password_hash=hash_password(body.password),is_admin=True))
    print('Administrator created. Sign in at /login.')
