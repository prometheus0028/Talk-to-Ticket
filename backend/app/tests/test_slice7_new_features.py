"""Tests for new features: create Jira issue, field sync, team directory admin, queue worker, OCR & prod checks."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import (
    AuditEvent,
    Draft,
    DraftRevision,
    DraftState,
    ExtractedItem,
    Meeting,
    ProcessingJob,
    ProcessingRun,
    RunState,
    UserRole,
)
from app.integrations.jira.mock_adapter import get_shared_mock_adapter
from app.services.adf_builder import build_adf_comment, compute_revision_content_hash
from app.services.mom_parser import parse_document_bytes
from app.tests.conftest import create_user, login_client


def test_create_new_jira_issue_from_draft_and_sync_fields_on_post(client: TestClient, db: Session) -> None:
    lead = create_user(
        db,
        tenant_slug="t-create",
        email="lead@create.local",
        display_name="Ankit Verma",
        role=UserRole.TEAM_LEAD.value,
        projects=["DEMO"],
        can_approve=True,
    )
    meeting = Meeting(
        tenant_id=lead.tenant_id,
        project_key="DEMO",
        created_by_user_id=lead.id,
        title="Create Issue Sync",
    )
    db.add(meeting)
    db.flush()
    run = ProcessingRun(
        tenant_id=lead.tenant_id,
        meeting_id=meeting.id,
        run_fingerprint="fp-run-create-1",
        llm_provider="mock",
        state=RunState.COMPLETED.value,
        current_step="REVIEW",
    )
    db.add(run)
    db.flush()
    item = ExtractedItem(
        tenant_id=lead.tenant_id,
        meeting_id=meeting.id,
        run_id=run.id,
        kind="next_step",
        source_text="We need a new task to add SSO timeout telemetry.",
        speaker_label="Ankit Verma",
        commitment_type="self_commitment",
        evidence_valid=True,
        match_decision="none",
        uncertainty_flags=["issue_not_found", "deadline_ambiguous"],
    )
    db.add(item)
    db.flush()
    draft = Draft(
        tenant_id=lead.tenant_id,
        meeting_id=meeting.id,
        item_id=item.id,
        project_key="DEMO",
        jira_issue_key=None,
        status=DraftState.NEEDS_ISSUE.value,
        blocking_flags=["issue_not_found", "deadline_ambiguous"],
        statement_fingerprint="fp-create-sso-telemetry-1",
    )
    db.add(draft)
    db.flush()
    adf = build_adf_comment(
        kind="next_step",
        body_text="Ankit Verma will add SSO timeout telemetry.",
        draft_id=draft.id,
        revision_number=1,
    )
    chash = compute_revision_content_hash(
        jira_issue_key=None,
        body_text="Ankit Verma will add SSO timeout telemetry.",
        adf_json=adf,
    )
    rev = DraftRevision(
        tenant_id=lead.tenant_id,
        draft_id=draft.id,
        revision_number=1,
        jira_issue_key=None,
        body_text="Ankit Verma will add SSO timeout telemetry.",
        adf_json=adf,
        content_hash=chash,
    )
    db.add(rev)
    db.flush()
    draft.current_revision_id = rev.id
    db.commit()

    csrf = login_client(client, "lead@create.local")
    conn_id = client.post("/api/v1/jira/connections/mock", json={}, headers={"X-CSRF-Token": csrf}).json()["id"]

    # Unauthorized project blocked.
    bad_proj = client.post(
        f"/api/v1/drafts/{draft.id}/create-issue",
        json={"project_key": "SECRET", "summary": "Should fail"},
        headers={"X-CSRF-Token": csrf},
    )
    assert bad_proj.status_code == 403

    # Unknown assignee blocked.
    bad_assignee = client.post(
        f"/api/v1/drafts/{draft.id}/create-issue",
        json={
            "project_key": "DEMO",
            "summary": "Add SSO timeout telemetry",
            "assignee_display_name": "Ghost User",
        },
        headers={"X-CSRF-Token": csrf},
    )
    assert bad_assignee.status_code == 400
    assert bad_assignee.json()["code"] == "INVALID_JIRA_ASSIGNEE"

    # Valid human-approved creation links issue, clears flags, and creates revision 2.
    created = client.post(
        f"/api/v1/drafts/{draft.id}/create-issue",
        json={
            "project_key": "DEMO",
            "summary": "Add SSO timeout telemetry",
            "description": "Track timeout metrics on SSO callback.",
            "issue_type": "Task",
            "assignee_display_name": "Rahul Sharma",
            "due_date_iso": "2026-12-28",
            "connection_id": conn_id,
        },
        headers={"X-CSRF-Token": csrf},
    )
    assert created.status_code == 201, created.text
    body = created.json()
    new_key = body["issue_key"]
    assert new_key.startswith("DEMO-")
    assert body["draft"]["status"] == DraftState.PENDING_REVIEW.value
    assert body["draft"]["jira_issue_key"] == new_key
    assert body["draft"]["jira_assignee_display_name"] == "Rahul Sharma"
    assert body["draft"]["resolved_due_date"] == "2026-12-28"
    assert body["draft"]["blocking_flags"] == []

    # Approve and post with sync_issue_fields=True.
    rev2 = body["draft"]["current_revision"]
    assert rev2["revision_number"] == 2
    app_resp = client.post(
        f"/api/v1/drafts/{draft.id}/approve",
        json={"revision_id": rev2["id"], "content_hash": rev2["content_hash"]},
        headers={"X-CSRF-Token": csrf},
    )
    assert app_resp.status_code == 200

    post_resp = client.post(
        f"/api/v1/drafts/{draft.id}/post",
        json={"connection_id": conn_id, "sync_issue_fields": True},
        headers={"X-CSRF-Token": csrf},
    )
    assert post_resp.status_code == 200, post_resp.text
    post_data = post_resp.json()
    assert post_data["result_class"] == "POSTED"
    assert set(post_data["fields_synced"]) == {"assignee", "duedate"}
    assert post_data["field_sync_warning"] is None

    mock_issue = get_shared_mock_adapter().get_issue(new_key)
    assert mock_issue is not None
    assert mock_issue.assignee_display_name == "Rahul Sharma"

    actions = set(
        db.scalars(select(AuditEvent.action).where(AuditEvent.entity_id == draft.id)).all()
    )
    assert "ISSUE_CREATED" in actions
    assert "ISSUE_FIELDS_SYNCED" in actions


def test_sync_jira_members_to_directory_and_manual_add_removed(client: TestClient, db: Session) -> None:
    admin = create_user(
        db,
        tenant_slug="t-dir",
        email="admin@dir.local",
        display_name="Admin User",
        role=UserRole.PROJECT_ADMIN.value,
        projects=["DEMO"],
        can_approve=True,
        can_admin=True,
    )
    csrf_admin = login_client(client, "admin@dir.local")

    # Manual "Add Team Member" endpoint has been removed.
    removed = client.post(
        "/api/v1/users/directory",
        json={
            "display_name": "Manual User",
            "email": "manual@dir.local",
            "password": "StrongPassword123!",
            "role": "member",
        },
        headers={"X-CSRF-Token": csrf_admin},
    )
    assert removed.status_code == 405

    # Sync from Jira brings assignable Jira teammates into the workspace directory with least privilege.
    synced_1 = client.post("/api/v1/users/sync-jira", headers={"X-CSRF-Token": csrf_admin})
    assert synced_1.status_code == 200, synced_1.text
    s1 = synced_1.json()
    assert s1["source"] == "mock_jira"
    assert s1["added"] == 4
    member_names = {m["display_name"] for m in s1["members"]}
    assert {"Admin User", "Rahul Sharma", "Priya Nair", "Ankit Verma", "Maya Patel"}.issubset(member_names)
    rahul = next(m for m in s1["members"] if m["display_name"] == "Rahul Sharma")
    assert rahul["role"] == UserRole.MEMBER.value
    assert rahul["project_keys"] == ["DEMO"]

    # Second sync is idempotent (0 newly added, 4 already linked).
    synced_2 = client.post("/api/v1/users/sync-jira", headers={"X-CSRF-Token": csrf_admin})
    assert synced_2.status_code == 200
    assert synced_2.json()["added"] == 0
    assert synced_2.json()["existing"] == 4

    # Self-deactivation remains blocked.
    self_del = client.delete(f"/api/v1/users/directory/{admin.id}", headers={"X-CSRF-Token": csrf_admin})
    assert self_del.status_code == 400
    assert self_del.json()["code"] == "CANNOT_DEACTIVATE_SELF"

    # Deactivating synced user removes them from active directory.
    del_resp = client.delete(
        f"/api/v1/users/directory/{rahul['id']}",
        headers={"X-CSRF-Token": csrf_admin},
    )
    assert del_resp.status_code == 204
    directory_names = [u["display_name"] for u in client.get("/api/v1/users/directory").json()]
    assert "Rahul Sharma" not in directory_names


def test_sync_jira_members_never_collides_on_hidden_email_same_first_name(
    client: TestClient,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.db.models import JiraConnection, JiraConnectionState
    from app.schemas.jira import JiraAssigneeOptionResponse

    admin = create_user(
        db,
        tenant_slug="t-collide",
        email="alex.admin@example.local",
        display_name="Alex",
        role=UserRole.PROJECT_ADMIN.value,
        projects=["TTT"],
        can_approve=True,
        can_admin=True,
    )
    db.add(
        JiraConnection(
            tenant_id=admin.tenant_id,
            user_id=admin.id,
            mode="oauth_3lo",
            state=JiraConnectionState.CONNECTED.value,
            account_display_name="Alex Rivera",
            account_email="alex.admin@example.local",
            jira_account_id="acct-admin-001",
            cloud_id="cloud-ttt",
            site_name="acme-example",
            site_url="https://acme-example.atlassian.net",
            selected_project_keys=["TTT"],
            can_read_issues=True,
            can_create_comments=True,
        )
    )
    db.commit()

    from app.api import workflow as workflow_api

    monkeypatch.setattr(
        workflow_api,
        "resolve_assignable_users",
        lambda db, *, user, project_key, settings: [
            JiraAssigneeOptionResponse(
                account_id="acct-admin-001",
                display_name="Alex Rivera",
                email=None,
                source="jira",
            ),
            JiraAssigneeOptionResponse(
                account_id="acct-member-002",
                display_name="Alex",
                email=None,
                source="jira",
            ),
        ],
    )

    csrf = login_client(client, "alex.admin@example.local")
    r1 = client.post("/api/v1/users/sync-jira", headers={"X-CSRF-Token": csrf})
    assert r1.status_code == 200, r1.text
    d1 = r1.json()
    assert d1["added"] == 1
    assert d1["existing"] == 1
    by_name = {m["display_name"]: m for m in d1["members"]}
    assert "Alex Rivera" in by_name
    assert by_name["Alex Rivera"]["email"] == "alex.admin@example.local"
    assert by_name["Alex Rivera"]["role"] == UserRole.PROJECT_ADMIN.value
    assert "Alex" in by_name
    assert by_name["Alex"]["role"] == UserRole.MEMBER.value
    assert by_name["Alex"]["email"].endswith("@jira-synced.local")

    # Second sync stays idempotent with both distinct accounts intact.
    r2 = client.post("/api/v1/users/sync-jira", headers={"X-CSRF-Token": csrf})
    assert r2.status_code == 200
    assert r2.json()["added"] == 0
    assert r2.json()["existing"] == 2


def test_async_queue_worker_enqueues_and_runner_executes(
    client: TestClient,
    db: Session,
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    create_user(
        db,
        tenant_slug="t-worker",
        email="lead@worker.local",
        display_name="Priya Nair",
        role=UserRole.TEAM_LEAD.value,
        projects=["DEMO"],
        can_approve=True,
    )
    csrf = login_client(client, "lead@worker.local")
    conn_id = client.post("/api/v1/jira/connections/mock", json={}, headers={"X-CSRF-Token": csrf}).json()["id"]
    mid = client.post(
        "/api/v1/meetings",
        json={"title": "Worker Queue Test", "project_key": "DEMO", "connection_id": conn_id},
        headers={"X-CSRF-Token": csrf},
    ).json()["id"]
    assert (
        client.put(
            f"/api/v1/meetings/{mid}/transcript",
            json={"text": "Priya Nair: I will fix DEMO-101 invoice timeout today."},
            headers={"X-CSRF-Token": csrf},
        ).status_code
        == 200
    )

    queued = client.post(f"/api/v1/meetings/{mid}/process?async_job=true", headers={"X-CSRF-Token": csrf})
    assert queued.status_code == 201
    assert queued.json()["state"] == "QUEUED"
    job = db.scalar(select(ProcessingJob).where(ProcessingJob.entity_id == queued.json()["id"]))
    assert job is not None and job.status == "PENDING"

    from app.workers import runner

    monkeypatch.setattr(runner, "get_settings", lambda: test_settings)
    assert runner.run_once("pytest-worker") is True

    db.expire_all()
    run_status = client.get(f"/api/v1/meetings/{mid}/runs/{queued.json()['id']}")
    assert run_status.status_code == 200
    assert run_status.json()["state"] == "COMPLETED"
    drafts = client.get(f"/api/v1/drafts?meeting_id={mid}").json()
    assert len(drafts) == 1
    assert drafts[0]["jira_issue_key"] == "DEMO-101"


def test_production_safety_rejects_http_and_allows_option_b_self_approval() -> None:
    from cryptography.fernet import Fernet

    real_fernet = Fernet.generate_key().decode()
    with pytest.raises(ValueError, match="APP_BASE_URL must use https://"):
        Settings(
            _env_file=None,
            app_env="production",
            app_base_url="http://api.example.com",
            frontend_base_url="https://app.example.com",
            session_secret_key="a" * 64,
            token_encryption_key=real_fernet,
            cookie_secure=True,
            database_url="postgresql+psycopg://u:p@db/ttt",
            allow_self_approval=False,
        ).validate_runtime_safety()

    with pytest.raises(ValueError, match="CORS_ORIGINS must not contain wildcard"):
        Settings(
            _env_file=None,
            app_env="production",
            app_base_url="https://api.example.com",
            frontend_base_url="https://app.example.com",
            cors_origins="*",
            session_secret_key="a" * 64,
            token_encryption_key=real_fernet,
            cookie_secure=True,
            database_url="postgresql+psycopg://u:p@db/ttt",
            allow_self_approval=False,
        ).validate_runtime_safety()

    # Option B: owner self-approval is permitted in production (default remains false;
    # admins toggle it explicitly via Audit & Settings with a warning modal & audit trail).
    Settings(
        _env_file=None,
        app_env="production",
        app_base_url="https://api.example.com",
        frontend_base_url="https://app.example.com",
        session_secret_key="a" * 64,
        token_encryption_key=real_fernet,
        cookie_secure=True,
        database_url="postgresql+psycopg://u:p@db/ttt",
        allow_self_approval=True,
    ).validate_runtime_safety()

    # Valid hardened production settings succeed.
    Settings(
        _env_file=None,
        app_env="production",
        app_base_url="https://api.example.com",
        frontend_base_url="https://app.example.com",
        session_secret_key="a" * 64,
        token_encryption_key=real_fernet,
        cookie_secure=True,
        database_url="postgresql+psycopg://u:p@db/ttt",
        allow_self_approval=False,
    ).validate_runtime_safety()


def test_scanned_pdf_ocr_gracefully_handles_missing_tesseract(tmp_path: Path) -> None:
    _ = tmp_path
    writer = PdfWriter()
    writer.add_blank_page(width=300, height=300)
    buf = io.BytesIO()
    writer.write(buf)

    parsed = parse_document_bytes(extension=".pdf", data=buf.getvalue(), ocr_enabled=True)
    # Depending on whether Tesseract is installed on the host, either OCR succeeded or warned cleanly.
    assert any(
        w in parsed.warnings
        for w in ("OCR_ENGINE_UNAVAILABLE", "SCANNED_PDF_OCR_APPLIED", "SCANNED_PDF_NO_TEXT_AFTER_OCR")
    )
