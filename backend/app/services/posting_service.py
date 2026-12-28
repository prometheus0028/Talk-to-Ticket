"""Immutable revision edits, hash-bound approval, safe single-shot posting, and reconciliation."""

from __future__ import annotations

import re
import uuid
from datetime import UTC, date, datetime

from fastapi import status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.core.policy import ensure_project_access
from app.db.models import (
    Approval,
    Draft,
    DraftRevision,
    DraftState,
    DuplicateReservation,
    ExtractedItem,
    PostAttempt,
    Tenant,
    User,
    assert_draft_transition,
)
from app.integrations.jira.base import JiraAdapter, JiraAdapterError
from app.services.adf_builder import (
    build_adf_comment,
    build_jira_comment_properties,
    compute_revision_content_hash,
)
from app.services.audit_service import record_audit_event

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_INLINE_ISO_DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")


def _extract_valid_iso_date(value: str | None) -> str | None:
    if not value:
        return None
    stripped = value.strip()
    if _ISO_DATE_RE.match(stripped):
        try:
            date.fromisoformat(stripped)
            return stripped
        except ValueError:
            return None
    m = _INLINE_ISO_DATE_RE.search(stripped)
    if m:
        try:
            date.fromisoformat(m.group(1))
            return m.group(1)
        except ValueError:
            return None
    return None


def _ensure_required_posting_fields(db: Session, draft: Draft, rev: DraftRevision) -> None:
    """Enforce that BOTH a Jira assignee and an exact ISO due date exist before approving or posting."""
    if not (draft.jira_assignee_display_name or "").strip():
        raise AppError(
            code="MISSING_JIRA_ASSIGNEE",
            message="A Jira assignee is required before approving or posting.",
            status_code=status.HTTP_400_BAD_REQUEST,
            next_action="Enter or assign a Jira assignee in Draft Review before continuing.",
        )
    ext_item = db.get(ExtractedItem, draft.item_id) if draft.item_id else None
    resolved_due = _extract_valid_iso_date(ext_item.explicit_due_date_text if ext_item else None)
    if resolved_due is None:
        resolved_due = _extract_valid_iso_date(rev.body_text)
    if resolved_due is None:
        raise AppError(
            code="MISSING_DUE_DATE",
            message="An exact due date (YYYY-MM-DD) is required before approving or posting.",
            status_code=status.HTTP_400_BAD_REQUEST,
            next_action="Pick an exact due date using the date selector in Draft Review.",
        )


def _lock_draft(db: Session, draft_id: str) -> Draft:
    stmt = select(Draft).where(Draft.id == draft_id)
    bind = db.get_bind()
    if bind is not None and bind.dialect.name == "postgresql":
        stmt = stmt.with_for_update()
    draft = db.scalar(stmt)
    if draft is None:
        raise AppError(
            code="DRAFT_NOT_FOUND",
            message="Draft was not found.",
            status_code=status.HTTP_404_NOT_FOUND,
        )
    return draft


def edit_draft_revision(
    db: Session,
    *,
    draft_id: str,
    actor: User,
    expected_revision_id: str,
    body_text: str,
    edit_note: str | None = None,
) -> DraftRevision:
    """Create a new immutable revision using optimistic concurrency; invalidates prior approval."""
    draft = _lock_draft(db, draft_id)
    if draft.tenant_id != actor.tenant_id:
        raise AppError(code="DRAFT_NOT_FOUND", message="Draft was not found.", status_code=status.HTTP_404_NOT_FOUND)
    ensure_project_access(db, actor, draft.project_key)

    if draft.status in (DraftState.POSTED.value, DraftState.POSTING.value, DraftState.CONTENT_PURGED.value):
        raise AppError(
            code="DRAFT_IMMUTABLE_STATE",
            message=f"Draft in state {draft.status} cannot be edited.",
            status_code=status.HTTP_409_CONFLICT,
        )
    if draft.current_revision_id != expected_revision_id:
        raise AppError(
            code="STALE_REVISION_CONFLICT",
            message="This draft was modified by another action. Reload before editing.",
            status_code=status.HTTP_409_CONFLICT,
            next_action="Refresh the draft review page to view the latest revision.",
        )

    latest_num = db.scalar(
        select(DraftRevision.revision_number)
        .where(DraftRevision.draft_id == draft.id)
        .order_by(DraftRevision.revision_number.desc())
        .limit(1)
    ) or 0
    new_num = int(latest_num) + 1

    ext_item = db.get(ExtractedItem, draft.item_id) if draft.item_id else None
    owner_user = db.get(User, draft.work_owner_user_id) if draft.work_owner_user_id else None
    adf = build_adf_comment(
        kind=ext_item.kind if ext_item else "update",
        body_text=body_text,
        draft_id=draft.id,
        revision_number=new_num,
        work_owner_label=owner_user.display_name if owner_user else None,
    )
    content_hash = compute_revision_content_hash(
        jira_issue_key=draft.jira_issue_key,
        body_text=body_text.strip(),
        adf_json=adf,
    )
    rev = DraftRevision(
        tenant_id=draft.tenant_id,
        draft_id=draft.id,
        revision_number=new_num,
        jira_issue_key=draft.jira_issue_key,
        body_text=body_text.strip(),
        adf_json=adf,
        content_hash=content_hash,
        author_user_id=actor.id,
        edit_note=(edit_note or "Edited during human review.")[:300],
    )
    db.add(rev)
    db.flush()

    prev_status = draft.status
    draft.current_revision_id = rev.id
    # Any edit after approval invalidates prior approval and returns draft to PENDING_REVIEW.
    if prev_status == DraftState.APPROVED.value:
        assert_draft_transition(prev_status, DraftState.PENDING_REVIEW.value)
        draft.status = DraftState.PENDING_REVIEW.value
        record_audit_event(
            db,
            tenant_id=draft.tenant_id,
            actor_user_id=actor.id,
            action="APPROVAL_WITHDRAWN",
            entity_type="draft",
            entity_id=draft.id,
            project_key=draft.project_key,
            revision_id=rev.id,
            metadata={"reason": "edit_after_approval"},
        )

    record_audit_event(
        db,
        tenant_id=draft.tenant_id,
        actor_user_id=actor.id,
        action="DRAFT_EDITED",
        entity_type="draft",
        entity_id=draft.id,
        project_key=draft.project_key,
        revision_id=rev.id,
        metadata={"revision_number": new_num},
    )
    db.commit()
    db.refresh(rev)
    return rev


def approve_draft_revision(
    db: Session,
    *,
    draft_id: str,
    actor: User,
    revision_id: str,
    content_hash: str,
    active_review_seconds: int | None = None,
) -> Approval:
    """Bind approval strictly to exact current revision_id and SHA-256 content_hash."""
    draft = _lock_draft(db, draft_id)
    if draft.tenant_id != actor.tenant_id:
        raise AppError(code="DRAFT_NOT_FOUND", message="Draft was not found.", status_code=status.HTTP_404_NOT_FOUND)
    ensure_project_access(db, actor, draft.project_key, require_approve=True)

    if draft.status != DraftState.PENDING_REVIEW.value:
        raise AppError(
            code="INVALID_DRAFT_STATE",
            message=f"Draft in state {draft.status} cannot be approved.",
            status_code=status.HTTP_409_CONFLICT,
        )
    if draft.current_revision_id != revision_id:
        raise AppError(
            code="STALE_REVISION_APPROVAL",
            message="Approval does not match the latest draft revision.",
            status_code=status.HTTP_409_CONFLICT,
            next_action="Reload the latest revision and review before approving.",
        )
    rev = db.get(DraftRevision, revision_id)
    if rev is None or rev.draft_id != draft.id:
        raise AppError(
            code="REVISION_NOT_FOUND", message="Draft revision not found.", status_code=status.HTTP_404_NOT_FOUND
        )
    if rev.content_hash != content_hash:
        raise AppError(
            code="CONTENT_HASH_MISMATCH",
            message="Approval content hash does not match stored immutable revision.",
            status_code=status.HTTP_409_CONFLICT,
        )
    if not draft.jira_issue_key:
        raise AppError(
            code="ISSUE_UNRESOLVED",
            message="Select a target Jira issue before approving.",
            status_code=status.HTTP_400_BAD_REQUEST,
        )
    if draft.blocking_flags:
        raise AppError(
            code="BLOCKING_FLAGS_PRESENT",
            message=f"Resolve safety flags before approval: {', '.join(draft.blocking_flags)}.",
            status_code=status.HTTP_400_BAD_REQUEST,
        )
    _ensure_required_posting_fields(db, draft, rev)

    tenant = db.get(Tenant, draft.tenant_id)
    if tenant and not tenant.allow_self_approval and draft.work_owner_user_id == actor.id:
        raise AppError(
            code="SELF_APPROVAL_DISALLOWED",
            message="Workspace policy does not allow the work owner to self-approve this draft.",
            status_code=status.HTTP_403_FORBIDDEN,
        )

    assert_draft_transition(draft.status, DraftState.APPROVED.value)
    draft.status = DraftState.APPROVED.value
    approval = Approval(
        tenant_id=draft.tenant_id,
        draft_id=draft.id,
        revision_id=rev.id,
        content_hash=rev.content_hash,
        approver_user_id=actor.id,
        decision="APPROVED",
        active_review_seconds=active_review_seconds,
        policy_snapshot_json={
            "allow_self_approval": tenant.allow_self_approval if tenant else False,
            "jira_issue_key": draft.jira_issue_key,
        },
    )
    db.add(approval)
    record_audit_event(
        db,
        tenant_id=draft.tenant_id,
        actor_user_id=actor.id,
        action="DRAFT_APPROVED",
        entity_type="draft",
        entity_id=draft.id,
        project_key=draft.project_key,
        revision_id=rev.id,
        metadata={"jira_issue_key": draft.jira_issue_key, "content_hash": rev.content_hash},
    )
    db.commit()
    db.refresh(approval)
    return approval


def post_approved_draft(
    db: Session,
    *,
    draft_id: str,
    adapter: JiraAdapter,
    actor_user_id: str | None = None,
    dry_run: bool = False,
) -> PostAttempt:
    """Execute the canonical safe posting algorithm (never trusts client-supplied bodies)."""
    draft = _lock_draft(db, draft_id)
    if draft.status != DraftState.APPROVED.value:
        raise AppError(
            code="DRAFT_NOT_APPROVED",
            message=f"Only APPROVED drafts can be posted (current state: {draft.status}).",
            status_code=status.HTTP_409_CONFLICT,
        )
    if not draft.current_revision_id or not draft.jira_issue_key:
        raise AppError(
            code="DRAFT_INCOMPLETE",
            message="Draft is missing target Jira issue or immutable revision.",
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    rev = db.get(DraftRevision, draft.current_revision_id)
    if rev is None:
        raise AppError(
            code="REVISION_NOT_FOUND", message="Approved revision missing.", status_code=status.HTTP_404_NOT_FOUND
        )

    approval = db.scalar(
        select(Approval)
        .where(
            Approval.draft_id == draft.id,
            Approval.revision_id == rev.id,
            Approval.content_hash == rev.content_hash,
            Approval.decision == "APPROVED",
        )
        .order_by(Approval.created_at.desc())
        .limit(1)
    )
    if approval is None:
        raise AppError(
            code="APPROVAL_MISSING_FOR_REVISION",
            message="No valid approval found for the current immutable revision.",
            status_code=status.HTTP_409_CONFLICT,
        )
    _ensure_required_posting_fields(db, draft, rev)

    if dry_run:
        assert_draft_transition(draft.status, DraftState.DRY_RUN_DONE.value)
        draft.status = DraftState.DRY_RUN_DONE.value
        attempt = PostAttempt(
            tenant_id=draft.tenant_id,
            draft_id=draft.id,
            revision_id=rev.id,
            content_hash=rev.content_hash,
            idempotency_key=f"dryrun-{uuid.uuid4().hex}",
            jira_issue_key=draft.jira_issue_key,
            result_class="DRY_RUN_DONE",
            completed_at=datetime.now(UTC),
        )
        db.add(attempt)
        db.commit()
        db.refresh(attempt)
        return attempt

    # Atomic duplicate-comment reservation across concurrent approvals.
    fp = draft.statement_fingerprint or rev.content_hash
    reservation = DuplicateReservation(
        tenant_id=draft.tenant_id,
        jira_issue_key=draft.jira_issue_key,
        statement_fingerprint=fp,
        draft_id=draft.id,
    )
    db.add(reservation)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise AppError(
            code="DUPLICATE_COMMENT_BLOCKED",
            message=f"An identical update for {draft.jira_issue_key} is already reserved or posted.",
            status_code=status.HTTP_409_CONFLICT,
            next_action="Inspect existing comments or previous drafts for this issue.",
        ) from exc

    idem_key = uuid.uuid4().hex
    assert_draft_transition(draft.status, DraftState.POSTING.value)
    draft.status = DraftState.POSTING.value
    attempt = PostAttempt(
        tenant_id=draft.tenant_id,
        draft_id=draft.id,
        revision_id=rev.id,
        content_hash=rev.content_hash,
        idempotency_key=idem_key,
        jira_issue_key=draft.jira_issue_key,
        result_class="PENDING",
    )
    db.add(attempt)
    record_audit_event(
        db,
        tenant_id=draft.tenant_id,
        actor_user_id=actor_user_id,
        actor_type="user" if actor_user_id else "system_worker",
        action="POST_STARTED",
        entity_type="draft",
        entity_id=draft.id,
        project_key=draft.project_key,
        revision_id=rev.id,
        metadata={"jira_issue_key": draft.jira_issue_key, "idempotency_key": idem_key, "mode": adapter.mode},
    )
    db.commit()

    # Load ADF strictly from stored DB revision and call Jira ONCE.
    props = build_jira_comment_properties(
        draft_id=draft.id,
        revision_id=rev.id,
        content_hash=rev.content_hash,
        idempotency_key=idem_key,
    )
    try:
        comment = adapter.create_comment(draft.jira_issue_key, dict(rev.adf_json), properties=props)
    except JiraAdapterError as exc:
        attempt.http_status = exc.http_status
        attempt.error_code = exc.code
        attempt.error_summary = exc.message[:500]
        attempt.completed_at = datetime.now(UTC)
        if exc.uncertain_outcome:
            attempt.result_class = "POST_UNCERTAIN"
            assert_draft_transition(draft.status, DraftState.POST_UNCERTAIN.value)
            draft.status = DraftState.POST_UNCERTAIN.value
            record_audit_event(
                db,
                tenant_id=draft.tenant_id,
                actor_user_id=actor_user_id,
                actor_type="system_worker",
                action="POST_UNCERTAIN",
                entity_type="draft",
                entity_id=draft.id,
                project_key=draft.project_key,
                revision_id=rev.id,
                outcome="uncertain",
                metadata={"error_code": exc.code},
            )
        else:
            attempt.result_class = "POST_FAILED"
            assert_draft_transition(draft.status, DraftState.POST_FAILED.value)
            draft.status = DraftState.POST_FAILED.value
            # Safe to release duplicate reservation only on definite non-acceptance (4xx rejection).
            if exc.http_status in (400, 403, 404, 429):
                db.delete(reservation)
            record_audit_event(
                db,
                tenant_id=draft.tenant_id,
                actor_user_id=actor_user_id,
                actor_type="system_worker",
                action="POST_FAILED",
                entity_type="draft",
                entity_id=draft.id,
                project_key=draft.project_key,
                revision_id=rev.id,
                outcome="failure",
                metadata={"error_code": exc.code, "http_status": exc.http_status},
            )
        db.commit()
        db.refresh(attempt)
        return attempt

    attempt.result_class = "POSTED"
    attempt.http_status = 201
    attempt.jira_comment_id = comment.comment_id
    attempt.completed_at = datetime.now(UTC)
    assert_draft_transition(draft.status, DraftState.POSTED.value)
    draft.status = DraftState.POSTED.value
    draft.posted_comment_id = comment.comment_id
    draft.posted_comment_url = comment.self_url
    draft.posted_at = datetime.now(UTC)
    record_audit_event(
        db,
        tenant_id=draft.tenant_id,
        actor_user_id=actor_user_id,
        actor_type="user" if actor_user_id else "system_worker",
        action="POST_SUCCEEDED",
        entity_type="draft",
        entity_id=draft.id,
        project_key=draft.project_key,
        revision_id=rev.id,
        metadata={"jira_comment_id": comment.comment_id, "jira_issue_key": draft.jira_issue_key},
    )
    db.commit()
    db.refresh(attempt)
    return attempt


def reconcile_uncertain_post(
    db: Session,
    *,
    draft_id: str,
    adapter: JiraAdapter,
    actor_user_id: str | None = None,
    page_size: int = 50,
) -> dict[str, str | int | None]:
    """Paginate through ALL Jira comments to reconcile POST_UNCERTAIN safely (no blind retry)."""
    draft = _lock_draft(db, draft_id)
    if draft.status != DraftState.POST_UNCERTAIN.value or not draft.jira_issue_key or not draft.current_revision_id:
        raise AppError(
            code="NOT_RECONCILABLE",
            message=f"Only POST_UNCERTAIN drafts can be reconciled (current: {draft.status}).",
            status_code=status.HTTP_409_CONFLICT,
        )
    rev = db.get(DraftRevision, draft.current_revision_id)
    if rev is None:
        raise AppError(code="REVISION_NOT_FOUND", message="Revision not found.", status_code=status.HTTP_404_NOT_FOUND)

    marker = f"ref:{draft.id}:r{rev.revision_number}"
    matches: list[tuple[str, str | None]] = []
    start_at = 0
    pages_checked = 0
    while True:
        page = adapter.list_comments_page(draft.jira_issue_key, start_at=start_at, max_results=page_size)
        pages_checked += 1
        for comment in page.comments:
            prop = comment.properties.get("talk_to_ticket")
            prop_match = (
                isinstance(prop, dict)
                and prop.get("draft_id") == draft.id
                and prop.get("content_hash") == rev.content_hash
            )
            text_match = marker in comment.body_text
            if prop_match or text_match:
                matches.append((comment.comment_id, comment.self_url))
        start_at += len(page.comments)
        if not page.comments or start_at >= page.total:
            break

    if len(matches) == 1:
        cid, curl = matches[0]
        assert_draft_transition(draft.status, DraftState.POSTED.value)
        draft.status = DraftState.POSTED.value
        draft.posted_comment_id = cid
        draft.posted_comment_url = curl
        draft.posted_at = datetime.now(UTC)
        outcome = "linked_posted"
    elif len(matches) > 1:
        assert_draft_transition(draft.status, DraftState.MANUAL_REVIEW.value)
        draft.status = DraftState.MANUAL_REVIEW.value
        outcome = "multiple_matches_escalated"
    else:
        assert_draft_transition(draft.status, DraftState.MANUAL_REVIEW.value)
        draft.status = DraftState.MANUAL_REVIEW.value
        outcome = "no_match_manual_decision_required"

    record_audit_event(
        db,
        tenant_id=draft.tenant_id,
        actor_user_id=actor_user_id,
        action="RECONCILIATION_COMPLETED",
        entity_type="draft",
        entity_id=draft.id,
        project_key=draft.project_key,
        revision_id=rev.id,
        metadata={"outcome": outcome, "match_count": len(matches), "pages_checked": pages_checked},
    )
    db.commit()
    return {
        "draft_id": draft.id,
        "status": draft.status,
        "outcome": outcome,
        "match_count": len(matches),
        "pages_checked": pages_checked,
        "jira_comment_id": draft.posted_comment_id,
    }
