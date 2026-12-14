import os
import secrets
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, delete
pytestmark=pytest.mark.skipif(os.getenv('JOBLENS_MYSQL_TESTS')!='1',reason='需真实 MySQL')

def test_favorites_are_private_persistent_and_idempotent():
    from backend.main import app
    from backend.database import Session
    from backend.models import User, UserSession, Job, Favorite
    accounts=[{'username':'fav_'+secrets.token_hex(6),'password':secrets.token_urlsafe(16)} for _ in range(2)]
    with Session() as db:
        ids=list(db.scalars(select(Job.id).order_by(Job.id).limit(2)))
    try:
        with TestClient(app) as a, TestClient(app) as b:
            assert a.get('/api/favorites').status_code==401
            assert a.get('/favorites',follow_redirects=False).headers['location']=='/login'
            for client,account in zip((a,b),accounts):
                assert client.post('/api/favorites/'+str(ids[0])).status_code in (401,405)
                assert client.put('/api/favorites/'+str(ids[0])).status_code==401
                assert client.delete('/api/favorites/'+str(ids[0])).status_code==401
                assert client.post('/api/auth/register',json=account).status_code==201
                assert client.post('/api/auth/login',json=account).status_code==200
            for job in ids:
                assert a.put('/api/favorites/'+str(job)).status_code==200
                assert a.put('/api/favorites/'+str(job)).status_code==200
            assert a.get('/api/favorites').json()['total']==2
            assert len(a.get('/api/favorites?page_size=1&page=2').json()['items'])==1
            assert b.get('/api/favorites').json()['total']==0
            assert b.delete('/api/favorites/'+str(ids[0])).status_code==200
            assert a.get('/api/favorites').json()['total']==2
            assert a.get('/api/favorites/status',params={'job_ids':ids}).json()['job_ids']==ids
            assert a.put('/api/favorites/9223372036854775807').status_code==404
            assert a.get('/api/favorites?page=0').status_code==422
            a.post('/api/auth/logout')
            assert a.get('/api/favorites').status_code==401
            a.post('/api/auth/login',json=accounts[0])
            assert a.get('/api/favorites').json()['total']==2
            for job in ids:
                assert a.delete('/api/favorites/'+str(job)).status_code==200
                assert a.delete('/api/favorites/'+str(job)).status_code==200
            assert a.get('/api/favorites').json()['total']==0
            assert a.get('/api/jobs?page_size=1').status_code==200
    finally:
        with Session.begin() as db:
            users=list(db.scalars(select(User).where(User.username.in_([x['username'] for x in accounts]))))
            for user in users:
                db.execute(delete(Favorite).where(Favorite.user_id==user.id))
                db.execute(delete(UserSession).where(UserSession.user_id==user.id))
                db.delete(user)
