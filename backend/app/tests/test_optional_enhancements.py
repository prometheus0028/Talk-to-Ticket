"""Tests for GDPR self-service export, optional semantic embeddings, and active review timer metrics."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.crypto import TokenCipher
from app.db.models import (
    Approval,
    AuditEvent,
    Draft,
    DraftRevision,
    DraftState,
    ExtractedItem,
    JiraConnection,
    JiraConnectionState,
    Meeting,
    ProcessingRun,
    UserRole,
)
from app.integrations.jira.base import JiraIssueDTO
from app.services.embeddings import compute_semantic_scores, cosine_similarity
from app.services.jira_matcher import match_issue_candidates
from app.tests.conftest import create_user, login_client


def test_self_service_gdpr_export_is_scoped_and_redacted(
    client: TestClient, db: Session, test_settings: Settings
) -> None:
    alice = create_user(
        db,
        tenant_slug="exp-ws",
        email="alice@exp.local",
        display_name="Alice Export",
        role=UserRole.WORK_OWNER.value,
        projects=["DEMO"],
        can_approve=True,
    )
    bob = create_user(
        db,
        tenant_slug="exp-ws",
        email="bob@exp.local",
        display_name="Bob Other",
        role=UserRole.WORK_OWNER.value,
        projects=["DEMO"],
    )

    cipher = TokenCipher(test_settings)
    db.add(
        JiraConnection(
            tenant_id=alice.tenant_id,
            user_id=alice.id,
            mode="oauth_3lo",
            scope="personal",
            state=JiraConnectionState.CONNECTED.value,
            site_name="Alice Site",
            access_token_encrypted=cipher.encrypt("SUPER_SECRET_ACCESS_TOKEN"),
            refresh_token_encrypted=cipher.encrypt("SUPER_SECRET_REFRESH_TOKEN"),
            webhook_secret_encrypted=cipher.encrypt("SUPER_SECRET_WEBHOOK_SECRET"),
        )
    )
    db.add(
        Meeting(
            tenant_id=alice.tenant_id,
            project_key="DEMO",
            created_by_user_id=alice.id,
            title="Alice Private Sync",
            source_type="transcript_paste",
        )
    )
    db.add(
        Meeting(
            tenant_id=bob.tenant_id,
            project_key="DEMO",
            created_by_user_id=bob.id,
            title="Bob Secret Meeting",
            source_type="transcript_paste",
        )
    )
    db.commit()

    # Unauthenticated denied
    assert client.get("/api/v1/users/me/export").status_code == 401

    login_client(client, "alice@exp.local")
    res = client.get("/api/v1/users/me/export")
    assert res.status_code == 200
    assert "attachment" in res.headers.get("content-disposition", "")
    assert res.headers.get("cache-control") == "no-store"

    raw = res.text
    assert "SUPER_SECRET_ACCESS_TOKEN" not in raw
    assert "SUPER_SECRET_REFRESH_TOKEN" not in raw
    assert "SUPER_SECRET_WEBHOOK_SECRET" not in raw
    assert "password_hash" not in raw
    assert "Bob Secret Meeting" not in raw

    body = res.json()
    assert body["profile"]["email"] == "alice@exp.local"
    assert [m["title"] for m in body["meetings_created"]] == ["Alice Private Sync"]
    assert len(body["jira_connections"]) == 1

    ev = db.scalar(select(AuditEvent).where(AuditEvent.action == "USER_DATA_EXPORTED"))
    assert ev is not None
    assert ev.actor_user_id == alice.id


def test_optional_semantic_embeddings_boost_and_never_override_exact_key() -> None:
    issues = [
        JiraIssueDTO(
            issue_key="PROJ-101",
            project_key="PROJ",
            summary="Invoice export CSV 504 timeout",
            description="Billing export worker stalls on large CSV batches.",
            status_name="In Progress",
        ),
        JiraIssueDTO(
            issue_key="PROJ-102",
            project_key="PROJ",
            summary="Atlassian SSO OAuth login redirect",
            description="Callback redirect URI configuration for login.",
            status_name="To Do",
        ),
    ]

    assert cosine_similarity([1.0, 0.0], [1.0, 0.0]) == 1.0
    assert cosine_similarity([1.0, 0.0], [0.0, 1.0]) == 0.0

    # Disabled by default -> returns None
    disabled_cfg = Settings(_env_file=None, embeddings_provider="none")
    assert compute_semantic_scores(disabled_cfg, query_text="invoice timeout", issues=issues) is None

    # Local deterministic embeddings rank matching ticket higher
    mock_cfg = Settings(_env_file=None, embeddings_provider="mock_local")
    scores = compute_semantic_scores(
        mock_cfg,
        query_text="billing invoice export CSV generation stalling",
        issues=issues,
    )
    assert scores is not None
    assert scores["PROJ-101"] > scores["PROJ-102"]

    outcome = match_issue_candidates(
        evidence_text="exporting billing CSVs is stalling",
        explicit_keys_in_evidence=[],
        meeting_keys=[],
        target_project_key="PROJ",
        authorized_issues=issues,
        semantic_scores={"PROJ-101": 0.92, "PROJ-102": 0.05},
    )
    assert outcome.selected_issue_key == "PROJ-101"
    assert "semantic_similarity" in outcome.signals

    # Safety invariant: semantic score NEVER overrides contradictory exact key in evidence!
    override_check = match_issue_candidates(
        evidence_text="PROJ-102 callback redirect is ready.",
        explicit_keys_in_evidence=["PROJ-102"],
        meeting_keys=[],
        target_project_key="PROJ",
        authorized_issues=issues,
        semantic_scores={"PROJ-101": 0.99, "PROJ-102": 0.01},
    )
    assert override_check.selected_issue_key == "PROJ-102"
    assert override_check.decision == "match"


def test_active_review_seconds_persisted_and_preferred_in_metrics(client: TestClient, db: Session) -> None:
    admin = create_user(
        db,
        tenant_slug="timer-ws",
        email="admin@timer.local",
        display_name="Timer Admin",
        role=UserRole.PROJECT_ADMIN.value,
        projects=["DEMO"],
        can_approve=True,
        can_admin=True,
    )

    old_time = datetime.now(UTC) - timedelta(hours=5)
    meeting = Meeting(
        tenant_id=admin.tenant_id,
        project_key="DEMO",
        created_by_user_id=admin.id,
        title="Timer Sync",
        source_type="transcript_paste",
    )
    db.add(meeting)
    db.flush()

    run = ProcessingRun(
        tenant_id=admin.tenant_id,
        meeting_id=meeting.id,
        run_fingerprint=f"fp-{meeting.id}",
        state="COMPLETED",
    )
    db.add(run)
    db.flush()

    item = ExtractedItem(
        tenant_id=admin.tenant_id,
        meeting_id=meeting.id,
        run_id=run.id,
        kind="progress",
        source_text="Timer Admin finished DEMO-101.",
        explicit_due_date_text="2026-12-30",
        evidence_valid=True,
        selected_issue_key="DEMO-101",
        match_decision="match",
        confidence_band="high",
    )
    db.add(item)
    db.flush()

    draft = Draft(
        tenant_id=admin.tenant_id,
        meeting_id=meeting.id,
        item_id=item.id,
        project_key="DEMO",
        jira_issue_key="DEMO-101",
        jira_assignee_display_name="Timer Admin",
        work_owner_user_id=admin.id,
        status=DraftState.PENDING_REVIEW.value,
        created_at=old_time,
        updated_at=old_time,
    )
    db.add(draft)
    db.flush()

    rev = DraftRevision(
        tenant_id=admin.tenant_id,
        draft_id=draft.id,
        revision_number=1,
        jira_issue_key="DEMO-101",
        body_text="Timer Admin finished DEMO-101. (Due: 2026-12-30)",
        content_hash="b" * 64,
        author_user_id=admin.id,
    )
    db.add(rev)
    db.flush()
    draft.current_revision_id = rev.id
    db.commit()

    csrf = login_client(client, "admin@timer.local")
    approve_res = client.post(
        f"/api/v1/drafts/{draft.id}/approve",
        json={"revision_id": rev.id, "content_hash": rev.content_hash, "active_review_seconds": 18},
        headers={"X-CSRF-Token": csrf},
    )
    assert approve_res.status_code == 200, approve_res.text

    stored = db.scalar(select(Approval).where(Approval.draft_id == draft.id))
    assert stored is not None
    assert stored.active_review_seconds == 18

    # Metrics MUST prefer active_review_seconds (18s) instead of 5-hour queue wait!
    metrics = client.get("/api/v1/dashboard/metrics?baseline_manual_minutes=4")
    assert metrics.status_code == 200
    data = metrics.json()
    assert data["timing_source"] == "active_review"
    assert data["active_review_count"] == 1
    assert data["median_approval_seconds"] == 18.0
    assert data["under_30s_rate"] == 100.0
