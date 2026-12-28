"""Atlassian OAuth 2.0 (3LO) authorization URL, state CSRF binding, and token exchange."""

from __future__ import annotations

import base64
import hashlib
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.crypto import TokenCipher, generate_random_token, sha256_hex
from app.db.models import OAuthState

ATLASSIAN_AUTHORIZE_URL = "https://auth.atlassian.com/authorize"
ATLASSIAN_TOKEN_URL = "https://auth.atlassian.com/oauth/token"  # noqa: S105


def generate_pkce_pair() -> tuple[str, str]:
    """Return (code_verifier, S256 code_challenge) per RFC 7636."""
    verifier = generate_random_token(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


class OAuthError(RuntimeError):
    """Safe OAuth error code & user-facing message."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def create_oauth_authorization_request(
    db: Session,
    *,
    settings: Settings,
    tenant_id: str,
    user_id: str,
    session_nonce: str,
    redirect_after: str = "/jira",
) -> str:
    """Persist one-time hashed OAuth state bound to user+session and return Atlassian authorize URL."""
    raw_state = generate_random_token(32)
    code_verifier, code_challenge = generate_pkce_pair()
    cipher = TokenCipher(settings)
    expires_at = datetime.now(UTC) + timedelta(seconds=settings.oauth_state_ttl_seconds)
    # Only allow relative in-app redirect targets to prevent open redirects.
    safe_redirect = (
        redirect_after
        if redirect_after.startswith("/") and not redirect_after.startswith("//")
        else "/jira"
    )
    record = OAuthState(
        state_hash=sha256_hex(raw_state),
        tenant_id=tenant_id,
        user_id=user_id,
        session_nonce=session_nonce,
        code_verifier_encrypted=cipher.encrypt(code_verifier),
        redirect_after=safe_redirect,
        expires_at=expires_at,
    )
    db.add(record)
    db.commit()
    params = {
        "audience": "api.atlassian.com",
        "client_id": settings.atlassian_client_id,
        "scope": settings.atlassian_scopes,
        "redirect_uri": settings.atlassian_redirect_uri,
        "state": raw_state,
        "response_type": "code",
        "prompt": "consent",
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    return f"{ATLASSIAN_AUTHORIZE_URL}?{urlencode(params)}"


def consume_oauth_state(
    db: Session,
    *,
    raw_state: str,
    user_id: str,
    tenant_id: str,
    session_nonce: str,
) -> OAuthState:
    """Validate OAuth state existence, expiry, one-time use, and initiating user/session binding."""
    if not raw_state:
        raise OAuthError("OAUTH_STATE_MISSING", "Missing OAuth state parameter.")
    state_hash = sha256_hex(raw_state)
    record = db.scalar(select(OAuthState).where(OAuthState.state_hash == state_hash))
    if record is None:
        raise OAuthError("OAUTH_STATE_INVALID", "Invalid OAuth state. Restart the Jira connection flow.")
    if record.used_at is not None:
        raise OAuthError("OAUTH_STATE_REPLAYED", "OAuth callback state was already used.")
    now = datetime.now(UTC)
    expires = record.expires_at if record.expires_at.tzinfo else record.expires_at.replace(tzinfo=UTC)
    if expires < now:
        raise OAuthError("OAUTH_STATE_EXPIRED", "OAuth authorization session expired. Please reconnect.")
    if (
        record.user_id != user_id
        or record.tenant_id != tenant_id
        or record.session_nonce != session_nonce
    ):
        raise OAuthError(
            "OAUTH_STATE_USER_MISMATCH",
            "OAuth callback does not match the initiating user session.",
        )
    record.used_at = now
    db.commit()
    return record


def exchange_authorization_code(
    *,
    settings: Settings,
    code: str,
    code_verifier: str | None = None,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Exchange Atlassian authorization code for access & refresh tokens server-side."""
    owns = client is None
    http = client or httpx.Client(timeout=settings.jira_request_timeout_seconds)
    payload: dict[str, Any] = {
        "grant_type": "authorization_code",
        "client_id": settings.atlassian_client_id,
        "client_secret": settings.atlassian_client_secret,
        "code": code,
        "redirect_uri": settings.atlassian_redirect_uri,
    }
    if code_verifier:
        payload["code_verifier"] = code_verifier
    try:
        resp = http.post(ATLASSIAN_TOKEN_URL, json=payload)
    except httpx.HTTPError as exc:
        raise OAuthError("OAUTH_EXCHANGE_FAILED", "Could not reach Atlassian token endpoint.") from exc
    finally:
        if owns:
            http.close()

    if resp.status_code >= 400:
        raise OAuthError("OAUTH_EXCHANGE_REJECTED", "Atlassian rejected the authorization code exchange.")
    data: dict[str, Any] = resp.json()
    if not data.get("access_token"):
        raise OAuthError("OAUTH_TOKEN_MISSING", "Atlassian token response did not include an access token.")
    return data


def refresh_access_token(
    *,
    settings: Settings,
    refresh_token: str,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Refresh Atlassian OAuth 3LO access token server-side."""
    owns = client is None
    http = client or httpx.Client(timeout=settings.jira_request_timeout_seconds)
    try:
        resp = http.post(
            ATLASSIAN_TOKEN_URL,
            json={
                "grant_type": "refresh_token",
                "client_id": settings.atlassian_client_id,
                "client_secret": settings.atlassian_client_secret,
                "refresh_token": refresh_token,
            },
        )
    except httpx.HTTPError as exc:
        raise OAuthError("TOKEN_REFRESH_FAILED", "Could not reach Atlassian token endpoint.") from exc
    finally:
        if owns:
            http.close()
    if resp.status_code >= 400:
        raise OAuthError("TOKEN_REFRESH_REJECTED", "Jira token refresh failed. Reconnect Jira.")
    data: dict[str, Any] = resp.json()
    return data
