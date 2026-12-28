"""Tests for Phase 2 & 3 repo readiness: S3 storage, Atlassian SSO login, and content-minimal notifications."""

from __future__ import annotations

import io
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import UserRole
from app.services.notifications import NotificationEvent, build_notification_payload, send_notification
from app.services.storage import S3CompatibleStorage, StorageSecurityError, get_storage_backend
from app.tests.conftest import create_user


class _FakeS3Client:
    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], bytes] = {}
        self.last_sse: str | None = None

    def put_object(self, *, Bucket: str, Key: str, Body: bytes, ServerSideEncryption: str = "") -> None:
        self.last_sse = ServerSideEncryption
        self.objects[(Bucket, Key)] = Body

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, io.BytesIO]:
        return {"Body": io.BytesIO(self.objects[(Bucket, Key)])}

    def delete_object(self, *, Bucket: str, Key: str) -> None:
        self.objects.pop((Bucket, Key), None)


def test_s3_compatible_storage_roundtrip_and_traversal_block() -> None:
    cfg = Settings(
        _env_file=None,
        app_env="test",
        storage_backend="s3",
        s3_bucket="private-ttt",
        s3_prefix="uploads",
    )
    fake = _FakeS3Client()
    storage = S3CompatibleStorage(cfg, client=fake)

    key = storage.save_bytes(category="mom", extension=".pdf", data=b"%PDF-demo")
    assert key.startswith("docs/") and key.endswith(".pdf")
    assert fake.last_sse == "AES256"
    assert storage.read_bytes(key) == b"%PDF-demo"
    assert storage.delete(key) is True

    with pytest.raises(StorageSecurityError):
        storage.read_bytes("../secret.txt")

    with pytest.raises(ValueError, match="S3_BUCKET must be set"):
        Settings(_env_file=None, app_env="test", storage_backend="s3", s3_bucket="").validate_runtime_safety()


def test_local_storage_factory_default(test_settings: Settings) -> None:
    backend = get_storage_backend(test_settings)
    key = backend.save_bytes(category="transcript", extension="txt", data=b"hello")
    assert backend.read_bytes(key) == b"hello"
    assert backend.delete(key) is True


def test_atlassian_sso_links_synced_user_and_blocks_state_mismatch(
    client: TestClient,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    synced_user = create_user(
        db,
        tenant_slug="t-sso",
        email="jira-acct-002@jira-synced.local",
        display_name="Alex",
        role=UserRole.MEMBER.value,
        projects=["TTT"],
    )
    synced_user.jira_account_id = "acct-002"
    db.commit()

    start = client.post("/api/v1/auth/atlassian/start")
    assert start.status_code == 200
    auth_url = start.json()["authorization_url"]
    state = parse_qs(urlparse(auth_url).query)["state"][0]

    # Mismatched state rejected.
    bad = client.get(f"/api/v1/auth/atlassian/callback?code=abc&state=wrong-{state}", follow_redirects=False)
    assert bad.status_code == 400
    assert bad.json()["code"] == "SSO_STATE_MISMATCH"

    from app.api import auth as auth_api

    monkeypatch.setattr(
        auth_api,
        "_exchange_sso_code_and_fetch_context",
        lambda _settings, _code, *_a: {
            "profile": {
                "account_id": "acct-002",
                "name": "Alex Rivera 2",
                "email": "alex.two@example.local",
            },
            "access_token": "",
            "refresh_token": "",
            "expires_in": 3600,
            "scope": "",
            "sites": [],
            "projects": [],
        },
    )

    ok = client.get(f"/api/v1/auth/atlassian/callback?code=valid&state={state}", follow_redirects=False)
    assert ok.status_code == 302
    assert "ttt_session" in ok.cookies

    db.refresh(synced_user)
    assert synced_user.email == "alex.two@example.local"
    assert synced_user.display_name == "Alex Rivera 2"
    me = client.get("/api/v1/auth/me")
    assert me.status_code == 200
    assert me.json()["user"]["id"] == synced_user.id


def test_content_minimal_notifications_dispatch_and_non_fatal_failure() -> None:
    evt = NotificationEvent(
        event_type="DRAFT_POSTED",
        project_key="TTT",
        issue_key="TTT-3",
        draft_id="draft-123",
        actor_name="Alex",
    )
    payload = build_notification_payload(evt, frontend_base_url="https://app.example.com")
    assert "TTT-3" in payload["text"]
    assert "https://app.example.com/drafts/draft-123" in payload["text"]
    assert set(payload.keys()) == {"text", "event_type", "project_key", "issue_key", "draft_id", "url"}

    seen: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if "fail" in str(request.url):
            return httpx.Response(500)
        return httpx.Response(200, json={"ok": True})

    cfg = Settings(
        _env_file=None,
        app_env="test",
        frontend_base_url="https://app.example.com",
        slack_webhook_url="https://hooks.slack.test/ok",
        teams_webhook_url="https://hooks.teams.test/fail",
    )
    with httpx.Client(transport=httpx.MockTransport(_handler)) as http:
        delivered = send_notification(cfg, evt, client=http)
    assert delivered == ["slack"]
    assert len(seen) == 2
