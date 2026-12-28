"""Tests for Phase 1 enterprise features: multi-project, multi-site, workspace scope, webhooks, presence & usage."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import (
    Draft,
    DraftState,
    JiraConnection,
    JiraConnectionState,
    JiraIssueSnapshot,
    JiraSite,
    Meeting,
    UserRole,
)
from app.services.event_bus import LiveEventBus
from app.services.rate_limiter import get_active_backoff_seconds, record_provider_usage
from app.tests.conftest import create_user, login_client


def test_multi_project_enable_and_site_switch(client: TestClient, db: Session) -> None:
    admin = create_user(
        db,
        tenant_slug="t-mp",
        email="admin@mp.local",
        display_name="MP Admin",
        role=UserRole.PROJECT_ADMIN.value,
        projects=["DEMO"],
        can_approve=True,
        can_admin=True,
    )
    create_user(
        db,
        tenant_slug="t-mp",
        email="member@mp.local",
        display_name="MP Member",
        role=UserRole.MEMBER.value,
        projects=["DEMO"],
    )

    csrf_admin = login_client(client, "admin@mp.local")
    conn = client.post("/api/v1/jira/connections/mock", json={}, headers={"X-CSRF-Token": csrf_admin}).json()
    cid = conn["id"]

    # Add a second Jira site directly to test multi-site switcher.
    db.add(
        JiraSite(
            connection_id=cid,
            tenant_id=admin.tenant_id,
            cloud_id="mock-cloud-002",
            name="Second Jira Site",
            url="https://second-mock.atlassian.net",
            scopes=["read:jira-work"],
            is_selected=False,
        )
    )
    db.commit()

    # Discover lists ENG even before it is authorized for admin.
    discovered = client.post(
        f"/api/v1/jira/connections/{cid}/projects/discover",
        headers={"X-CSRF-Token": csrf_admin},
    )
    assert discovered.status_code == 200
    eng_entry = next(p for p in discovered.json() if p["key"] == "ENG")
    assert eng_entry["authorized_in_app"] is False

    # Admin enables DEMO + ENG in one click without editing .env.
    updated = client.put(
        f"/api/v1/jira/connections/{cid}/projects",
        json={"project_keys": ["DEMO", "ENG"], "grant_admin_access": True},
        headers={"X-CSRF-Token": csrf_admin},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["selected_project_keys"] == ["DEMO", "ENG"]
    me_projects = client.get("/api/v1/auth/me").json()["user"]["authorized_project_keys"]
    assert "ENG" in me_projects

    # Switch active Jira Cloud site.
    switched = client.put(
        f"/api/v1/jira/connections/{cid}/site",
        json={"cloud_id": "mock-cloud-002"},
        headers={"X-CSRF-Token": csrf_admin},
    )
    assert switched.status_code == 200
    assert switched.json()["cloud_id"] == "mock-cloud-002"
    assert switched.json()["site_name"] == "Second Jira Site"

    bad_site = client.put(
        f"/api/v1/jira/connections/{cid}/site",
        json={"cloud_id": "nonexistent"},
        headers={"X-CSRF-Token": csrf_admin},
    )
    assert bad_site.status_code == 404

    # Regular member cannot self-grant project access.
    csrf_member = login_client(client, "member@mp.local")
    denied = client.put(
        f"/api/v1/jira/connections/{cid}/projects",
        json={"project_keys": ["DEMO", "ENG"], "grant_admin_access": True},
        headers={"X-CSRF-Token": csrf_member},
    )
    assert denied.status_code == 403


def test_workspace_connection_scope_sharing_vs_personal_isolation(client: TestClient, db: Session) -> None:
    admin = create_user(
        db,
        tenant_slug="t-scope",
        email="admin@scope.local",
        display_name="Scope Admin",
        role=UserRole.PROJECT_ADMIN.value,
        projects=["TTT"],
        can_approve=True,
        can_admin=True,
    )
    create_user(
        db,
        tenant_slug="t-scope",
        email="peer@scope.local",
        display_name="Peer Member",
        role=UserRole.MEMBER.value,
        projects=["TTT"],
    )
    conn = JiraConnection(
        tenant_id=admin.tenant_id,
        user_id=admin.id,
        mode="oauth_3lo",
        scope="personal",
        state=JiraConnectionState.CONNECTED.value,
        site_name="acme.atlassian.net",
        selected_project_keys=["TTT"],
        can_read_issues=True,
        can_create_comments=True,
    )
    db.add(conn)
    db.commit()

    # While personal, peer cannot see admin's OAuth connection.
    csrf_peer = login_client(client, "peer@scope.local")
    assert client.get("/api/v1/jira/connections").json() == []

    # Admin shares connection with workspace.
    csrf_admin = login_client(client, "admin@scope.local")
    shared = client.put(
        f"/api/v1/jira/connections/{conn.id}/scope",
        json={"scope": "workspace"},
        headers={"X-CSRF-Token": csrf_admin},
    )
    assert shared.status_code == 200
    assert shared.json()["scope"] == "workspace"

    # Now peer sees the shared connection (still zero tokens exposed).
    _ = csrf_peer
    login_client(client, "peer@scope.local")
    peer_conns = client.get("/api/v1/jira/connections").json()
    assert len(peer_conns) == 1
    assert peer_conns[0]["scope"] == "workspace"
    assert "access_token" not in json.dumps(peer_conns[0])


def test_signed_jira_webhook_updates_snapshot_and_flags_deleted_draft(client: TestClient, db: Session) -> None:
    admin = create_user(
        db,
        tenant_slug="t-wh",
        email="admin@wh.local",
        display_name="WH Admin",
        role=UserRole.PROJECT_ADMIN.value,
        projects=["DEMO"],
        can_approve=True,
        can_admin=True,
    )
    meeting = Meeting(tenant_id=admin.tenant_id, project_key="DEMO", created_by_user_id=admin.id, title="WH Meeting")
    db.add(meeting)
    db.flush()
    draft = Draft(
        tenant_id=admin.tenant_id,
        meeting_id=meeting.id,
        project_key="DEMO",
        jira_issue_key="DEMO-101",
        status=DraftState.PENDING_REVIEW.value,
    )
    db.add(draft)
    db.commit()

    csrf_admin = login_client(client, "admin@wh.local")
    cid = client.post("/api/v1/jira/connections/mock", json={}, headers={"X-CSRF-Token": csrf_admin}).json()["id"]

    # Rotate secret -> returned ONCE.
    secret_resp = client.post(
        f"/api/v1/jira/connections/{cid}/webhook-secret",
        headers={"X-CSRF-Token": csrf_admin},
    )
    assert secret_resp.status_code == 200
    raw_secret = secret_resp.json()["secret_once"]

    payload_bytes = json.dumps(
        {
            "webhookEvent": "jira:issue_updated",
            "timestamp": 1797875000000,
            "issue": {
                "key": "DEMO-101",
                "fields": {
                    "summary": "Updated remotely in Jira",
                    "updated": "2026-12-31T10:00:00.000+0000",
                    "project": {"key": "DEMO"},
                    "status": {"name": "In Review"},
                    "assignee": {"accountId": "acct-1", "displayName": "Priya Nair"},
                },
            },
        }
    ).encode("utf-8")

    # Bad signature rejected.
    bad = client.post(
        f"/api/v1/webhooks/jira/{cid}",
        content=payload_bytes,
        headers={"Content-Type": "application/json", "X-Hub-Signature": "sha256=bad"},
    )
    assert bad.status_code == 401

    # Valid HMAC accepted & updates snapshot + surfaces remote_updated_after_draft.
    sig = hmac.new(raw_secret.encode("utf-8"), payload_bytes, hashlib.sha256).hexdigest()
    ok = client.post(
        f"/api/v1/webhooks/jira/{cid}",
        content=payload_bytes,
        headers={
            "Content-Type": "application/json",
            "X-Hub-Signature": f"sha256={sig}",
            "X-Atlassian-Webhook-Identifier": "wh-evt-1",
        },
    )
    assert ok.status_code == 200
    assert ok.json()["duplicate"] is False

    # Replay deduplicated.
    replay = client.post(
        f"/api/v1/webhooks/jira/{cid}",
        content=payload_bytes,
        headers={
            "Content-Type": "application/json",
            "X-Hub-Signature": f"sha256={sig}",
            "X-Atlassian-Webhook-Identifier": "wh-evt-1",
        },
    )
    assert replay.status_code == 200
    assert replay.json()["duplicate"] is True

    snap = db.scalar(
        select(JiraIssueSnapshot).where(
            JiraIssueSnapshot.tenant_id == admin.tenant_id,
            JiraIssueSnapshot.issue_key == "DEMO-101",
        )
    )
    assert snap is not None and snap.status_name == "In Review"

    draft_data = client.get(f"/api/v1/drafts/{draft.id}").json()
    assert draft_data["remote_updated_after_draft"] is True
    assert draft_data["remote_issue_status"] == "In Review"
    assert draft_data["remote_issue_assignee"] == "Priya Nair"
    assert draft_data["remote_issue_deleted"] is False

    # Delete webhook flags remote_issue_deleted=True.
    del_bytes = json.dumps(
        {
            "webhookEvent": "jira:issue_deleted",
            "issue": {"key": "DEMO-101", "fields": {"project": {"key": "DEMO"}}},
        }
    ).encode("utf-8")
    del_sig = hmac.new(raw_secret.encode("utf-8"), del_bytes, hashlib.sha256).hexdigest()
    del_ok = client.post(
        f"/api/v1/webhooks/jira/{cid}",
        content=del_bytes,
        headers={
            "Content-Type": "application/json",
            "X-Hub-Signature": f"sha256={del_sig}",
            "X-Atlassian-Webhook-Identifier": "wh-evt-del-1",
        },
    )
    assert del_ok.status_code == 200
    draft_after_del = client.get(f"/api/v1/drafts/{draft.id}").json()
    assert draft_after_del["remote_issue_deleted"] is True


def test_presence_event_bus_and_usage_counters(client: TestClient, db: Session) -> None:
    admin = create_user(
        db,
        tenant_slug="t-live",
        email="admin@live.local",
        display_name="Live Admin",
        role=UserRole.PROJECT_ADMIN.value,
        projects=["DEMO"],
        can_approve=True,
        can_admin=True,
    )
    meeting = Meeting(tenant_id=admin.tenant_id, project_key="DEMO", created_by_user_id=admin.id, title="Live")
    db.add(meeting)
    db.flush()
    draft = Draft(
        tenant_id=admin.tenant_id,
        meeting_id=meeting.id,
        project_key="DEMO",
        jira_issue_key="DEMO-101",
        status=DraftState.PENDING_REVIEW.value,
    )
    db.add(draft)
    db.commit()

    csrf = login_client(client, "admin@live.local")
    hb = client.post(f"/api/v1/drafts/{draft.id}/presence", headers={"X-CSRF-Token": csrf})
    assert hb.status_code == 200
    assert hb.json()["viewers"][0]["display_name"] == "Live Admin"

    # Event bus enforces tenant + project isolation.
    async def _check_bus() -> None:
        bus = LiveEventBus()
        loop = asyncio.get_running_loop()
        q_ok = bus.subscribe(tenant_id="t1", project_keys=frozenset({"DEMO"}), loop=loop)
        q_other_proj = bus.subscribe(tenant_id="t1", project_keys=frozenset({"ENG"}), loop=loop)
        q_other_tenant = bus.subscribe(tenant_id="t2", project_keys=frozenset({"DEMO"}), loop=loop)
        bus.publish(tenant_id="t1", event_type="draft.updated", entity_id="d1", project_key="DEMO")
        await asyncio.sleep(0.05)
        assert not q_ok.empty()
        assert q_other_proj.empty()
        assert q_other_tenant.empty()
        bus.unsubscribe(q_ok)
        bus.unsubscribe(q_other_proj)
        bus.unsubscribe(q_other_tenant)

    asyncio.run(_check_bus())

    # Shared DB-backed usage counters + 429 backoff.
    record_provider_usage(db, tenant_id=admin.tenant_id, provider="jira", rate_limited=True, retry_after_seconds=30)
    db.commit()
    assert get_active_backoff_seconds(db, tenant_id=admin.tenant_id, provider="jira") > 0

    usage = client.get("/api/v1/usage/summary")
    assert usage.status_code == 200
    items = usage.json()["items"]
    assert len(items) == 1
    assert items[0]["provider"] == "jira"
    assert items[0]["rate_limited_count"] == 1
