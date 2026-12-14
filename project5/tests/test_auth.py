import os
import secrets
import hashlib
from datetime import timedelta
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select
pytestmark=pytest.mark.skipif(os.getenv('JOBLENS_MYSQL_TESTS')!='1',reason='需真实 MySQL')

def test_account_lifecycle_and_permissions():
    from backend.main import app
    from backend.database import Session
    from backend.models import User, UserSession, now
    from backend.routers.auth import hash_password, verify_password
    username='test_'+secrets.token_hex(6)
    password=secrets.token_urlsafe(16)
    body={'username':username,'password':password}
    try:
        with TestClient(app) as c:
            assert c.get('/login').status_code==200
            assert c.get('/register').status_code==200
            assert c.get('/api/admin/overview').status_code==401
            assert c.post('/api/admin/collect').status_code==401
            assert c.get('/admin',follow_redirects=False).headers['location']=='/login'
            assert c.get('/static/admin.html',follow_redirects=False).status_code==303
            assert c.post('/api/auth/register',json={**body,'is_admin':True}).status_code==422
            assert c.post('/api/auth/register',json=body).status_code==201
            assert c.post('/api/auth/register',json=body).status_code==409
            assert c.post('/api/auth/login',json={**body,'password':'incorrect'}).status_code==401
            result=c.post('/api/auth/login',json=body)
            assert result.status_code==200 and result.json()['is_admin'] is False
            assert 'HttpOnly' in result.headers['set-cookie'] and 'SameSite=strict' in result.headers['set-cookie']
            assert c.get('/api/admin/overview').status_code==403
            assert c.post('/api/admin/collect').status_code==403
            assert c.get('/admin',follow_redirects=False).headers['location']=='/'
            assert c.post('/api/auth/logout',headers={'Origin':'https://example.org'}).status_code==403
            token=c.cookies.get('joblens_session')
            with Session.begin() as db:
                user=db.scalar(select(User).where(User.username==username))
                assert user.password_hash!=password and verify_password(password,user.password_hash)
                user.is_admin=True
            assert c.get('/admin').status_code==200
            assert c.get('/api/admin/overview').status_code==200
            assert c.post('/api/auth/logout').status_code==200
            c.cookies.set('joblens_session',token)
            assert c.get('/api/auth/me').json() is None
            assert c.get('/api/admin/overview').status_code==401
            c.cookies.clear()
            c.post('/api/auth/login',json=body)
            token=c.cookies.get('joblens_session')
            with Session.begin() as db:
                row=db.get(UserSession,hashlib.sha256(token.encode()).hexdigest())
                row.expires_at=now()-timedelta(seconds=1)
            assert c.get('/api/auth/me').json() is None
    finally:
        with Session.begin() as db:
            user=db.scalar(select(User).where(User.username==username))
            if user:
                db.execute(delete(UserSession).where(UserSession.user_id==user.id))
                db.delete(user)
