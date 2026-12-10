from __future__ import annotations

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.auth.service import user_for_api_token, user_for_session_token
from app.core.settings import get_mpm_settings
from app.db.models import User
from app.db.session import get_db


def _bearer_token(request: Request) -> str | None:
    header = request.headers.get("authorization") or ""
    scheme, _, value = header.partition(" ")
    if scheme.lower() == "bearer" and value.strip():
        return value.strip()
    return None


def get_optional_user(request: Request, db: Session = Depends(get_db)) -> User | None:
    bearer = _bearer_token(request)
    if bearer:
        return user_for_api_token(db, bearer)
    cookie = request.cookies.get(get_mpm_settings().session_cookie_name)
    return user_for_session_token(db, cookie)


def require_user(user: User | None = Depends(get_optional_user)) -> User:
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"message": "Authentication required"},
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


def require_admin(user: User = Depends(require_user)) -> User:
    if not user.is_admin:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail={"message": "Admin only"})
    return user
