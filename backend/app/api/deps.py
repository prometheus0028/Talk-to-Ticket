"""Shared FastAPI dependencies for auth, CSRF, settings, and DB access."""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import Depends, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.crypto import sha256_hex
from app.core.errors import AppError
from app.core.policy import ensure_interactive_user
from app.core.security import SessionManager
from app.db.base import get_db
from app.db.models import RevokedSession, User


@dataclass(frozen=True)
class AuthContext:
    user: User
    session_nonce: str
    session_csrf: str


def get_session_manager(settings: Settings = Depends(get_settings)) -> SessionManager:
    return SessionManager(settings)


def get_auth_context(
    request: Request,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    session_manager: SessionManager = Depends(get_session_manager),
) -> AuthContext:
    """Resolve authenticated interactive user from signed HttpOnly cookie."""
    raw_cookie = request.cookies.get(settings.session_cookie_name)
    if not raw_cookie:
        raise AppError(
            code="AUTHENTICATION_REQUIRED",
            message="Please sign in to access this resource.",
            status_code=status.HTTP_401_UNAUTHORIZED,
            next_action="Sign in via the login screen.",
        )
    claims = session_manager.verify_session_token(raw_cookie)
    if claims is None:
        raise AppError(
            code="SESSION_EXPIRED",
            message="Your session has expired or is invalid.",
            status_code=status.HTTP_401_UNAUTHORIZED,
            next_action="Sign in again to continue.",
        )
    # Reject sessions explicitly revoked via logout (prevents cookie replay).
    revoked = db.scalar(
        select(RevokedSession.id).where(RevokedSession.nonce_hash == sha256_hex(claims["sid"]))
    )
    if revoked is not None:
        raise AppError(
            code="SESSION_REVOKED",
            message="Your session has been signed out. Please sign in again.",
            status_code=status.HTTP_401_UNAUTHORIZED,
            next_action="Sign in again to continue.",
        )
    user = db.get(User, claims["uid"])
    if user is None or user.tenant_id != claims["tid"]:
        raise AppError(
            code="SESSION_INVALID",
            message="Session account could not be verified.",
            status_code=status.HTTP_401_UNAUTHORIZED,
        )
    ensure_interactive_user(user)
    return AuthContext(user=user, session_nonce=claims["sid"], session_csrf=claims["csrf"])


def get_current_user(auth: AuthContext = Depends(get_auth_context)) -> User:
    return auth.user


def require_csrf(
    request: Request,
    auth: AuthContext = Depends(get_auth_context),
    settings: Settings = Depends(get_settings),
) -> AuthContext:
    """Verify constant-time double-submit CSRF token for state-changing requests."""
    header_token = request.headers.get(settings.csrf_header_name)
    cookie_token = request.cookies.get(settings.csrf_cookie_name)
    if not SessionManager.verify_csrf(auth.session_csrf, header_token, cookie_token):
        raise AppError(
            code="CSRF_VALIDATION_FAILED",
            message="Security token validation failed. Refresh and try again.",
            status_code=status.HTTP_403_FORBIDDEN,
            next_action="Reload the page and retry the action.",
        )
    return auth
