"""Password hashing, signed session cookies, and CSRF validation."""

from __future__ import annotations

import hashlib
import hmac
from typing import Any

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from app.core.config import Settings
from app.core.crypto import generate_random_token

_password_hasher = PasswordHasher()


def hash_password(password: str) -> str:
    """Hash a plaintext password using Argon2id."""
    return _password_hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    """Verify plaintext password against Argon2id hash in constant time."""
    if not password or not password_hash:
        return False
    try:
        return _password_hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def _effective_session_secret(settings: Settings) -> str:
    if settings.uses_dev_session_secret:
        if settings.is_production:
            raise ValueError("SESSION_SECRET_KEY must be configured in production.")
        return hashlib.sha256(b"talk-to-ticket-local-dev-only-session-key").hexdigest()
    return settings.session_secret_key


class SessionManager:
    """Creates and verifies signed HttpOnly session tokens and CSRF tokens."""

    def __init__(self, settings: Settings) -> None:
        self._serializer = URLSafeTimedSerializer(
            secret_key=_effective_session_secret(settings),
            salt="ttt-session-v1",
        )
        self._max_age = settings.session_max_age_seconds

    def create_session_token(
        self, *, user_id: str, tenant_id: str, session_nonce: str | None = None
    ) -> tuple[str, str]:
        """Return (signed_session_cookie, csrf_token)."""
        nonce = session_nonce or generate_random_token(16)
        csrf_token = generate_random_token(24)
        payload: dict[str, Any] = {
            "uid": user_id,
            "tid": tenant_id,
            "sid": nonce,
            "csrf": csrf_token,
        }
        return self._serializer.dumps(payload), csrf_token

    def verify_session_token(self, token: str) -> dict[str, str] | None:
        """Validate session cookie signature and expiry; return claims or None."""
        if not token:
            return None
        try:
            data = self._serializer.loads(token, max_age=self._max_age)
        except (BadSignature, SignatureExpired):
            return None
        if not isinstance(data, dict):
            return None
        uid = data.get("uid")
        tid = data.get("tid")
        sid = data.get("sid")
        csrf = data.get("csrf")
        if not all(isinstance(v, str) and v for v in (uid, tid, sid, csrf)):
            return None
        return {"uid": str(uid), "tid": str(tid), "sid": str(sid), "csrf": str(csrf)}

    @staticmethod
    def verify_csrf(session_csrf: str, header_csrf: str | None, cookie_csrf: str | None) -> bool:
        """Double-submit + session-bound constant-time CSRF check."""
        if not session_csrf or not header_csrf or not cookie_csrf:
            return False
        return hmac.compare_digest(session_csrf, header_csrf) and hmac.compare_digest(
            session_csrf, cookie_csrf
        )
