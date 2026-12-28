"""Tests verifying flags auto-clear only when their underlying issue is actually resolved."""

from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.db.models import (
    Draft,
    DraftRevision,
    DraftState,
    ExtractedItem,
    Meeting,
    ProcessingRun,
    Transcript,
    UserRole,
)
from app.tests.conftest import create_user, login_client


def test_flags_auto_clear_on_issue_kind_and_speaker_resolution(client: TestClient, db: Session) -> None:
    admin = create_user(
        db,
        tenant_slug="flag-res",
        email="admin@flags.local",
        display_name="Flag Admin",
        role=UserRole.PROJECT_ADMIN.value,
        projects=["DEMO"],
        can_approve=True,
        can_admin=True,
    )
    meeting = Meeting(
        tenant_id=admin.tenant_id,
        project_key="DEMO",
        created_by_user_id=admin.id,
        title="Flag Resolution Sync",
        source_type="transcript_paste",
    )
    db.add(meeting)
    db.flush()
    db.add(
        Transcript(
            tenant_id=admin.tenant_id,
            meeting_id=meeting.id,
            source_kind="paste",
            normalized_text="Speaker 1: Will finish DEMO-101 tomorrow.",
        )
    )
    run = ProcessingRun(
        tenant_id=admin.tenant_id,
        meeting_id=meeting.id,
        run_fingerprint="flag-res-fp",
        state="COMPLETED",
    )
    db.add(run)
    db.flush()
    item = ExtractedItem(
        tenant_id=admin.tenant_id,
        meeting_id=meeting.id,
        run_id=run.id,
        speaker_label="Speaker 1",
        kind="next_step",
        source_text="Will finish DEMO-101 tomorrow.",
        evidence_valid=True,
        uncertainty_flags=[
            "issue_not_found",
            "conflicting_issue_keys",
            "low_match_signal",
            "kind_uncertain",
            "speaker_unconfirmed",
            "deadline_ambiguous",
        ],
    )
    db.add(item)
    db.flush()
    draft = Draft(
        tenant_id=admin.tenant_id,
        meeting_id=meeting.id,
        item_id=item.id,
        project_key="DEMO",
        jira_issue_key=None,
        status=DraftState.NEEDS_ISSUE.value,
        blocking_flags=["issue_not_found", "conflicting_issue_keys", "speaker_unconfirmed"],
    )
    db.add(draft)
    db.flush()
    rev = DraftRevision(
        tenant_id=admin.tenant_id,
        draft_id=draft.id,
        revision_number=1,
        jira_issue_key=None,
        body_text="Flag Admin will finish DEMO-101.",
        content_hash="f" * 64,
        author_user_id=admin.id,
    )
    db.add(rev)
    db.flush()
    draft.current_revision_id = rev.id
    db.commit()

    csrf = login_client(client, "admin@flags.local")

    # 1. Selecting an issue clears issue flags from BOTH blocking_flags and uncertainty_flags.
    r_issue = client.put(
        f"/api/v1/items/{item.id}/issue",
        json={"issue_key": "DEMO-101"},
        headers={"X-CSRF-Token": csrf},
    )
    assert r_issue.status_code == 200
    body = r_issue.json()
    assert "issue_not_found" not in body["blocking_flags"]
    assert "conflicting_issue_keys" not in body["blocking_flags"]
    assert "issue_not_found" not in body["evidence_item"]["uncertainty_flags"]
    assert "conflicting_issue_keys" not in body["evidence_item"]["uncertainty_flags"]
    assert "low_match_signal" not in body["evidence_item"]["uncertainty_flags"]
    # Unrelated flags remain until resolved!
    assert "deadline_ambiguous" in body["evidence_item"]["uncertainty_flags"]
    assert "kind_uncertain" in body["evidence_item"]["uncertainty_flags"]
    assert "speaker_unconfirmed" in body["evidence_item"]["uncertainty_flags"]

    # 2. Confirming the SAME kind clears kind_uncertain without hiding deadline_ambiguous.
    r_kind = client.patch(
        f"/api/v1/drafts/{draft.id}/details",
        json={"kind": "next_step"},
        headers={"X-CSRF-Token": csrf},
    )
    assert r_kind.status_code == 200
    body = r_kind.json()
    assert "kind_uncertain" not in body["evidence_item"]["uncertainty_flags"]
    assert "deadline_ambiguous" in body["evidence_item"]["uncertainty_flags"]

    # 3. Confirming the speaker clears speaker_unconfirmed from BOTH draft and item.
    r_sp = client.put(
        f"/api/v1/meetings/{meeting.id}/speakers",
        json={"mappings": [{"speaker_label": "Speaker 1", "resolved_user_id": admin.id, "confirmed": True}]},
        headers={"X-CSRF-Token": csrf},
    )
    assert r_sp.status_code == 200
    body = client.get(f"/api/v1/drafts/{draft.id}").json()
    assert "speaker_unconfirmed" not in body["blocking_flags"]
    assert "speaker_unconfirmed" not in body["evidence_item"]["uncertainty_flags"]
    assert "deadline_ambiguous" in body["evidence_item"]["uncertainty_flags"]

    # 4. Setting an exact due date clears deadline_ambiguous automatically.
    r_due = client.patch(
        f"/api/v1/drafts/{draft.id}/details",
        json={"due_date_iso": "2026-12-30"},
        headers={"X-CSRF-Token": csrf},
    )
    assert r_due.status_code == 200
    body = r_due.json()
    assert "deadline_ambiguous" not in body["evidence_item"]["uncertainty_flags"]
    assert body["blocking_flags"] == []
    assert body["evidence_item"]["uncertainty_flags"] == []
