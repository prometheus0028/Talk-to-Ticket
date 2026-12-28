"""Tests for governance toggle (Option B), reminders, efficiency metrics & meeting auto-capture."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import (
    Approval,
    AuditEvent,
    Draft,
    DraftRevision,
    DraftState,
    ExtractedItem,
    IssueCandidate,
    Meeting,
    ProcessingRun,
    UserRole,
)
from app.integrations.meetings.base import MeetingCaptureError
from app.integrations.meetings.google_meet_adapter import GoogleMeetCaptureAdapter
from app.integrations.meetings.teams_adapter import TeamsCaptureAdapter
from app.integrations.meetings.zoom_adapter import ZoomCaptureAdapter
from app.services.reminder_service import send_pending_approval_reminders
from app.tests.conftest import create_user, login_client


def _seed_meeting_and_draft(
    db: Session,
    *,
    tenant_id: str,
    user_id: str,
    project_key: str = "DEMO",
    status: str = DraftState.PENDING_REVIEW.value,
    issue_key: str = "DEMO-101",
    top_cand_key: str = "DEMO-101",
    created_hours_ago: int = 36,
    approved_after_sec: int | None = None,
) -> Draft:
    now = datetime.now(UTC)
    created_at = now - timedelta(hours=created_hours_ago)
    meeting = Meeting(
        tenant_id=tenant_id,
        project_key=project_key,
        created_by_user_id=user_id,
        title="Weekly Review",
        source_type="transcript_paste",
    )
    db.add(meeting)
    db.flush()

    item = ExtractedItem(
        tenant_id=tenant_id,
        meeting_id=meeting.id,
        run_id="run-unused",
        kind="progress",
        source_text="SECRET_TRANSCRIPT_BODY should never leak into reminders.",
        evidence_valid=True,
        selected_issue_key=issue_key,
        match_decision="match",
        confidence_band="high",
    )
    run = ProcessingRun(
        tenant_id=tenant_id,
        meeting_id=meeting.id,
        run_fingerprint=f"fp-{meeting.id}",
        state="COMPLETED",
    )
    db.add(run)
    db.flush()
    item.run_id = run.id
    db.add(item)
    db.flush()

    db.add(
        IssueCandidate(
            tenant_id=tenant_id,
            item_id=item.id,
            issue_key=top_cand_key,
            project_key=project_key,
            summary="Test ticket",
            score=100.0,
            rank=1,
            signals=["exact_key_in_evidence"],
            explanation="Exact key",
        )
    )

    draft = Draft(
        tenant_id=tenant_id,
        meeting_id=meeting.id,
        item_id=item.id,
        project_key=project_key,
        jira_issue_key=issue_key,
        work_owner_user_id=user_id,
        status=status,
        created_at=created_at,
        updated_at=created_at,
    )
    db.add(draft)
    db.flush()

    rev = DraftRevision(
        tenant_id=tenant_id,
        draft_id=draft.id,
        revision_number=1,
        jira_issue_key=issue_key,
        body_text="SECRET_DRAFT_COMMENT_BODY never leaves app.",
        content_hash="a" * 64,
        author_user_id=user_id,
    )
    db.add(rev)
    db.flush()
    draft.current_revision_id = rev.id

    if approved_after_sec is not None:
        db.add(
            Approval(
                tenant_id=tenant_id,
                draft_id=draft.id,
                revision_id=rev.id,
                content_hash=rev.content_hash,
                approver_user_id=user_id,
                decision="APPROVED",
                created_at=created_at + timedelta(seconds=approved_after_sec),
            )
        )
    db.commit()
    db.refresh(draft)
    return draft


def test_governance_toggle_rbac_and_audit(client: TestClient, db: Session) -> None:
    create_user(
        db,
        tenant_slug="gov-ws",
        email="owner@gov.local",
        display_name="Owner User",
        role=UserRole.MEMBER.value,
        projects=["DEMO"],
    )
    create_user(
        db,
        tenant_slug="gov-ws",
        email="admin@gov.local",
        display_name="Admin User",
        role=UserRole.PROJECT_ADMIN.value,
        projects=["DEMO"],
        can_approve=True,
        can_admin=True,
    )

    # Member cannot modify governance policy; self-approval defaults to True
    member_csrf = login_client(client, "owner@gov.local")
    get_res = client.get("/api/v1/settings/governance")
    assert get_res.status_code == 200
    assert get_res.json()["allow_self_approval"] is True

    denied = client.put(
        "/api/v1/settings/governance",
        json={"allow_self_approval": False},
        headers={"X-CSRF-Token": member_csrf},
    )
    assert denied.status_code == 403

    # Project Admin toggles self-approval off & audit event is recorded
    admin_csrf = login_client(client, "admin@gov.local")
    upd = client.put(
        "/api/v1/settings/governance",
        json={"allow_self_approval": False, "route_fallback_to_jira_assignee": True},
        headers={"X-CSRF-Token": admin_csrf},
    )
    assert upd.status_code == 200
    assert upd.json()["allow_self_approval"] is False
    assert upd.json()["route_fallback_to_jira_assignee"] is True

    ev = db.scalar(select(AuditEvent).where(AuditEvent.action == "GOVERNANCE_POLICY_UPDATED"))
    assert ev is not None
    assert ev.metadata_json["changes"]["allow_self_approval"] == {"from": True, "to": False}


def test_reminders_content_minimal_and_cooldown(db: Session, client: TestClient) -> None:
    create_user(
        db,
        tenant_slug="rem-ws",
        email="owner@rem.local",
        display_name="Owner User",
        role=UserRole.MEMBER.value,
        projects=["DEMO"],
    )
    admin = create_user(
        db,
        tenant_slug="rem-ws",
        email="admin@rem.local",
        display_name="Admin User",
        role=UserRole.PROJECT_ADMIN.value,
        projects=["DEMO"],
        can_approve=True,
        can_admin=True,
    )
    draft = _seed_meeting_and_draft(db, tenant_id=admin.tenant_id, user_id=admin.id, created_hours_ago=30)

    # Member cannot invoke reminders API
    member_csrf = login_client(client, "owner@rem.local")
    denied = client.post(
        "/api/v1/reminders/send",
        json={"min_age_hours": 0, "cooldown_hours": 24, "dry_run": True},
        headers={"X-CSRF-Token": member_csrf},
    )
    assert denied.status_code == 403

    # Service test with mocked webhook verifies payload is strictly content-minimal & cooldown prevents resend
    captured: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        captured.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, text="ok")

    cfg = Settings(
        _env_file=None,
        slack_webhook_url="https://hooks.slack.com/services/T00/B00/XXX",
        frontend_base_url="https://ttt.example.com",
    )
    mock_http = httpx.Client(transport=httpx.MockTransport(handler))
    summary1 = send_pending_approval_reminders(
        db,
        settings=cfg,
        tenant_id=admin.tenant_id,
        project_keys={"DEMO"},
        min_age_hours=24,
        cooldown_hours=24,
        dry_run=False,
        actor_user_id=admin.id,
        client=mock_http,
    )
    assert summary1.eligible == 1
    assert summary1.sent == 1
    assert summary1.channels_delivered == ["slack"]
    assert len(captured) == 1
    blob = str(captured[0])
    assert "SECRET_TRANSCRIPT_BODY" not in blob
    assert "SECRET_DRAFT_COMMENT_BODY" not in blob
    assert draft.id in blob

    # Second run inside 24h cooldown skips the draft
    summary2 = send_pending_approval_reminders(
        db,
        settings=cfg,
        tenant_id=admin.tenant_id,
        project_keys={"DEMO"},
        min_age_hours=24,
        cooldown_hours=24,
        dry_run=False,
        actor_user_id=admin.id,
        client=mock_http,
    )
    assert summary2.eligible == 0
    assert summary2.skipped_cooldown == 1
    mock_http.close()


def test_dashboard_metrics_measures_latency_and_marks_estimates(client: TestClient, db: Session) -> None:
    admin = create_user(
        db,
        tenant_slug="met-ws",
        email="admin@met.local",
        display_name="Admin User",
        role=UserRole.PROJECT_ADMIN.value,
        projects=["DEMO"],
        can_approve=True,
        can_admin=True,
    )

    _seed_meeting_and_draft(
        db,
        tenant_id=admin.tenant_id,
        user_id=admin.id,
        project_key="DEMO",
        status=DraftState.POSTED.value,
        issue_key="DEMO-101",
        top_cand_key="DEMO-101",
        approved_after_sec=18,
    )
    _seed_meeting_and_draft(
        db,
        tenant_id=admin.tenant_id,
        user_id=admin.id,
        project_key="DEMO",
        status=DraftState.POSTED.value,
        issue_key="DEMO-102",
        top_cand_key="DEMO-101",  # different from top candidate -> not counted as accepted
        approved_after_sec=42,
    )

    login_client(client, "admin@met.local")
    res = client.get("/api/v1/dashboard/metrics?baseline_manual_minutes=4&hourly_rate_inr=1000")
    assert res.status_code == 200
    data = res.json()
    assert data["approvals_count"] == 2
    assert data["median_approval_seconds"] == 30.0
    assert data["avg_approval_seconds"] == 30.0
    assert data["under_30s_count"] == 1
    assert data["under_30s_rate"] == 50.0
    assert data["ai_match_total"] == 2
    assert data["ai_match_accepted"] == 1
    assert data["ai_match_acceptance_rate"] == 50.0
    assert data["evidence_valid_rate"] == 100.0
    assert data["is_estimate"] is True
    assert data["estimated_minutes_saved"] == 7.0  # 2 * (4.0 - 0.5)
    assert data["estimated_value_saved_inr"] > 0


def test_meeting_capture_adapters_and_sync_dedup(
    client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Unconfigured adapters fail cleanly
    empty_cfg = Settings(_env_file=None)
    with pytest.raises(MeetingCaptureError, match="not configured"):
        TeamsCaptureAdapter(empty_cfg).fetch_recent_transcripts(since=datetime.now(UTC))
    with pytest.raises(MeetingCaptureError, match="not configured"):
        ZoomCaptureAdapter(empty_cfg).fetch_recent_transcripts(since=datetime.now(UTC))
    with pytest.raises(MeetingCaptureError, match="not configured"):
        GoogleMeetCaptureAdapter(empty_cfg).fetch_recent_transcripts(since=datetime.now(UTC))

    # Teams adapter happy path
    vtt = "WEBVTT\n\n00:00:01.000 --> 00:00:05.000\nPriya Nair: I will fix DEMO-101 tomorrow.\n"

    def teams_handler(req: httpx.Request) -> httpx.Response:
        if "oauth2/v2.0/token" in str(req.url):
            return httpx.Response(200, json={"access_token": "tok"})
        if "getAllTranscripts" in str(req.url):
            return httpx.Response(
                200,
                json={
                    "value": [
                        {
                            "id": "t1",
                            "meetingId": "m1",
                            "meetingSubject": "Sprint Sync",
                            "createdDateTime": "2026-12-20T10:00:00Z",
                            "transcriptContentUrl": "https://graph.microsoft.com/v1.0/t1/content",
                        }
                    ]
                },
            )
        return httpx.Response(200, text=vtt)

    teams_cfg = Settings(
        _env_file=None,
        teams_capture_tenant_id="tenant-1",
        teams_capture_client_id="cid",
        teams_capture_client_secret="csec",
        teams_capture_organizer_user_id="org-1",
    )
    teams_items = TeamsCaptureAdapter(
        teams_cfg, client=httpx.Client(transport=httpx.MockTransport(teams_handler))
    ).fetch_recent_transcripts(since=datetime.now(UTC) - timedelta(days=7))
    assert len(teams_items) == 1
    assert teams_items[0].provider == "teams"

    # Zoom adapter rate limit 429 handling
    def zoom_429(req: httpx.Request) -> httpx.Response:
        if "oauth/token" in str(req.url):
            return httpx.Response(200, json={"access_token": "ztok"})
        return httpx.Response(429)

    zoom_cfg = Settings(
        _env_file=None,
        zoom_capture_account_id="acc",
        zoom_capture_client_id="zcid",
        zoom_capture_client_secret="zsec",
    )
    with pytest.raises(MeetingCaptureError) as exc_info:
        ZoomCaptureAdapter(
            zoom_cfg, client=httpx.Client(transport=httpx.MockTransport(zoom_429))
        ).fetch_recent_transcripts(since=datetime.now(UTC) - timedelta(days=7))
    assert exc_info.value.http_status == 429
    assert exc_info.value.retryable is True

    # Google Meet RS256 service account adapter happy path
    rsa_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = rsa_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    import json

    sa_json = json.dumps({"client_email": "sa@proj.iam.gserviceaccount.com", "private_key": pem})

    def gmeet_handler(req: httpx.Request) -> httpx.Response:
        if "oauth2.googleapis.com" in str(req.url):
            return httpx.Response(200, json={"access_token": "gtok"})
        if "/files?" in str(req.url):
            return httpx.Response(
                200,
                json={"files": [{"id": "file1", "name": "Standup Transcript", "mimeType": "text/vtt"}]},
            )
        return httpx.Response(200, text=vtt)

    gmeet_cfg = Settings(
        _env_file=None,
        gmeet_capture_service_account_json=sa_json,
        gmeet_capture_folder_id="folder_abc123",
    )
    gmeet_items = GoogleMeetCaptureAdapter(
        gmeet_cfg, client=httpx.Client(transport=httpx.MockTransport(gmeet_handler))
    ).fetch_recent_transcripts(since=datetime.now(UTC) - timedelta(days=7))
    assert len(gmeet_items) == 1
    assert gmeet_items[0].provider == "google_meet"

    # End-to-end API sync deduplicates identical external_meeting_id
    create_user(
        db,
        tenant_slug="cap-ws",
        email="admin@cap.local",
        display_name="Admin User",
        role=UserRole.PROJECT_ADMIN.value,
        projects=["DEMO"],
        can_approve=True,
        can_admin=True,
    )
    admin_csrf = login_client(client, "admin@cap.local")
    monkeypatch.setattr(
        TeamsCaptureAdapter,
        "fetch_recent_transcripts",
        lambda self, *, since, limit=10: teams_items,
    )
    status_res = client.get("/api/v1/integrations/meetings/status")
    assert status_res.status_code == 200
    assert len(status_res.json()["providers"]) == 3

    sync1 = client.post(
        "/api/v1/integrations/meetings/sync",
        json={"provider": "teams", "project_key": "DEMO", "lookback_days": 7, "limit": 10},
        headers={"X-CSRF-Token": admin_csrf},
    )
    assert sync1.status_code == 200
    assert sync1.json()["imported"] == 1
    assert sync1.json()["skipped_duplicates"] == 0

    sync2 = client.post(
        "/api/v1/integrations/meetings/sync",
        json={"provider": "teams", "project_key": "DEMO", "lookback_days": 7, "limit": 10},
        headers={"X-CSRF-Token": admin_csrf},
    )
    assert sync2.status_code == 200
    assert sync2.json()["imported"] == 0
    assert sync2.json()["skipped_duplicates"] == 1
