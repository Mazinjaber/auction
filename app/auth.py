"""Accounts: argon2 password hashing, JWT access tokens, current-user dependency."""

from __future__ import annotations

import logging
import secrets
from datetime import timedelta
from typing import Any

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import Settings
from app.db import User, utcnow
from app.ratelimit import client_ip, enforce

log = logging.getLogger(__name__)
ADMIN_EMAIL = "admin@localhost"
JWT_ALG = "HS256"
_hasher = PasswordHasher()
# Used to keep login timing the same whether or not the email exists.
_DUMMY_HASH = _hasher.hash("not-a-real-password")


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerificationError, InvalidHashError):
        return False


def jwt_secret(settings: Settings) -> str:
    if settings.jwt_secret:
        return settings.jwt_secret
    # Dev fallback: random per process (tokens die on restart). Cached on the settings object.
    cached = getattr(settings, "_dev_jwt_secret", None)
    if cached is None:
        cached = secrets.token_urlsafe(48)
        object.__setattr__(settings, "_dev_jwt_secret", cached)
        log.warning("JWT_SECRET is not set: using a random secret (logins reset on restart).")
    return cached


def create_access_token(settings: Settings, user: User) -> str:
    now = utcnow()
    payload = {
        "sub": str(user.id),
        "iat": now,
        "exp": now + timedelta(minutes=settings.access_token_minutes),
    }
    return jwt.encode(payload, jwt_secret(settings), algorithm=JWT_ALG)


def decode_access_token(settings: Settings, token: str) -> int | None:
    try:
        payload = jwt.decode(token, jwt_secret(settings), algorithms=[JWT_ALG])
        return int(payload["sub"])
    except (jwt.PyJWTError, KeyError, ValueError):
        return None


def get_or_create_admin(session: Session) -> User:
    user = session.scalar(select(User).where(User.email == ADMIN_EMAIL))
    if user is None:
        # password_hash "!" can never verify, so this account is API-key only.
        user = User(email=ADMIN_EMAIL, password_hash="!", plan="pro", is_admin=True)
        session.add(user)
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            user = session.scalar(select(User).where(User.email == ADMIN_EMAIL))
    return user


# --- dependencies --------------------------------------------------------------


def get_session(request: Request):
    with request.app.state.session_factory() as session:
        yield session


def get_app_settings(request: Request) -> Settings:
    return request.app.state.settings


def current_user(
    request: Request,
    session: Session = Depends(get_session),
    authorization: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
) -> User:
    settings: Settings = request.app.state.settings
    if x_api_key and settings.api_key and secrets.compare_digest(x_api_key, settings.api_key):
        return get_or_create_admin(session)
    if authorization and authorization.lower().startswith("bearer "):
        user_id = decode_access_token(settings, authorization[7:].strip())
        if user_id is not None:
            user = session.get(User, user_id)
            if user is not None:
                return user
    raise HTTPException(
        status_code=401,
        detail="Please log in (or send a valid X-API-Key).",
        headers={"WWW-Authenticate": "Bearer"},
    )


# --- routes --------------------------------------------------------------------


class Credentials(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=200)


class LoginIn(BaseModel):
    email: str = Field(max_length=320)
    password: str = Field(max_length=200)


router = APIRouter(prefix="/api/auth", tags=["auth"])


def _token_response(settings: Settings, user: User) -> dict[str, Any]:
    return {
        "access_token": create_access_token(settings, user),
        "token_type": "bearer",
        "user": user.to_dict(),
    }


def auth_rate_limit(request: Request) -> None:
    """Slow down password guessing and sign-up spam (per client IP)."""
    enforce(request.app.state.auth_limiter, client_ip(request), "login attempts")


@router.post("/signup", status_code=201, dependencies=[Depends(auth_rate_limit)])
def signup(
    body: Credentials,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
) -> dict[str, Any]:
    if not settings.allow_signup:
        raise HTTPException(status_code=403, detail="Sign-ups are closed.")
    email = body.email.strip().lower()
    if session.scalar(select(User).where(func.lower(User.email) == email)):
        raise HTTPException(status_code=409, detail="An account with this email already exists.")
    user = User(email=email, password_hash=hash_password(body.password), plan="free")
    session.add(user)
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail="An account with this email exists.") from exc
    return _token_response(settings, user)


@router.post("/login", dependencies=[Depends(auth_rate_limit)])
def login(
    body: LoginIn,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
) -> dict[str, Any]:
    email = body.email.strip().lower()
    user = session.scalar(select(User).where(func.lower(User.email) == email))
    ok = verify_password(user.password_hash if user else _DUMMY_HASH, body.password)
    if not user or not ok:
        raise HTTPException(status_code=401, detail="Wrong email or password.")
    return _token_response(settings, user)


# --- password reset ----------------------------------------------------------------
# A reset token is a short-lived JWT bound to the user's CURRENT password hash, so it
# works once: as soon as the password changes, older reset links stop working.

RESET_MINUTES = 60


def _pw_fingerprint(user: User) -> str:
    import hashlib

    return hashlib.sha256(user.password_hash.encode()).hexdigest()[:16]


def create_reset_token(settings: Settings, user: User) -> str:
    now = utcnow()
    payload = {
        "sub": str(user.id),
        "purpose": "reset",
        "pw": _pw_fingerprint(user),
        "iat": now,
        "exp": now + timedelta(minutes=RESET_MINUTES),
    }
    return jwt.encode(payload, jwt_secret(settings), algorithm=JWT_ALG)


def reset_link(settings: Settings, user: User) -> str:
    return f"{settings.public_base_url.rstrip('/')}/?reset={create_reset_token(settings, user)}"


class ForgotIn(BaseModel):
    email: str = Field(max_length=320)


class ResetIn(BaseModel):
    token: str = Field(max_length=2000)
    password: str = Field(min_length=8, max_length=200)


@router.post("/forgot", dependencies=[Depends(auth_rate_limit)])
async def forgot_password(
    body: ForgotIn,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
) -> dict[str, Any]:
    """Email a reset link. Same answer whether or not the account exists."""
    from app.alerts import send_email

    email_enabled = bool(settings.smtp_host)
    user = session.scalar(select(User).where(func.lower(User.email) == body.email.strip().lower()))
    if user and not user.is_admin and email_enabled:
        text = (
            "Someone asked to reset the password for your Auction VIN Finder account.\n\n"
            f"Open this link within {RESET_MINUTES} minutes to choose a new password:\n"
            f"{reset_link(settings, user)}\n\nIf this wasn't you, ignore this email."
        )
        try:
            await send_email(settings, "Reset your Auction VIN Finder password", text, user.email)
        except Exception as exc:  # noqa: BLE001 - never reveal delivery problems to the caller
            log.error("reset email failed: %s", type(exc).__name__)
    return {
        "ok": True,
        "email_enabled": email_enabled,
        "message": "If that email has an account, a reset link is on its way."
        if email_enabled
        else "Email isn't set up on this site yet. Ask the site owner for a reset link.",
    }


@router.post("/reset")
def reset_password(
    body: ResetIn,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
) -> dict[str, Any]:
    bad = HTTPException(status_code=400, detail="This reset link is invalid or has expired.")
    try:
        payload = jwt.decode(body.token, jwt_secret(settings), algorithms=[JWT_ALG])
    except jwt.PyJWTError as exc:
        raise bad from exc
    if payload.get("purpose") != "reset" or not str(payload.get("sub", "")).isdigit():
        raise bad
    user = session.get(User, int(payload["sub"]))
    if user is None or user.is_admin or payload.get("pw") != _pw_fingerprint(user):
        raise bad  # wrong user, or the password already changed (link used)
    user.password_hash = hash_password(body.password)
    session.commit()
    return _token_response(settings, user)


@router.post("/admin-reset-link")
def admin_reset_link(
    body: ForgotIn,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
) -> dict[str, str]:
    """Admin only: create a reset link to send a customer yourself (works without email)."""
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin only.")
    target = session.scalar(
        select(User).where(func.lower(User.email) == body.email.strip().lower())
    )
    if target is None or target.is_admin:
        raise HTTPException(status_code=404, detail="No customer with that email.")
    return {"url": reset_link(settings, target), "expires_in_minutes": str(RESET_MINUTES)}
