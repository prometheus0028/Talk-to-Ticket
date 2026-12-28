"""Slice 1 tests: Jira OAuth 3LO, token encryption, permissions, JQL safety, and adapter errors."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
import respx
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.crypto import TokenCipher, sha256_hex
from app.db.models import JiraConnection, JiraConnectionState, OAuthState, UserRole
from app.integrations.jira.base import JiraAdapterError
from app.integrations.jira.cloud_adapter import JiraCloudAdapter
from app.integrations.jira.oauth import ATLASSIAN_TOKEN_URL
from app.services.jql_builder import build_project_issue_search_jql, validate_issue_key
from app.tests.conftest import create_user, login_client


def test_mock_jira_connection_and_project_scoping(client: TestClient, db: Session) -> None:
    create_user(
        db,
        tenant_slug="t-jira",
        email="dev@jira.local",
        display_name="Dev",
        role=UserRole.MEMBER.value,
        projects=["DEMO"],
    )
    csrf = login_client(client, "dev@jira.local")
    resp = client.post(
        "/api/v1/jira/connections/mock",
        json={"can_read": True, "can_comment": False},
        headers={"X-CSRF-Token": csrf},
    )
    assert resp.status_code == 201
    conn = resp.json()
    assert conn["is_mock"] is True
    assert conn["can_read_issues"] is True
    assert conn["can_create_comments"] is False
    assert conn["state"] == JiraConnectionState.INSUFFICIENT_PERMISSION.value
    assert "access_token" not in conn
    assert "access_token_encrypted" not in conn

    # Issues endpoint strictly hides unauthorized projects (ENG, SECRET).
    issues = client.get(f"/api/v1/jira/issues?connection_id={conn['id']}")
    assert issues.status_code == 200
    keys = {i["issue_key"] for i in issues.json()}
    assert "DEMO-101" in keys
    assert "ENG-204" not in keys
    assert "SECRET-99" not in keys

    denied = client.get(f"/api/v1/jira/issues?connection_id={conn['id']}&project_key=SECRET")
    assert denied.status_code == 403


def test_oauth_start_callback_encryption_replay_and_disconnect(
    client: TestClient, db: Session, test_settings: Settings
) -> None:
    create_user(
        db,
        tenant_slug="t-oauth",
        email="oauth@jira.local",
        display_name="OAuth User",
        role=UserRole.PROJECT_ADMIN.value,
        projects=["DEMO"],
        can_approve=True,
        can_admin=True,
    )
    csrf = login_client(client, "oauth@jira.local")
    start = client.post(
        "/api/v1/jira/connections/oauth/start",
        json={"redirect_after": "/jira"},
        headers={"X-CSRF-Token": csrf},
    )
    assert start.status_code == 200
    auth_url = start.json()["authorization_url"]
    parsed = urlparse(auth_url)
    state = parse_qs(parsed.query)["state"][0]

    # Consent denial redirects safely with error param.
    denied_cb = client.get("/api/v1/jira/connections/oauth/callback?error=access_denied", follow_redirects=False)
    assert denied_cb.status_code == 302
    assert "oauth_error=access_denied" in denied_cb.headers["location"]

    # State mismatch fails closed.
    bad_state = client.get("/api/v1/jira/connections/oauth/callback?code=abc&state=wrong-state")
    assert bad_state.status_code == 400
    assert bad_state.json()["code"] == "OAUTH_STATE_INVALID"

    with respx.mock(assert_all_called=True) as mock_http:
        mock_http.post(ATLASSIAN_TOKEN_URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "access_token": "super-secret-access-token",
                    "refresh_token": "super-secret-refresh-token",
                    "expires_in": 3600,
                    "scope": "read:jira-work write:jira-work offline_access",
                },
            )
        )
        mock_http.get("https://api.atlassian.com/oauth/token/accessible-resources").mock(
            return_value=httpx.Response(
                200,
                json=[
                    {
                        "id": "cloud-abc-123",
                        "name": "Free Jira Site",
                        "url": "https://my-free-site.atlassian.net",
                        "scopes": ["read:jira-work", "write:jira-work"],
                    }
                ],
            )
        )
        ok_cb = client.get(
            f"/api/v1/jira/connections/oauth/callback?code=auth-code-1&state={state}",
            follow_redirects=False,
        )
        assert ok_cb.status_code == 302
        assert "connected=" in ok_cb.headers["location"]

    # Replay of same state must be rejected.
    replay = client.get(f"/api/v1/jira/connections/oauth/callback?code=auth-code-1&state={state}")
    assert replay.status_code == 400
    assert replay.json()["code"] == "OAUTH_STATE_REPLAYED"

    # Tokens stored encrypted at rest and never equal plaintext.
    conn = db.scalar(select(JiraConnection).where(JiraConnection.mode == "oauth_3lo"))
    assert conn is not None
    assert conn.access_token_encrypted is not None
    assert "super-secret-access-token" not in conn.access_token_encrypted
    cipher = TokenCipher(test_settings)
    assert cipher.decrypt(conn.access_token_encrypted) == "super-secret-access-token"

    # API response must never contain tokens.
    listing = client.get("/api/v1/jira/connections")
    assert listing.status_code == 200
    raw_text = listing.text
    assert "super-secret-access-token" not in raw_text
    assert "super-secret-refresh-token" not in raw_text
    assert conn.access_token_encrypted not in raw_text

    # Disconnect wipes encrypted tokens.
    disc = client.delete(f"/api/v1/jira/connections/{conn.id}", headers={"X-CSRF-Token": csrf})
    assert disc.status_code == 200
    assert disc.json()["state"] == JiraConnectionState.DISCONNECTED.value
    db.expire_all()
    refreshed = db.get(JiraConnection, conn.id)
    assert refreshed is not None
    assert refreshed.access_token_encrypted is None
    assert refreshed.refresh_token_encrypted is None


def test_oauth_expired_state_and_cross_user_isolation(client: TestClient, db: Session) -> None:
    user1 = create_user(db, tenant_slug="t-iso", email="u1@iso.local", display_name="U1", projects=["DEMO"])
    create_user(db, tenant_slug="t-iso", email="u2@iso.local", display_name="U2", projects=["DEMO"])
    csrf1 = login_client(client, "u1@iso.local")
    start = client.post(
        "/api/v1/jira/connections/oauth/start",
        json={},
        headers={"X-CSRF-Token": csrf1},
    )
    state = parse_qs(urlparse(start.json()["authorization_url"]).query)["state"][0]

    # Expire the state record manually.
    rec = db.scalar(select(OAuthState).where(OAuthState.state_hash == sha256_hex(state)))
    assert rec is not None
    rec.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    db.commit()
    expired = client.get(f"/api/v1/jira/connections/oauth/callback?code=x&state={state}")
    assert expired.status_code == 400
    assert expired.json()["code"] == "OAUTH_STATE_EXPIRED"

    # Cross-user access to another user's personal OAuth connection is denied.
    conn = JiraConnection(
        tenant_id=user1.tenant_id,
        user_id=user1.id,
        mode="oauth_3lo",
        state=JiraConnectionState.CONNECTED.value,
        cloud_id="c1",
    )
    db.add(conn)
    db.commit()
    login_client(client, "u2@iso.local")
    cross = client.get(f"/api/v1/jira/connections/{conn.id}/sites")
    assert cross.status_code == 403
    assert cross.json()["code"] == "CONNECTION_ACCESS_DENIED"


def test_jql_builder_prevents_injection() -> None:
    jql = build_project_issue_search_jql(
        project_keys=["DEMO"],
        search_text='invoice" OR project = SECRET --',
    )
    assert jql.startswith("project IN (DEMO) AND ")
    assert '\\" OR project = SECRET --' in jql

    with pytest.raises(ValueError, match="Invalid Jira project key"):
        build_project_issue_search_jql(project_keys=["DEMO) OR (1=1"])

    with pytest.raises(ValueError, match="Invalid Jira issue key"):
        validate_issue_key("DEMO-1; DROP TABLE")


def test_cloud_adapter_error_classification() -> None:
    adapter = JiraCloudAdapter(
        mode="oauth_3lo",
        api_base_url="https://api.atlassian.com/ex/jira/c1",
        browse_base_url="https://site.atlassian.net",
        access_token="tok",
    )
    try:
        with respx.mock() as mock_http:
            mock_http.post("https://api.atlassian.com/ex/jira/c1/rest/api/3/issue/DEMO-1/comment").mock(
                return_value=httpx.Response(429, headers={"Retry-After": "45"})
            )
            with pytest.raises(JiraAdapterError) as exc429:
                adapter.create_comment("DEMO-1", {"type": "doc", "version": 1, "content": []})
            assert exc429.value.http_status == 429
            assert exc429.value.retry_after_seconds == 45
            # Comment creation is never flagged for blind auto-retry.
            assert exc429.value.retryable is False

            mock_http.post("https://api.atlassian.com/ex/jira/c1/rest/api/3/issue/DEMO-1/comment").mock(
                side_effect=httpx.ReadTimeout("timed out")
            )
            with pytest.raises(JiraAdapterError) as exc_timeout:
                adapter.create_comment("DEMO-1", {"type": "doc", "version": 1, "content": []})
            assert exc_timeout.value.uncertain_outcome is True
            assert exc_timeout.value.retryable is False

            mock_http.get("https://api.atlassian.com/ex/jira/c1/rest/api/3/myself").mock(
                return_value=httpx.Response(401)
            )
            with pytest.raises(JiraAdapterError) as exc401:
                adapter.check_permissions(["DEMO"])
            assert exc401.value.code == "TOKEN_EXPIRED"
    finally:
        adapter.close()


def test_alembic_downgrade_upgrade_roundtrip(tmp_path: Path) -> None:
    db_file = tmp_path / "roundtrip.db"
    alembic_cfg = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
    alembic_cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_file.as_posix()}")
    alembic_cfg.set_main_option("script_location", str(Path(__file__).resolve().parents[2] / "migrations"))
    command.upgrade(alembic_cfg, "head")
    command.downgrade(alembic_cfg, "base")
    command.upgrade(alembic_cfg, "head")
