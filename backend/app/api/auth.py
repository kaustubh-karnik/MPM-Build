from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.client_address import client_address
from app.auth.deps import get_optional_user, require_user
from app.auth.limits import login_limiter
from app.auth.service import (
    AuthError,
    authenticate,
    check_setup_token,
    create_api_token,
    create_initial_admin,
    end_session,
    normalize_email,
    setup_required,
    start_session,
)
from app.core.settings import get_mpm_settings
from app.db.models import ApiToken, User
from app.db.session import get_db

router = APIRouter(prefix="/api/auth", tags=["auth"])


class UserOut(BaseModel):
    id: str
    email: str
    displayName: str | None
    isAdmin: bool

    @classmethod
    def from_user(cls, user: User) -> UserOut:
        return cls(id=user.id, email=user.email, displayName=user.display_name, isAdmin=user.is_admin)


class AuthStatus(BaseModel):
    setupRequired: bool
    setupTokenRequired: bool = False
    authenticated: bool
    user: UserOut | None = None


class SetupRequest(BaseModel):
    email: str
    password: str
    displayName: str | None = None
    setupToken: str | None = None


class LoginRequest(BaseModel):
    email: str
    password: str


class TokenCreateRequest(BaseModel):
    name: str


class TokenOut(BaseModel):
    id: str
    name: str
    hint: str
    createdAt: datetime
    lastUsedAt: datetime | None


class TokenCreated(TokenOut):
    token: str


def _set_session_cookie(response: Response, token: str) -> None:
    settings = get_mpm_settings()
    response.set_cookie(
        key=settings.session_cookie_name,
        value=token,
        max_age=settings.session_ttl_hours * 3600,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
        path="/",
    )


def _raise(exc: AuthError) -> None:
    raise HTTPException(status_code=exc.status_code, detail={"message": str(exc)}) from exc


@router.get("/status", response_model=AuthStatus)
def auth_status(user: User | None = Depends(get_optional_user), db: Session = Depends(get_db)):
    settings = get_mpm_settings()
    needs_setup = setup_required(db)
    return AuthStatus(
        setupRequired=needs_setup,
        setupTokenRequired=needs_setup and (bool(settings.setup_token) or settings.is_public),
        authenticated=user is not None,
        user=UserOut.from_user(user) if user else None,
    )


@router.post("/setup", response_model=UserOut, status_code=status.HTTP_201_CREATED)
def first_run_setup(payload: SetupRequest, request: Request, response: Response, db: Session = Depends(get_db)):
    """Create the first admin account. Only allowed while no users exist."""
    try:
        if setup_required(db):
            check_setup_token(payload.setupToken)
        user = create_initial_admin(db, payload.email, payload.password, payload.displayName)
    except AuthError as exc:
        _raise(exc)
    token = start_session(db, user, request.headers.get("user-agent"))
    _set_session_cookie(response, token)
    return UserOut.from_user(user)


@router.post("/login", response_model=UserOut)
def login(payload: LoginRequest, request: Request, response: Response, db: Session = Depends(get_db)):
    address, email = client_address(request), normalize_email(payload.email)
    if not login_limiter.attempt(address, email):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={"message": "Too many failed attempts. Try again in a few minutes."},
        )
    user = authenticate(db, payload.email, payload.password)
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail={"message": "Invalid email or password"})
    login_limiter.succeeded(address, email)
    token = start_session(db, user, request.headers.get("user-agent"))
    _set_session_cookie(response, token)
    return UserOut.from_user(user)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(request: Request, db: Session = Depends(get_db)):
    settings = get_mpm_settings()
    end_session(db, request.cookies.get(settings.session_cookie_name))
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    response.delete_cookie(settings.session_cookie_name, path="/")
    return response


@router.get("/me", response_model=UserOut)
def me(user: User = Depends(require_user)):
    return UserOut.from_user(user)


@router.get("/tokens", response_model=list[TokenOut])
def list_tokens(user: User = Depends(require_user), db: Session = Depends(get_db)):
    records = db.scalars(select(ApiToken).where(ApiToken.user_id == user.id).order_by(ApiToken.created_at.desc()))
    return [
        TokenOut(id=r.id, name=r.name, hint=r.token_hint, createdAt=r.created_at, lastUsedAt=r.last_used_at)
        for r in records
    ]


@router.post("/tokens", response_model=TokenCreated, status_code=status.HTTP_201_CREATED)
def create_token(payload: TokenCreateRequest, user: User = Depends(require_user), db: Session = Depends(get_db)):
    """Returns the token value once; only its hash is stored."""
    try:
        record, token = create_api_token(db, user, payload.name)
    except AuthError as exc:
        _raise(exc)
    return TokenCreated(
        id=record.id,
        name=record.name,
        hint=record.token_hint,
        createdAt=record.created_at,
        lastUsedAt=None,
        token=token,
    )


@router.delete("/tokens/{token_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_token(token_id: str, user: User = Depends(require_user), db: Session = Depends(get_db)):
    record = db.get(ApiToken, token_id)
    if record is None or record.user_id != user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail={"message": "Token not found"})
    db.delete(record)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
