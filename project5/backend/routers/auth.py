import hashlib
import hmac
import secrets
from datetime import timedelta
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, delete
from sqlalchemy.exc import IntegrityError
from backend.database import get_db
from backend.models import User, UserSession, now

router = APIRouter(prefix='/api/auth', tags=['账号'])
COOKIE = 'joblens_session'

def hash_password(password):
    salt = secrets.token_hex(16)
    return salt + ':' + hashlib.scrypt(password.encode(), salt=salt.encode(), n=16384, r=8, p=1).hex()

def verify_password(password, encoded):
    salt, expected = encoded.split(':')
    actual = hashlib.scrypt(password.encode(), salt=salt.encode(), n=16384, r=8, p=1).hex()
    return hmac.compare_digest(actual, expected)

def current_user(request: Request, db=Depends(get_db)):
    token = request.cookies.get(COOKIE)
    if not token:
        return None
    session = db.get(UserSession, hashlib.sha256(token.encode()).hexdigest())
    return db.get(User, session.user_id) if session and session.expires_at > now() else None

def require_admin(user=Depends(current_user)):
    if user is None:
        raise HTTPException(401, '请先登录管理员账号')
    if not user.is_admin:
        raise HTTPException(403, '此功能仅管理员可用')
    return user

class Credentials(BaseModel):
    model_config = ConfigDict(extra='forbid')
    username: str = Field(min_length=3, max_length=40, pattern=r'^[a-zA-Z0-9_]+$')
    password: str = Field(min_length=8, max_length=128)

def public_user(user):
    return {'username': user.username, 'is_admin': user.is_admin}

@router.post('/register', status_code=201)
def register(body: Credentials, db=Depends(get_db)):
    user = User(username=body.username.lower(), password_hash=hash_password(body.password), is_admin=False)
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, '该用户名已注册')
    return public_user(user)

@router.post('/login')
def login(body: Credentials, response: Response, request: Request, db=Depends(get_db)):
    user = db.scalar(select(User).where(User.username == body.username.lower()))
    if not user or not verify_password(body.password, user.password_hash):
        raise HTTPException(401, '用户名或密码错误')
    old = request.cookies.get(COOKIE)
    if old:
        db.execute(delete(UserSession).where(UserSession.token_hash == hashlib.sha256(old.encode()).hexdigest()))
    db.execute(delete(UserSession).where(UserSession.expires_at <= now()))
    token = secrets.token_urlsafe(32)
    db.add(UserSession(token_hash=hashlib.sha256(token.encode()).hexdigest(), user_id=user.id, expires_at=now()+timedelta(hours=12)))
    db.commit()
    response.set_cookie(COOKIE, token, httponly=True, samesite='strict', secure=request.url.scheme=='https', max_age=43200, path='/')
    return public_user(user)

@router.get('/me')
def me(user=Depends(current_user)):
    return public_user(user) if user else None

@router.post('/logout')
def logout(request: Request, response: Response, db=Depends(get_db)):
    token = request.cookies.get(COOKIE)
    if token:
        db.execute(delete(UserSession).where(UserSession.token_hash == hashlib.sha256(token.encode()).hexdigest()))
        db.commit()
    response.delete_cookie(COOKIE, path='/')
    return {'ok': True}


def require_user(user=Depends(current_user)):
    if user is None:
        raise HTTPException(401, '请先登录后再收藏岗位')
    return user
