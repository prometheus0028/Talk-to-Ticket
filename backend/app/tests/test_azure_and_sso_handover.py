"""Tests for Azure handover readiness: Azure Blob Storage, Azure AI Speech TTS & SSO auto-provisioning."""

from __future__ import annotations

from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import JiraConnection, JiraSite, Tenant, User, UserRole
from app.integrations.jira.base import JiraProjectDTO, JiraSiteDTO
from app.services.storage import AzureBlobStorage, StorageSecurityError
from app.services.tts_adapter import build_ssml, synthesize_azure_tts_mp3
from app.tests.conftest import create_user, login_client


class _FakeBlobClient:
    def __init__(self, store: dict[str, bytes], name: str) -> None:
        self._store = store
        self._name = name

    def upload_blob(self, data: bytes, *, overwrite: bool = True) -> None:
        _ = overwrite
        self._store[self._name] = data

    def download_blob(self) -> _FakeBlobDownloader:
        return _FakeBlobDownloader(self._store[self._name])

    def delete_blob(self) -> None:
        self._store.pop(self._name, None)


class _FakeBlobDownloader:
    def __init__(self, data: bytes) -> None:
        self._data = data

    def readall(self) -> bytes:
        return self._data


class _FakeContainerClient:
    def __init__(self) -> None:
        self.blobs: dict[str, bytes] = {}

    def get_blob_client(self, blob_name: str) -> _FakeBlobClient:
        return _FakeBlobClient(self.blobs, blob_name)


def test_azure_blob_storage_roundtrip_and_validation() -> None:
    cfg = Settings(
        _env_file=None,
        app_env="test",
        storage_backend="azure_blob",
        azure_storage_container="talk-to-ticket",
        azure_storage_account_url="https://demo.blob.core.windows.net",
        azure_storage_prefix="uploads",
    )
    fake_container = _FakeContainerClient()
    storage = AzureBlobStorage(cfg, container_client=fake_container)
    key = storage.save_bytes(category="mom", extension=".docx", data=b"docx-bytes")
    assert key.startswith("docs/") and key.endswith(".docx")
    assert storage.read_bytes(key) == b"docx-bytes"
    assert storage.delete(key) is True

    with pytest.raises(StorageSecurityError):
        storage.read_bytes("../../etc/passwd")

    with pytest.raises(ValueError, match="AZURE_STORAGE_CONNECTION_STRING or AZURE_STORAGE_ACCOUNT_URL"):
        Settings(
            _env_file=None,
            app_env="test",
            storage_backend="azure_blob",
            azure_storage_container="talk-to-ticket",
        ).validate_runtime_safety()


def test_azure_tts_ssml_escaping_and_synthesis(client: TestClient, db: Session) -> None:
    ssml = build_ssml("A < B & <voice name='evil'>hack</voice>", voice="en-US-JennyNeural")
    assert "&lt;voice" in ssml
    assert "&amp;" in ssml
    assert "hack" in ssml

    # When Azure Speech isn't configured, /speech/tts returns 503 cleanly.
    create_user(db, tenant_slug="t-tts", email="u@tts.local", display_name="TTS User", projects=["DEMO"])
    csrf = login_client(client, "u@tts.local")
    unconf = client.post("/api/v1/speech/tts", json={"text": "Hello"}, headers={"X-CSRF-Token": csrf})
    assert unconf.status_code == 503
    assert unconf.json()["code"] == "TTS_NOT_CONFIGURED"

    # Mocked Azure Speech REST call returns MP3 bytes.
    def _handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Ocp-Apim-Subscription-Key"] == "fake-azure-key"
        assert request.headers["Content-Type"] == "application/ssml+xml"
        assert "eastus.tts.speech.microsoft.com" in str(request.url)
        return httpx.Response(200, content=b"ID3-fake-mp3", headers={"Content-Type": "audio/mpeg"})

    cfg = Settings(
        _env_file=None,
        app_env="test",
        tts_provider="azure_speech",
        azure_speech_key="fake-azure-key",
        azure_speech_region="eastus",
        azure_speech_voice="en-US-JennyNeural",
    )
    cfg.validate_runtime_safety()
    with httpx.Client(transport=httpx.MockTransport(_handler)) as http:
        mp3 = synthesize_azure_tts_mp3(settings=cfg, text="Hello team", client=http)
    assert mp3 == b"ID3-fake-mp3"


def test_atlassian_sso_mirrors_real_jira_hierarchy(
    client: TestClient,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.api import auth as auth_api
    from app.db.models import ProjectAccess

    sites = [
        JiraSiteDTO(cloud_id="cloud-acme-1", name="Acme Corp", url="https://acme.atlassian.net"),
        JiraSiteDTO(cloud_id="cloud-acme-2", name="Acme Ops", url="https://acme-ops.atlassian.net"),
    ]
    projects = [
        JiraProjectDTO(key="ENG", name="Engineering"),
        JiraProjectDTO(key="PROD", name="Product"),
        JiraProjectDTO(key="OPS", name="Operations"),
    ]

    # 1. FIRST user signing in is a regular MEMBER in Jira -> MUST remain MEMBER (NOT blindly PROJECT_ADMIN!).
    start1 = client.post("/api/v1/auth/atlassian/start")
    assert start1.status_code == 200
    state1 = parse_qs(urlparse(start1.json()["authorization_url"]).query)["state"][0]
    monkeypatch.setattr(
        auth_api,
        "_exchange_sso_code_and_fetch_context",
        lambda _s, _c, *_a: {
            "profile": {"account_id": "acct-dev", "name": "Priya Dev", "email": "priya@acme.com"},
            "access_token": "tok-dev",
            "refresh_token": "ref-dev",
            "expires_in": 3600,
            "scope": "read:me read:jira-user read:jira-work write:jira-work",
            "sites": sites,
            "projects": projects,
            "hierarchy": {
                "__global__": {"is_global_admin": False},
                "ENG": {"can_read": True, "can_comment": True, "can_approve": False, "can_admin": False},
                "PROD": {"can_read": True, "can_comment": True, "can_approve": False, "can_admin": False},
                "OPS": {"can_read": False, "can_comment": False, "can_approve": False, "can_admin": False},
            },
        },
    )
    cb1 = client.get(f"/api/v1/auth/atlassian/callback?code=c1&state={state1}", follow_redirects=False)
    assert cb1.status_code == 302
    me1 = client.get("/api/v1/auth/me").json()["user"]
    assert me1["role"] == UserRole.MEMBER.value
    assert set(me1["authorized_project_keys"]) == {"ENG", "PROD"}  # OPS denied!

    # Verify both Jira Cloud sites and shared workspace connection were saved.
    conn = db.scalar(select(JiraConnection).where(JiraConnection.tenant_id == me1["tenant_id"]))
    assert conn is not None and conn.scope == "workspace"
    saved_sites = db.scalars(select(JiraSite).where(JiraSite.connection_id == conn.id)).all()
    assert len(saved_sites) == 2

    # 2. SECOND user is Project Admin on ENG & Member on OPS in Jira -> exact per-project hierarchy preserved!
    start2 = client.post("/api/v1/auth/atlassian/start")
    state2 = parse_qs(urlparse(start2.json()["authorization_url"]).query)["state"][0]
    monkeypatch.setattr(
        auth_api,
        "_exchange_sso_code_and_fetch_context",
        lambda _s, _c, *_a: {
            "profile": {"account_id": "acct-admin", "name": "Alex Lead", "email": "alex@acme.com"},
            "access_token": "tok-admin",
            "refresh_token": "ref-admin",
            "expires_in": 3600,
            "scope": "read:me read:jira-user read:jira-work write:jira-work",
            "sites": sites[:1],
            "projects": projects,
            "hierarchy": {
                "__global__": {"is_global_admin": False},
                "ENG": {"can_read": True, "can_comment": True, "can_approve": True, "can_admin": True},
                "PROD": {"can_read": True, "can_comment": True, "can_approve": True, "can_admin": False},
                "OPS": {"can_read": True, "can_comment": True, "can_approve": False, "can_admin": False},
            },
        },
    )
    cb2 = client.get(f"/api/v1/auth/atlassian/callback?code=c2&state={state2}", follow_redirects=False)
    assert cb2.status_code == 302
    me2 = client.get("/api/v1/auth/me").json()["user"]
    assert me2["tenant_id"] == me1["tenant_id"]
    assert me2["role"] == UserRole.PROJECT_ADMIN.value
    assert set(me2["authorized_project_keys"]) == {"ENG", "OPS", "PROD"}
    alex_access = {
        a.project_key: a
        for a in db.scalars(select(ProjectAccess).where(ProjectAccess.user_id == me2["id"])).all()
    }
    assert alex_access["ENG"].can_admin is True and alex_access["ENG"].can_approve is True
    assert alex_access["PROD"].can_admin is False and alex_access["PROD"].can_approve is True
    assert alex_access["OPS"].can_admin is False and alex_access["OPS"].can_approve is False
    assert len(db.scalars(select(Tenant)).all()) == 1
    assert len(db.scalars(select(User)).all()) == 2

    # 3. Priya gets promoted to Team Lead (can_approve) in Jira -> re-login updates her role automatically!
    start3 = client.post("/api/v1/auth/atlassian/start")
    state3 = parse_qs(urlparse(start3.json()["authorization_url"]).query)["state"][0]
    monkeypatch.setattr(
        auth_api,
        "_exchange_sso_code_and_fetch_context",
        lambda _s, _c, *_a: {
            "profile": {"account_id": "acct-dev", "name": "Priya Dev", "email": "priya@acme.com"},
            "access_token": "tok-dev2",
            "refresh_token": "ref-dev2",
            "expires_in": 3600,
            "scope": "read:me read:jira-user read:jira-work write:jira-work",
            "sites": sites[:1],
            "projects": projects,
            "hierarchy": {
                "__global__": {"is_global_admin": False},
                "ENG": {"can_read": True, "can_comment": True, "can_approve": True, "can_admin": False},
                "PROD": {"can_read": True, "can_comment": True, "can_approve": False, "can_admin": False},
            },
        },
    )
    cb3 = client.get(f"/api/v1/auth/atlassian/callback?code=c3&state={state3}", follow_redirects=False)
    assert cb3.status_code == 302
    me3 = client.get("/api/v1/auth/me").json()["user"]
    assert me3["role"] == UserRole.TEAM_LEAD.value
