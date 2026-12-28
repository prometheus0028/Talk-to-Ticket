"""Tests for Atlassian Personal Data Reporting API (POST /app/report-accounts/)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.crypto import TokenCipher
from app.db.models import (
    AuditEvent,
    JiraConnection,
    JiraConnectionState,
    JiraIssueSnapshot,
    Meeting,
    MeetingSpeakerMap,
    SpeakerAlias,
    User,
    UserRole,
)
from app.services.personal_data_reporting import (
    ATLASSIAN_REPORT_ACCOUNTS_URL,
    report_and_reconcile_personal_data,
)
from app.tests.conftest import create_user, login_client


def _create_oauth_conn(db: Session, settings: Settings, user: User, *, scope: str = "workspace") -> JiraConnection:
    cipher = TokenCipher(settings)
    conn = JiraConnection(
        tenant_id=user.tenant_id,
        user_id=user.id,
        mode="oauth_3lo",
        scope=scope,
        state=JiraConnectionState.CONNECTED.value,
        cloud_id="cloud-pdr-1",
        access_token_encrypted=cipher.encrypt("valid-access-token"),
        refresh_token_encrypted=cipher.encrypt("valid-refresh-token"),
        token_expires_at=datetime.now(UTC) + timedelta(hours=1),
    )
    db.add(conn)
    db.commit()
    db.refresh(conn)
    return conn


def test_personal_data_reporting_batches_of_90_and_handles_204(db: Session, test_settings: Settings) -> None:
    admin = create_user(
        db,
        tenant_slug="t-pdr-batch",
        email="admin@pdr.local",
        display_name="Admin",
        role=UserRole.PROJECT_ADMIN.value,
    )
    for i in range(95):
        u = User(
            tenant_id=admin.tenant_id,
            email=f"u{i}@pdr.local",
            display_name=f"User {i}",
            password_hash="not-used",
            role=UserRole.MEMBER.value,
            jira_account_id=f"acct-{i:03d}",
            is_active=True,
        )
        db.add(u)
    db.commit()
    conn = _create_oauth_conn(db, test_settings, admin)

    batch_sizes: list[int] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == ATLASSIAN_REPORT_ACCOUNTS_URL
        assert request.headers["Authorization"] == "Bearer valid-access-token"
        body = json.loads(request.content.decode("utf-8"))
        batch_sizes.append(len(body["accounts"]))
        return httpx.Response(204, headers={"Cycle-Period": "604800"})

    with httpx.Client(transport=httpx.MockTransport(_handler)) as http:
        summary = report_and_reconcile_personal_data(
            db,
            settings=test_settings,
            tenant_id=admin.tenant_id,
            connection=conn,
            client=http,
        )
    assert batch_sizes == [90, 5]
    assert summary.status == "COMPLETED"
    assert summary.checked == 95
    assert summary.batches == 2
    assert summary.closed_erased == 0
    assert summary.cycle_period_seconds == 604800


def test_personal_data_reporting_erases_closed_and_refreshes_updated_accounts(
    db: Session, test_settings: Settings
) -> None:
    admin = create_user(
        db,
        tenant_slug="t-pdr-act",
        email="admin@act.local",
        display_name="Admin",
        role=UserRole.PROJECT_ADMIN.value,
    )
    closed_user = create_user(db, tenant_slug="t-pdr-act", email="bye@act.local", display_name="Bye User")
    closed_user.jira_account_id = "acct-closed"
    updated_user = create_user(db, tenant_slug="t-pdr-act", email="old@act.local", display_name="Old Name")
    updated_user.jira_account_id = "acct-updated"
    already_deleted = create_user(
        db,
        tenant_slug="t-pdr-act",
        email="deleted-prev@deleted.local",
        display_name="Former User",
    )
    already_deleted.jira_account_id = "acct-skip"

    # Attach alias, speaker map, personal OAuth token, and cached issue snapshot to closed_user.
    mtg = Meeting(tenant_id=admin.tenant_id, project_key="DEMO", created_by_user_id=admin.id, title="M")
    db.add(mtg)
    db.flush()
    db.add(
        SpeakerAlias(
            tenant_id=admin.tenant_id,
            user_id=closed_user.id,
            alias_text="Bye",
            alias_normalized="bye",
        )
    )
    db.add(
        MeetingSpeakerMap(
            tenant_id=admin.tenant_id,
            meeting_id=mtg.id,
            speaker_label="Bye",
            resolved_user_id=closed_user.id,
            confirmed=True,
        )
    )
    personal_conn = _create_oauth_conn(db, test_settings, closed_user, scope="personal")
    db.add(
        JiraIssueSnapshot(
            tenant_id=admin.tenant_id,
            project_key="DEMO",
            issue_key="DEMO-1",
            summary="Test",
            assignee_account_id="acct-closed",
            assignee_display_name="Bye User",
        )
    )
    db.commit()
    ws_conn = _create_oauth_conn(db, test_settings, admin, scope="workspace")

    sent_ids: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == ATLASSIAN_REPORT_ACCOUNTS_URL:
            body = json.loads(request.content.decode("utf-8"))
            sent_ids.extend(a["accountId"] for a in body["accounts"])
            return httpx.Response(
                200,
                json={
                    "accounts": [
                        {"accountId": "acct-closed", "status": "closed"},
                        {"accountId": "acct-updated", "status": "updated"},
                    ]
                },
            )
        if "/rest/api/3/user" in str(request.url):
            assert request.url.params["accountId"] == "acct-updated"
            return httpx.Response(
                200,
                json={"displayName": "New Name", "emailAddress": "new@act.local"},
            )
        raise AssertionError(f"Unexpected URL: {request.url}")

    with httpx.Client(transport=httpx.MockTransport(_handler)) as http:
        summary = report_and_reconcile_personal_data(
            db,
            settings=test_settings,
            tenant_id=admin.tenant_id,
            connection=ws_conn,
            actor_user_id=admin.id,
            client=http,
        )

    assert set(sent_ids) == {"acct-closed", "acct-updated"}
    assert "acct-skip" not in sent_ids
    assert summary.closed_erased == 1
    assert summary.updated_refreshed == 1
    assert summary.updated_pending == 0

    db.expire_all()
    refreshed_closed = db.get(User, closed_user.id)
    assert refreshed_closed is not None
    assert refreshed_closed.display_name == "Former User"
    assert refreshed_closed.email.endswith("@deleted.local")
    assert refreshed_closed.jira_account_id is None
    assert refreshed_closed.is_active is False

    assert db.scalar(select(SpeakerAlias).where(SpeakerAlias.user_id == closed_user.id)) is None
    smap = db.scalar(select(MeetingSpeakerMap).where(MeetingSpeakerMap.meeting_id == mtg.id))
    assert smap is not None and smap.resolved_user_id is None

    pconn = db.get(JiraConnection, personal_conn.id)
    assert pconn is not None
    assert pconn.access_token_encrypted is None
    assert pconn.refresh_token_encrypted is None
    assert pconn.state == JiraConnectionState.DISCONNECTED.value

    snap = db.scalar(select(JiraIssueSnapshot).where(JiraIssueSnapshot.issue_key == "DEMO-1"))
    assert snap is not None and snap.assignee_account_id is None and snap.assignee_display_name is None

    refreshed_updated = db.get(User, updated_user.id)
    assert refreshed_updated is not None
    assert refreshed_updated.display_name == "New Name"
    assert refreshed_updated.email == "new@act.local"

    actions = {
        a.action for a in db.scalars(select(AuditEvent).where(AuditEvent.tenant_id == admin.tenant_id)).all()
    }
    assert "PERSONAL_DATA_ACCOUNT_ERASED" in actions
    assert "PERSONAL_DATA_ACCOUNT_REFRESHED" in actions
    assert "PERSONAL_DATA_REPORT_RUN" in actions


def test_personal_data_reporting_endpoint_requires_admin_and_handles_429(
    client: TestClient, db: Session, test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin = create_user(
        db,
        tenant_slug="t-pdr-api",
        email="admin@api.local",
        display_name="Admin",
        role=UserRole.PROJECT_ADMIN.value,
        projects=["DEMO"],
        can_approve=True,
        can_admin=True,
    )
    member = create_user(
        db,
        tenant_slug="t-pdr-api",
        email="mem@api.local",
        display_name="Member",
        role=UserRole.MEMBER.value,
        projects=["DEMO"],
    )
    member.jira_account_id = "acct-mem"
    db.commit()
    _create_oauth_conn(db, test_settings, admin)

    csrf_mem = login_client(client, "mem@api.local")
    assert client.post("/api/v1/jira/personal-data/report", headers={"X-CSRF-Token": csrf_mem}).status_code == 403

    csrf_adm = login_client(client, "admin@api.local")

    class _Fake429Client:
        def __init__(self, **_kwargs: object) -> None:
            pass

        def __enter__(self) -> _Fake429Client:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def post(self, *_args: object, **_kwargs: object) -> httpx.Response:
            return httpx.Response(429, headers={"Retry-After": "120"})

        def close(self) -> None:
            return None

    monkeypatch.setattr(httpx, "Client", _Fake429Client)
    resp = client.post("/api/v1/jira/personal-data/report", headers={"X-CSRF-Token": csrf_adm})
    assert resp.status_code == 200
    assert resp.json()["status"] == "RATE_LIMITED"
    assert resp.json()["retry_after_seconds"] == 120
