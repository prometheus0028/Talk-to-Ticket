"""API routers for processing runs, extracted items, drafts, approvals, posting, triage, audit & dashboard."""

from __future__ import annotations

import re
import secrets
from datetime import UTC, date
from typing import Any

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, get_current_user, require_csrf
from app.api.jira import build_adapter_for_connection, resolve_assignable_users
from app.core.config import Settings, get_settings
from app.core.crypto import hash_canonical, sha256_hex
from app.core.errors import AppError
from app.core.policy import (
    ADMIN_ROLES,
    AUDIT_READ_ROLES,
    TRIAGE_ROLES,
    ensure_project_access,
    ensure_role,
    ensure_same_tenant,
    get_authorized_project_keys,
)
from app.core.rate_limit import rate_limit_dependency
from app.core.security import hash_password
from app.db.base import get_db
from app.db.models import (
    Approval,
    AuditEvent,
    Draft,
    DraftRevision,
    DraftState,
    ExtractedItem,
    IssueCandidate,
    JiraConnection,
    JiraIssueSnapshot,
    Meeting,
    MeetingSpeakerMap,
    ProcessingRun,
    ProjectAccess,
    RunState,
    SpeakerAlias,
    Transcript,
    User,
    UserRole,
    assert_draft_transition,
)
from app.integrations.jira.base import JiraAdapter, JiraAdapterError
from app.integrations.jira.mock_adapter import get_shared_mock_adapter
from app.schemas.workflow import (
    AliasCreateRequest,
    AliasResponse,
    AssignReviewerRequest,
    AuditEventResponse,
    CreateIssueResponse,
    DashboardSummaryResponse,
    DirectoryUserResponse,
    DraftApproveRequest,
    DraftCreateIssueRequest,
    DraftDetailsUpdateRequest,
    DraftEditRequest,
    DraftPostRequest,
    DraftRejectRequest,
    DraftResponse,
    DraftRevisionResponse,
    ExtractedItemResponse,
    IssueCandidateResponse,
    JiraMemberSyncResponse,
    PostAttemptResponse,
    ProcessingRunResponse,
    RetentionJobResponse,
    SelectIssueRequest,
)
from app.services.adf_builder import build_adf_comment, compute_revision_content_hash
from app.services.audit_service import record_audit_event
from app.services.event_bus import event_bus
from app.services.jql_builder import validate_issue_key, validate_project_key
from app.services.notifications import NotificationEvent, send_notification
from app.services.pipeline_service import execute_processing_run
from app.services.posting_service import (
    _extract_valid_iso_date,
    approve_draft_revision,
    edit_draft_revision,
    post_approved_draft,
    reconcile_uncertain_post,
)
from app.services.rate_limiter import record_provider_usage
from app.services.retention_service import purge_meeting_content
from app.workers.queue import enqueue_job

router = APIRouter(tags=["workflow"])


def _item_to_response(db: Session, item: ExtractedItem) -> ExtractedItemResponse:
    cands = db.scalars(
        select(IssueCandidate)
        .where(IssueCandidate.item_id == item.id)
        .order_by(IssueCandidate.rank.asc())
    ).all()
    return ExtractedItemResponse(
        id=item.id,
        meeting_id=item.meeting_id,
        run_id=item.run_id,
        kind=item.kind,
        source_text=item.source_text,
        speaker_label=item.speaker_label,
        source_ref=dict(item.source_ref_json or {}),
        explicit_issue_keys=list(item.explicit_issue_keys or []),
        explicit_owner_mentions=list(item.explicit_owner_mentions or []),
        explicit_due_date_text=item.explicit_due_date_text,
        commitment_type=item.commitment_type,
        uncertainty_flags=list(item.uncertainty_flags or []),
        model_reasoning_summary=item.model_reasoning_summary,
        evidence_valid=item.evidence_valid,
        selected_issue_key=item.selected_issue_key,
        match_decision=item.match_decision,
        confidence_band=item.confidence_band,
        resolved_owner_user_id=item.resolved_owner_user_id,
        owner_resolution_reason=item.owner_resolution_reason,
        candidates=[
            IssueCandidateResponse(
                id=c.id,
                issue_key=c.issue_key,
                project_key=c.project_key,
                summary=c.summary,
                status_name=c.status_name,
                assignee_display_name=c.assignee_display_name,
                score=c.score,
                rank=c.rank,
                signals=list(c.signals or []),
                explanation=c.explanation,
            )
            for c in cands
        ],
    )


def _rev_to_response(rev: DraftRevision) -> DraftRevisionResponse:
    return DraftRevisionResponse(
        id=rev.id,
        draft_id=rev.draft_id,
        revision_number=rev.revision_number,
        jira_issue_key=rev.jira_issue_key,
        body_text=rev.body_text,
        adf_json=dict(rev.adf_json or {}),
        content_hash=rev.content_hash,
        author_user_id=rev.author_user_id,
        edit_note=rev.edit_note,
        created_at=rev.created_at,
    )


def _build_item_response(item: ExtractedItem, cands: list[IssueCandidate]) -> ExtractedItemResponse:
    return ExtractedItemResponse(
        id=item.id,
        meeting_id=item.meeting_id,
        run_id=item.run_id,
        kind=item.kind,
        source_text=item.source_text,
        speaker_label=item.speaker_label,
        source_ref=dict(item.source_ref_json or {}),
        explicit_issue_keys=list(item.explicit_issue_keys or []),
        explicit_owner_mentions=list(item.explicit_owner_mentions or []),
        explicit_due_date_text=item.explicit_due_date_text,
        commitment_type=item.commitment_type,
        uncertainty_flags=list(item.uncertainty_flags or []),
        model_reasoning_summary=item.model_reasoning_summary,
        evidence_valid=item.evidence_valid,
        selected_issue_key=item.selected_issue_key,
        match_decision=item.match_decision,
        confidence_band=item.confidence_band,
        resolved_owner_user_id=item.resolved_owner_user_id,
        owner_resolution_reason=item.owner_resolution_reason,
        candidates=[
            IssueCandidateResponse(
                id=c.id,
                issue_key=c.issue_key,
                project_key=c.project_key,
                summary=c.summary,
                status_name=c.status_name,
                assignee_display_name=c.assignee_display_name,
                score=c.score,
                rank=c.rank,
                signals=list(c.signals or []),
                explanation=c.explanation,
            )
            for c in cands
        ],
    )


def _batch_draft_responses(db: Session, drafts: list[Draft]) -> list[DraftResponse]:
    """Build DraftResponse objects with constant query count (eliminates N+1 lookups)."""
    if not drafts:
        return []
    meeting_ids = {d.meeting_id for d in drafts if d.meeting_id}
    user_ids = {uid for d in drafts for uid in (d.work_owner_user_id, d.reviewer_user_id) if uid}
    rev_ids = {d.current_revision_id for d in drafts if d.current_revision_id}
    item_ids = {d.item_id for d in drafts if d.item_id}
    tenant_ids = {d.tenant_id for d in drafts}
    issue_keys = {d.jira_issue_key for d in drafts if d.jira_issue_key}

    meetings_by_id = (
        {m.id: m for m in db.scalars(select(Meeting).where(Meeting.id.in_(meeting_ids))).all()}
        if meeting_ids
        else {}
    )
    users_by_id = (
        {u.id: u for u in db.scalars(select(User).where(User.id.in_(user_ids))).all()}
        if user_ids
        else {}
    )
    revs_by_id = (
        {r.id: r for r in db.scalars(select(DraftRevision).where(DraftRevision.id.in_(rev_ids))).all()}
        if rev_ids
        else {}
    )
    items_by_id = (
        {it.id: it for it in db.scalars(select(ExtractedItem).where(ExtractedItem.id.in_(item_ids))).all()}
        if item_ids
        else {}
    )
    cands_by_item: dict[str, list[IssueCandidate]] = {}
    if item_ids:
        for cand in db.scalars(
            select(IssueCandidate)
            .where(IssueCandidate.item_id.in_(item_ids))
            .order_by(IssueCandidate.rank.asc())
        ).all():
            cands_by_item.setdefault(cand.item_id, []).append(cand)

    snaps_by_key: dict[tuple[str, str, str], JiraIssueSnapshot] = {}
    if issue_keys:
        for snap in db.scalars(
            select(JiraIssueSnapshot).where(
                JiraIssueSnapshot.tenant_id.in_(tenant_ids),
                JiraIssueSnapshot.issue_key.in_(issue_keys),
            )
        ).all():
            snaps_by_key[(snap.tenant_id, snap.project_key, snap.issue_key)] = snap

    responses: list[DraftResponse] = []
    for draft in drafts:
        meeting = meetings_by_id.get(draft.meeting_id)
        owner = users_by_id.get(draft.work_owner_user_id) if draft.work_owner_user_id else None
        reviewer = users_by_id.get(draft.reviewer_user_id) if draft.reviewer_user_id else None
        rev = revs_by_id.get(draft.current_revision_id) if draft.current_revision_id else None
        item = items_by_id.get(draft.item_id) if draft.item_id else None
        remote_deleted = False
        remote_updated_after = False
        remote_status: str | None = None
        remote_assignee: str | None = None
        if draft.jira_issue_key:
            snap_match = snaps_by_key.get((draft.tenant_id, draft.project_key, draft.jira_issue_key))
            if snap_match is not None:
                remote_deleted = bool(snap_match.is_deleted_remote)
                remote_status = snap_match.status_name
                remote_assignee = snap_match.assignee_display_name
                if snap_match.remote_updated_at is not None and draft.created_at is not None:
                    rem = snap_match.remote_updated_at
                    cre = draft.created_at
                    if rem.tzinfo is None:
                        rem = rem.replace(tzinfo=UTC)
                    if cre.tzinfo is None:
                        cre = cre.replace(tzinfo=UTC)
                    remote_updated_after = rem > cre
        responses.append(
            DraftResponse(
                id=draft.id,
                meeting_id=draft.meeting_id,
                meeting_title=meeting.title if meeting else None,
                item_id=draft.item_id,
                project_key=draft.project_key,
                jira_issue_key=draft.jira_issue_key,
                work_owner_user_id=draft.work_owner_user_id,
                work_owner_name=owner.display_name if owner else None,
                work_owner_reason=draft.work_owner_reason,
                jira_assignee_display_name=draft.jira_assignee_display_name,
                resolved_due_date=(
                    _extract_valid_iso_date(item.explicit_due_date_text if item else None)
                    or _extract_valid_iso_date(rev.body_text if rev else None)
                ),
                reviewer_user_id=draft.reviewer_user_id,
                reviewer_name=reviewer.display_name if reviewer else None,
                reviewer_reason=draft.reviewer_reason,
                status=draft.status,
                current_revision_id=draft.current_revision_id,
                blocking_flags=list(draft.blocking_flags or []),
                posted_comment_id=draft.posted_comment_id,
                posted_comment_url=draft.posted_comment_url,
                posted_at=draft.posted_at,
                purged_at=draft.purged_at,
                remote_issue_deleted=remote_deleted,
                remote_updated_after_draft=remote_updated_after,
                remote_issue_status=remote_status,
                remote_issue_assignee=remote_assignee,
                current_revision=_rev_to_response(rev) if rev is not None else None,
                evidence_item=(
                    _build_item_response(item, cands_by_item.get(item.id, [])) if item is not None else None
                ),
                updated_at=draft.updated_at,
            )
        )
    return responses


def _draft_to_response(db: Session, draft: Draft) -> DraftResponse:
    return _batch_draft_responses(db, [draft])[0]


def _resolve_adapter_for_posting(
    db: Session,
    *,
    user: User,
    connection_id: str | None,
    settings: Settings,
) -> JiraAdapter:
    if connection_id:
        conn = db.get(JiraConnection, connection_id)
        if conn is None or conn.tenant_id != user.tenant_id:
            raise AppError(
                code="CONNECTION_NOT_FOUND",
                message="Jira connection not found.",
                status_code=status.HTTP_404_NOT_FOUND,
            )
        if conn.mode == "oauth_3lo" and conn.scope != "workspace" and conn.user_id != user.id:
            raise AppError(
                code="CONNECTION_ACCESS_DENIED",
                message="You cannot use another user's personal Jira connection.",
                status_code=status.HTTP_403_FORBIDDEN,
            )
        return build_adapter_for_connection(db, conn, settings)
    conns = db.scalars(
        select(JiraConnection)
        .where(JiraConnection.tenant_id == user.tenant_id, JiraConnection.state == "CONNECTED")
        .order_by(JiraConnection.created_at.desc())
    ).all()
    conn = next(
        (c for c in conns if c.mode != "oauth_3lo" or c.scope == "workspace" or c.user_id == user.id),
        None,
    )
    if conn is not None:
        return build_adapter_for_connection(db, conn, settings)
    if settings.is_mock_jira:
        return get_shared_mock_adapter()
    raise AppError(
        code="JIRA_NOT_CONNECTED",
        message="Connect a Jira site before posting or reconciling comments.",
        status_code=status.HTTP_400_BAD_REQUEST,
    )


# ---------------------------------------------------------------------------
# Processing runs & meeting items
# ---------------------------------------------------------------------------


@router.post(
    "/meetings/{meeting_id}/process",
    response_model=ProcessingRunResponse,
    status_code=status.HTTP_201_CREATED,
)
def process_meeting(
    meeting_id: str,
    async_job: bool = Query(default=False),
    _rl: None = Depends(rate_limit_dependency("meeting_process", limit=15, window_seconds=60)),
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> ProcessingRunResponse:
    meeting = db.get(Meeting, meeting_id)
    if meeting is None:
        raise AppError(code="MEETING_NOT_FOUND", message="Meeting not found.", status_code=status.HTTP_404_NOT_FOUND)
    ensure_same_tenant(auth.user, meeting.tenant_id)
    ensure_project_access(db, auth.user, meeting.project_key)
    tr = db.scalar(select(Transcript).where(Transcript.meeting_id == meeting.id))
    if tr is None or not tr.normalized_text.strip():
        raise AppError(
            code="EMPTY_TRANSCRIPT",
            message="Upload/parse a MoM or paste a transcript before running extraction.",
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    sp_rows = db.scalars(
        select(MeetingSpeakerMap)
        .where(MeetingSpeakerMap.meeting_id == meeting.id)
        .order_by(MeetingSpeakerMap.speaker_label.asc())
    ).all()
    speaker_snapshot = [
        {"label": s.speaker_label, "uid": s.resolved_user_id, "confirmed": s.confirmed}
        for s in sp_rows
    ]
    llm_info = settings.effective_llm_endpoint_info()
    run_fp = hash_canonical(
        {
            "meeting_id": meeting.id,
            "text_hash": sha256_hex(tr.normalized_text.strip()),
            "speakers": speaker_snapshot,
            "llm_provider": settings.llm_provider,
            "llm_model": str(llm_info.get("model", "")),
            "pipeline_version": "1.0",
            "prompt_version": "1.0",
        }
    )
    existing_run = db.scalar(
        select(ProcessingRun).where(
            ProcessingRun.meeting_id == meeting.id,
            ProcessingRun.run_fingerprint == run_fp,
        )
    )
    if existing_run is not None:
        if existing_run.state == RunState.COMPLETED.value:
            raise AppError(
                code="DUPLICATE_RUN_BLOCKED",
                message="Extraction has already completed for this exact transcript and speaker mapping.",
                status_code=status.HTTP_409_CONFLICT,
                next_action="Edit the transcript or update speaker mappings before running extraction again.",
            )
        if existing_run.state in (
            RunState.QUEUED.value,
            RunState.PARSING.value,
            RunState.TRANSCRIBING.value,
            RunState.EXTRACTING.value,
            RunState.MATCHING.value,
            RunState.RESOLVING.value,
            RunState.DRAFTING.value,
        ):
            raise AppError(
                code="RUN_ALREADY_IN_PROGRESS",
                message="Extraction is already running for this meeting.",
                status_code=status.HTTP_409_CONFLICT,
            )
        existing_run.state = RunState.QUEUED.value
        existing_run.current_step = "SOURCE"
        existing_run.error_code = None
        existing_run.error_message = None
        existing_run.warnings = []
        run = existing_run
        db.flush()
    else:
        run = ProcessingRun(
            tenant_id=meeting.tenant_id,
            meeting_id=meeting.id,
            run_fingerprint=run_fp,
            llm_provider=settings.llm_provider,
            state=RunState.QUEUED.value,
            current_step="SOURCE",
        )
        db.add(run)
        db.flush()

    if async_job or settings.worker_mode == "queue_worker":
        enqueue_job(
            db,
            tenant_id=meeting.tenant_id,
            job_type="pipeline_run",
            entity_id=run.id,
        )
        record_audit_event(
            db,
            tenant_id=meeting.tenant_id,
            actor_user_id=auth.user.id,
            action="PROCESSING_RUN_QUEUED",
            entity_type="processing_run",
            entity_id=run.id,
            project_key=meeting.project_key,
            metadata={"worker_mode": settings.worker_mode, "async_job": async_job},
        )
        db.commit()
        db.refresh(run)
    else:
        auth_keys = get_authorized_project_keys(db, auth.user)
        execute_processing_run(
            db,
            run=run,
            meeting=meeting,
            authorized_project_keys=auth_keys,
            settings=settings,
            actor_user_id=auth.user.id,
        )
    event_bus.publish(
        tenant_id=auth.user.tenant_id,
        event_type="meeting.run_status",
        entity_id=run.id,
        project_key=meeting.project_key,
    )
    return ProcessingRunResponse(
        id=run.id,
        meeting_id=run.meeting_id,
        state=run.state,
        current_step=run.current_step,
        llm_provider=run.llm_provider,
        warnings=list(run.warnings or []),
        error_code=run.error_code,
        error_message=run.error_message,
        started_at=run.started_at,
        completed_at=run.completed_at,
        created_at=run.created_at,
    )


@router.get("/meetings/{meeting_id}/runs/{run_id}", response_model=ProcessingRunResponse)
def get_run_status(
    meeting_id: str,
    run_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ProcessingRunResponse:
    run = db.get(ProcessingRun, run_id)
    if run is None or run.meeting_id != meeting_id:
        raise AppError(code="RUN_NOT_FOUND", message="Processing run not found.", status_code=status.HTTP_404_NOT_FOUND)
    ensure_same_tenant(user, run.tenant_id)
    meeting = db.get(Meeting, meeting_id)
    if meeting is not None:
        ensure_project_access(db, user, meeting.project_key)
    return ProcessingRunResponse(
        id=run.id,
        meeting_id=run.meeting_id,
        state=run.state,
        current_step=run.current_step,
        llm_provider=run.llm_provider,
        warnings=list(run.warnings or []),
        error_code=run.error_code,
        error_message=run.error_message,
        started_at=run.started_at,
        completed_at=run.completed_at,
        created_at=run.created_at,
    )


@router.get("/meetings/{meeting_id}/items", response_model=list[ExtractedItemResponse])
def list_meeting_items(
    meeting_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[ExtractedItemResponse]:
    meeting = db.get(Meeting, meeting_id)
    if meeting is None:
        raise AppError(code="MEETING_NOT_FOUND", message="Meeting not found.", status_code=status.HTTP_404_NOT_FOUND)
    ensure_same_tenant(user, meeting.tenant_id)
    ensure_project_access(db, user, meeting.project_key)
    items = db.scalars(
        select(ExtractedItem)
        .where(ExtractedItem.meeting_id == meeting.id)
        .order_by(ExtractedItem.created_at.asc())
    ).all()
    return [_item_to_response(db, it) for it in items]


@router.post("/meetings/{meeting_id}/purge", response_model=RetentionJobResponse)
def purge_meeting(
    meeting_id: str,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> RetentionJobResponse:
    ensure_role(auth.user, TRIAGE_ROLES)
    meeting = db.get(Meeting, meeting_id)
    if meeting is None:
        raise AppError(code="MEETING_NOT_FOUND", message="Meeting not found.", status_code=status.HTTP_404_NOT_FOUND)
    ensure_same_tenant(auth.user, meeting.tenant_id)
    ensure_project_access(db, auth.user, meeting.project_key)
    job = purge_meeting_content(db, meeting=meeting, requested_by_user_id=auth.user.id, settings=settings)
    return RetentionJobResponse(
        id=job.id,
        scope=job.scope,
        target_id=job.target_id,
        status=job.status,
        items_purged=job.items_purged,
        items_skipped_legal_hold=job.items_skipped_legal_hold,
        created_at=job.created_at,
        completed_at=job.completed_at,
    )


@router.put("/items/{item_id}/issue", response_model=DraftResponse)
def select_item_issue(
    item_id: str,
    payload: SelectIssueRequest,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> DraftResponse:
    item = db.get(ExtractedItem, item_id)
    if item is None:
        raise AppError(
            code="ITEM_NOT_FOUND", message="Extracted item not found.", status_code=status.HTTP_404_NOT_FOUND
        )
    ensure_same_tenant(auth.user, item.tenant_id)
    try:
        issue_key = validate_issue_key(payload.issue_key)
    except ValueError as exc:
        raise AppError(code="INVALID_ISSUE_KEY", message=str(exc), status_code=status.HTTP_400_BAD_REQUEST) from exc
    proj_key = issue_key.split("-", 1)[0]
    ensure_project_access(db, auth.user, proj_key)

    item.selected_issue_key = issue_key
    item.match_decision = "match"
    draft = db.scalar(select(Draft).where(Draft.item_id == item.id))
    if draft is None:
        raise AppError(code="DRAFT_NOT_FOUND", message="Linked draft not found.", status_code=status.HTTP_404_NOT_FOUND)
    # Enforce access on BOTH the original draft project and the new target project.
    ensure_project_access(db, auth.user, draft.project_key)
    if draft.status in (DraftState.POSTED.value, DraftState.POSTING.value, DraftState.CONTENT_PURGED.value):
        raise AppError(
            code="DRAFT_IMMUTABLE_STATE",
            message=f"Draft in state {draft.status} cannot change target Jira issue.",
            status_code=status.HTTP_409_CONFLICT,
        )
    draft.jira_issue_key = issue_key
    draft.project_key = proj_key
    snap = db.scalar(
        select(JiraIssueSnapshot).where(
            JiraIssueSnapshot.tenant_id == auth.user.tenant_id,
            JiraIssueSnapshot.issue_key == issue_key,
        )
    )
    if snap is not None:
        draft.jira_assignee_display_name = snap.assignee_display_name
    issue_flags_to_clear = {"conflicting_issue_keys", "issue_not_found", "low_match_signal"}
    item.uncertainty_flags = [f for f in (item.uncertainty_flags or []) if f not in issue_flags_to_clear]
    draft.blocking_flags = [f for f in (draft.blocking_flags or []) if f not in issue_flags_to_clear]
    if draft.status in (DraftState.NEEDS_ISSUE.value, DraftState.APPROVED.value):
        assert_draft_transition(draft.status, DraftState.PENDING_REVIEW.value)
        draft.status = DraftState.PENDING_REVIEW.value

    if draft.current_revision_id:
        old_rev = db.get(DraftRevision, draft.current_revision_id)
        if old_rev is not None:
            new_num = old_rev.revision_number + 1
            owner = db.get(User, draft.work_owner_user_id) if draft.work_owner_user_id else None
            adf = build_adf_comment(
                kind=item.kind,
                body_text=old_rev.body_text,
                draft_id=draft.id,
                revision_number=new_num,
                work_owner_label=owner.display_name if owner else None,
            )
            chash = compute_revision_content_hash(
                jira_issue_key=issue_key,
                body_text=old_rev.body_text,
                adf_json=adf,
            )
            new_rev = DraftRevision(
                tenant_id=draft.tenant_id,
                draft_id=draft.id,
                revision_number=new_num,
                jira_issue_key=issue_key,
                body_text=old_rev.body_text,
                adf_json=adf,
                content_hash=chash,
                author_user_id=auth.user.id,
                edit_note=f"Target Jira issue manually selected: {issue_key}",
            )
            db.add(new_rev)
            db.flush()
            draft.current_revision_id = new_rev.id

    record_audit_event(
        db,
        tenant_id=draft.tenant_id,
        actor_user_id=auth.user.id,
        action="ISSUE_SELECTED",
        entity_type="draft",
        entity_id=draft.id,
        project_key=proj_key,
        metadata={"issue_key": issue_key},
    )
    db.commit()
    db.refresh(draft)
    return _draft_to_response(db, draft)


# ---------------------------------------------------------------------------
# Drafts, revisions, approval, posting & reconciliation
# ---------------------------------------------------------------------------


@router.get("/drafts", response_model=list[DraftResponse])
def list_drafts(
    status_filter: str | None = Query(default=None, alias="status"),
    project_key: str | None = Query(default=None),
    meeting_id: str | None = Query(default=None),
    assigned_to_me: bool = Query(default=False),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[DraftResponse]:
    authorized = get_authorized_project_keys(db, user)
    if not authorized:
        return []
    stmt = select(Draft).where(Draft.tenant_id == user.tenant_id, Draft.project_key.in_(sorted(authorized)))
    if status_filter:
        stmt = stmt.where(Draft.status == status_filter.upper())
    if project_key:
        norm = project_key.strip().upper()
        if norm not in authorized:
            raise AppError(
                code="PROJECT_ACCESS_DENIED",
                message=f"Access denied to project {norm}.",
                status_code=status.HTTP_403_FORBIDDEN,
            )
        stmt = stmt.where(Draft.project_key == norm)
    if meeting_id:
        stmt = stmt.where(Draft.meeting_id == meeting_id)
    if assigned_to_me:
        stmt = stmt.where(Draft.reviewer_user_id == user.id)
    rows = db.scalars(stmt.order_by(Draft.updated_at.desc()).offset(offset).limit(limit)).all()
    return _batch_draft_responses(db, list(rows))


@router.get("/triage", response_model=list[DraftResponse])
def list_triage_queue(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[DraftResponse]:
    authorized = get_authorized_project_keys(db, user)
    if not authorized:
        return []
    rows = db.scalars(
        select(Draft)
        .where(
            Draft.tenant_id == user.tenant_id,
            Draft.project_key.in_(sorted(authorized)),
            Draft.status.in_(
                [
                    DraftState.NEEDS_ISSUE.value,
                    DraftState.POST_FAILED.value,
                    DraftState.POST_UNCERTAIN.value,
                    DraftState.MANUAL_REVIEW.value,
                ]
            ),
        )
        .order_by(Draft.updated_at.desc())
    ).all()
    return _batch_draft_responses(db, list(rows))


@router.get("/drafts/{draft_id}", response_model=DraftResponse)
def get_draft(
    draft_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> DraftResponse:
    draft = db.get(Draft, draft_id)
    if draft is None:
        raise AppError(code="DRAFT_NOT_FOUND", message="Draft not found.", status_code=status.HTTP_404_NOT_FOUND)
    ensure_same_tenant(user, draft.tenant_id)
    ensure_project_access(db, user, draft.project_key)
    return _draft_to_response(db, draft)


@router.get("/drafts/{draft_id}/revisions", response_model=list[DraftRevisionResponse])
def list_draft_revisions(
    draft_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[DraftRevisionResponse]:
    draft = db.get(Draft, draft_id)
    if draft is None:
        raise AppError(code="DRAFT_NOT_FOUND", message="Draft not found.", status_code=status.HTTP_404_NOT_FOUND)
    ensure_same_tenant(user, draft.tenant_id)
    ensure_project_access(db, user, draft.project_key)
    revs = db.scalars(
        select(DraftRevision)
        .where(DraftRevision.draft_id == draft.id)
        .order_by(DraftRevision.revision_number.desc())
    ).all()
    return [_rev_to_response(r) for r in revs]


@router.patch("/drafts/{draft_id}", response_model=DraftResponse)
def patch_draft(
    draft_id: str,
    payload: DraftEditRequest,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> DraftResponse:
    edit_draft_revision(
        db,
        draft_id=draft_id,
        actor=auth.user,
        expected_revision_id=payload.expected_revision_id,
        body_text=payload.body_text,
        edit_note=payload.edit_note,
    )
    draft = db.get(Draft, draft_id)
    if draft is None:
        raise AppError(code="DRAFT_NOT_FOUND", message="Draft not found.", status_code=status.HTTP_404_NOT_FOUND)
    return _draft_to_response(db, draft)


@router.put("/drafts/{draft_id}/reviewer", response_model=DraftResponse)
def assign_reviewer(
    draft_id: str,
    payload: AssignReviewerRequest,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> DraftResponse:
    ensure_role(auth.user, TRIAGE_ROLES)
    draft = db.get(Draft, draft_id)
    if draft is None:
        raise AppError(code="DRAFT_NOT_FOUND", message="Draft not found.", status_code=status.HTTP_404_NOT_FOUND)
    ensure_same_tenant(auth.user, draft.tenant_id)
    ensure_project_access(db, auth.user, draft.project_key)
    reviewer = db.get(User, payload.reviewer_user_id)
    if reviewer is None or reviewer.tenant_id != auth.user.tenant_id:
        raise AppError(code="INVALID_REVIEWER", message="Reviewer not found in workspace.", status_code=400)
    ensure_project_access(db, reviewer, draft.project_key, require_approve=True)
    draft.reviewer_user_id = reviewer.id
    draft.reviewer_reason = f"Manually assigned by {auth.user.display_name}."
    draft.blocking_flags = [f for f in (draft.blocking_flags or []) if f != "reviewer_unresolved"]
    record_audit_event(
        db,
        tenant_id=draft.tenant_id,
        actor_user_id=auth.user.id,
        action="REVIEWER_ASSIGNED",
        entity_type="draft",
        entity_id=draft.id,
        project_key=draft.project_key,
        metadata={"reviewer_user_id": reviewer.id},
    )
    db.commit()
    db.refresh(draft)
    return _draft_to_response(db, draft)


@router.post("/drafts/{draft_id}/approve", response_model=DraftResponse)
def approve_draft(
    draft_id: str,
    payload: DraftApproveRequest,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> DraftResponse:
    approve_draft_revision(
        db,
        draft_id=draft_id,
        actor=auth.user,
        revision_id=payload.revision_id,
        content_hash=payload.content_hash,
        active_review_seconds=payload.active_review_seconds,
    )
    draft = db.get(Draft, draft_id)
    if draft is None:
        raise AppError(code="DRAFT_NOT_FOUND", message="Draft not found.", status_code=status.HTTP_404_NOT_FOUND)
    return _draft_to_response(db, draft)


@router.post("/drafts/{draft_id}/reject", response_model=DraftResponse)
def reject_draft(
    draft_id: str,
    payload: DraftRejectRequest,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> DraftResponse:
    draft = db.get(Draft, draft_id)
    if draft is None:
        raise AppError(code="DRAFT_NOT_FOUND", message="Draft not found.", status_code=status.HTTP_404_NOT_FOUND)
    ensure_same_tenant(auth.user, draft.tenant_id)
    ensure_project_access(db, auth.user, draft.project_key)
    try:
        assert_draft_transition(draft.status, DraftState.REJECTED.value)
    except ValueError as exc:
        raise AppError(code="INVALID_DRAFT_STATE", message=str(exc), status_code=status.HTTP_409_CONFLICT) from exc
    draft.status = DraftState.REJECTED.value
    if draft.current_revision_id:
        rev = db.get(DraftRevision, draft.current_revision_id)
        if rev is not None:
            db.add(
                Approval(
                    tenant_id=draft.tenant_id,
                    draft_id=draft.id,
                    revision_id=rev.id,
                    content_hash=rev.content_hash,
                    approver_user_id=auth.user.id,
                    decision="REJECTED",
                    reason=payload.reason[:500],
                )
            )
    record_audit_event(
        db,
        tenant_id=draft.tenant_id,
        actor_user_id=auth.user.id,
        action="DRAFT_REJECTED",
        entity_type="draft",
        entity_id=draft.id,
        project_key=draft.project_key,
        revision_id=draft.current_revision_id,
        metadata={"reason_provided": bool(payload.reason.strip())},
    )
    db.commit()
    db.refresh(draft)
    return _draft_to_response(db, draft)


@router.post("/drafts/{draft_id}/withdraw-approval", response_model=DraftResponse)
def withdraw_approval(
    draft_id: str,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> DraftResponse:
    draft = db.get(Draft, draft_id)
    if draft is None:
        raise AppError(code="DRAFT_NOT_FOUND", message="Draft not found.", status_code=status.HTTP_404_NOT_FOUND)
    ensure_same_tenant(auth.user, draft.tenant_id)
    ensure_project_access(db, auth.user, draft.project_key, require_approve=True)
    try:
        assert_draft_transition(draft.status, DraftState.WITHDRAWN.value)
    except ValueError as exc:
        raise AppError(code="INVALID_DRAFT_STATE", message=str(exc), status_code=status.HTTP_409_CONFLICT) from exc
    draft.status = DraftState.WITHDRAWN.value
    record_audit_event(
        db,
        tenant_id=draft.tenant_id,
        actor_user_id=auth.user.id,
        action="APPROVAL_WITHDRAWN",
        entity_type="draft",
        entity_id=draft.id,
        project_key=draft.project_key,
        revision_id=draft.current_revision_id,
    )
    db.commit()
    db.refresh(draft)
    return _draft_to_response(db, draft)


@router.patch("/drafts/{draft_id}/details", response_model=DraftResponse)
def update_draft_details(
    draft_id: str,
    payload: DraftDetailsUpdateRequest,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> DraftResponse:
    """Allow a human reviewer to resolve ambiguity (kind, owner, due date, and flags)."""
    draft = db.get(Draft, draft_id)
    if draft is None:
        raise AppError(code="DRAFT_NOT_FOUND", message="Draft not found.", status_code=status.HTTP_404_NOT_FOUND)
    ensure_same_tenant(auth.user, draft.tenant_id)
    ensure_project_access(db, auth.user, draft.project_key)
    if draft.status in (DraftState.POSTED.value, DraftState.POSTING.value, DraftState.CONTENT_PURGED.value):
        raise AppError(
            code="DRAFT_IMMUTABLE_STATE",
            message=f"Draft in state {draft.status} cannot be updated.",
            status_code=status.HTTP_409_CONFLICT,
        )

    ext_item = db.get(ExtractedItem, draft.item_id) if draft.item_id else None
    flags_to_clear = set(payload.clear_flags)
    safety_flags = {
        "prompt_injection_detected",
        "evidence_not_mappable",
        "conflicting_issue_keys",
        "issue_not_found",
    }
    if flags_to_clear & safety_flags:
        ensure_project_access(db, auth.user, draft.project_key, require_approve=True)
    kind_changed = False
    approval_invalidating_change = False
    notes: list[str] = []

    allowed_kinds = {"progress", "blocker", "next_step", "decision", "risk", "question", "informational"}
    if payload.kind is not None:
        norm_kind = payload.kind.strip().lower()
        if norm_kind not in allowed_kinds:
            raise AppError(
                code="INVALID_KIND",
                message=f"Unsupported statement kind: {payload.kind}",
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        if ext_item is not None:
            if ext_item.kind != norm_kind:
                ext_item.kind = norm_kind
                kind_changed = True
                notes.append(f"kind={norm_kind}")
            elif "kind_uncertain" in (ext_item.uncertainty_flags or []) or "kind_uncertain" in (
                draft.blocking_flags or []
            ):
                notes.append(f"kind_confirmed={norm_kind}")
            flags_to_clear.add("kind_uncertain")

    if payload.clear_work_owner:
        draft.work_owner_user_id = None
        draft.work_owner_reason = f"Owner cleared manually by {auth.user.display_name}."
        if ext_item is not None:
            ext_item.resolved_owner_user_id = None
            ext_item.owner_resolution_reason = draft.work_owner_reason
        approval_invalidating_change = True
        notes.append("owner cleared")
    elif payload.work_owner_user_id is not None and payload.work_owner_user_id.strip():
        owner_user = db.get(User, payload.work_owner_user_id.strip())
        if owner_user is None or owner_user.tenant_id != draft.tenant_id:
            raise AppError(code="INVALID_OWNER", message="Selected owner not found in workspace.", status_code=400)
        if draft.work_owner_user_id != owner_user.id:
            approval_invalidating_change = True
        draft.work_owner_user_id = owner_user.id
        draft.work_owner_reason = f"Manually confirmed by {auth.user.display_name} ({owner_user.display_name})."
        if ext_item is not None:
            ext_item.resolved_owner_user_id = owner_user.id
            ext_item.owner_resolution_reason = draft.work_owner_reason
        flags_to_clear.update({"owner_unresolved", "owner_ambiguous"})
        notes.append(f"owner={owner_user.display_name}")

    if payload.jira_assignee_display_name is not None:
        cleaned_assignee = payload.jira_assignee_display_name.strip()
        if not cleaned_assignee:
            if draft.jira_assignee_display_name is not None:
                approval_invalidating_change = True
            draft.jira_assignee_display_name = None
            notes.append("jira_assignee=cleared")
        else:
            existing_norm = (draft.jira_assignee_display_name or "").strip().lower()
            if cleaned_assignee.lower() == existing_norm and draft.jira_assignee_display_name:
                notes.append(f"jira_assignee={draft.jira_assignee_display_name}")
            else:
                allowed = resolve_assignable_users(
                    db,
                    user=auth.user,
                    project_key=draft.project_key,
                    settings=settings,
                )
                matched = next(
                    (opt for opt in allowed if opt.display_name.strip().lower() == cleaned_assignee.lower()),
                    None,
                )
                if matched is None:
                    raise AppError(
                        code="INVALID_JIRA_ASSIGNEE",
                        message="Selected Jira assignee does not match an active Jira or workspace team member.",
                        status_code=status.HTTP_400_BAD_REQUEST,
                        next_action="Choose a team member from the Jira Assignee dropdown.",
                    )
                draft.jira_assignee_display_name = matched.display_name
                approval_invalidating_change = True
                notes.append(f"jira_assignee={matched.display_name}")

    due_note_iso: str | None = None
    if payload.due_date_iso is not None and payload.due_date_iso.strip():
        candidate_iso = payload.due_date_iso.strip()
        try:
            date.fromisoformat(candidate_iso)
        except ValueError as exc:
            raise AppError(
                code="INVALID_DUE_DATE",
                message="Due date must be a valid calendar date in YYYY-MM-DD format.",
                status_code=status.HTTP_400_BAD_REQUEST,
            ) from exc
        due_note_iso = candidate_iso
        if ext_item is not None:
            ext_item.explicit_due_date_text = due_note_iso
        flags_to_clear.add("deadline_ambiguous")
        notes.append(f"due={due_note_iso}")

    if ext_item is not None and flags_to_clear:
        ext_item.uncertainty_flags = [f for f in (ext_item.uncertainty_flags or []) if f not in flags_to_clear]
    if flags_to_clear:
        draft.blocking_flags = [f for f in (draft.blocking_flags or []) if f not in flags_to_clear]
        notes.append(f"cleared={','.join(sorted(flags_to_clear))}")

    # Rebuild immutable revision if kind or due date changed so ADF preview matches.
    if (kind_changed or due_note_iso) and draft.current_revision_id:
        old_rev = db.get(DraftRevision, draft.current_revision_id)
        if old_rev is not None:
            body_text = old_rev.body_text
            if due_note_iso and due_note_iso not in body_text:
                body_text = f"{body_text.rstrip()} (Due: {due_note_iso})"
            new_num = old_rev.revision_number + 1
            owner = db.get(User, draft.work_owner_user_id) if draft.work_owner_user_id else None
            adf = build_adf_comment(
                kind=ext_item.kind if ext_item else "update",
                body_text=body_text,
                draft_id=draft.id,
                revision_number=new_num,
                work_owner_label=owner.display_name if owner else None,
            )
            chash = compute_revision_content_hash(
                jira_issue_key=draft.jira_issue_key,
                body_text=body_text,
                adf_json=adf,
            )
            new_rev = DraftRevision(
                tenant_id=draft.tenant_id,
                draft_id=draft.id,
                revision_number=new_num,
                jira_issue_key=draft.jira_issue_key,
                body_text=body_text,
                adf_json=adf,
                content_hash=chash,
                author_user_id=auth.user.id,
                edit_note=f"Human resolution: {'; '.join(notes)[:260]}",
            )
            db.add(new_rev)
            db.flush()
            draft.current_revision_id = new_rev.id
            if draft.status == DraftState.APPROVED.value:
                assert_draft_transition(draft.status, DraftState.PENDING_REVIEW.value)
                draft.status = DraftState.PENDING_REVIEW.value
    elif (approval_invalidating_change or flags_to_clear) and draft.status == DraftState.APPROVED.value:
        # Never allow assignee/owner/flag changes to silently bypass prior revision approval.
        assert_draft_transition(draft.status, DraftState.PENDING_REVIEW.value)
        draft.status = DraftState.PENDING_REVIEW.value
        record_audit_event(
            db,
            tenant_id=draft.tenant_id,
            actor_user_id=auth.user.id,
            action="APPROVAL_WITHDRAWN",
            entity_type="draft",
            entity_id=draft.id,
            project_key=draft.project_key,
            revision_id=draft.current_revision_id,
            metadata={"reason": "metadata_modified_after_approval"},
        )

    record_audit_event(
        db,
        tenant_id=draft.tenant_id,
        actor_user_id=auth.user.id,
        action="FLAG_RESOLVED",
        entity_type="draft",
        entity_id=draft.id,
        project_key=draft.project_key,
        revision_id=draft.current_revision_id,
        metadata={"resolved_flags": sorted(flags_to_clear), "changes": notes[:5]},
    )
    db.commit()
    db.refresh(draft)
    return _draft_to_response(db, draft)


@router.post("/drafts/{draft_id}/reopen", response_model=DraftResponse)
def reopen_after_dry_run(
    draft_id: str,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> DraftResponse:
    """Move a DRY_RUN_DONE draft back to APPROVED so the user can proceed to live posting."""
    draft = db.get(Draft, draft_id)
    if draft is None:
        raise AppError(code="DRAFT_NOT_FOUND", message="Draft not found.", status_code=status.HTTP_404_NOT_FOUND)
    ensure_same_tenant(auth.user, draft.tenant_id)
    ensure_project_access(db, auth.user, draft.project_key, require_approve=True)
    if draft.status != DraftState.DRY_RUN_DONE.value:
        raise AppError(
            code="INVALID_DRAFT_STATE",
            message=f"Only DRY_RUN_DONE drafts can be re-opened (current: {draft.status}).",
            status_code=status.HTTP_409_CONFLICT,
        )
    assert_draft_transition(draft.status, DraftState.APPROVED.value)
    draft.status = DraftState.APPROVED.value
    record_audit_event(
        db,
        tenant_id=draft.tenant_id,
        actor_user_id=auth.user.id,
        action="DRAFT_REOPENED_FROM_DRY_RUN",
        entity_type="draft",
        entity_id=draft.id,
        project_key=draft.project_key,
        revision_id=draft.current_revision_id,
    )
    db.commit()
    db.refresh(draft)
    return _draft_to_response(db, draft)


@router.post("/drafts/{draft_id}/create-issue", response_model=CreateIssueResponse, status_code=status.HTTP_201_CREATED)
def create_jira_issue_for_draft(
    draft_id: str,
    payload: DraftCreateIssueRequest,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> CreateIssueResponse:
    """Human-approved creation of a new Jira ticket linked back to this draft."""
    draft = db.get(Draft, draft_id)
    if draft is None:
        raise AppError(code="DRAFT_NOT_FOUND", message="Draft not found.", status_code=status.HTTP_404_NOT_FOUND)
    ensure_same_tenant(auth.user, draft.tenant_id)
    ensure_project_access(db, auth.user, draft.project_key, require_approve=True)
    if draft.status in (DraftState.POSTED.value, DraftState.POSTING.value, DraftState.CONTENT_PURGED.value):
        raise AppError(
            code="DRAFT_IMMUTABLE_STATE",
            message=f"Draft in state {draft.status} cannot create or link a new issue.",
            status_code=status.HTTP_409_CONFLICT,
        )
    try:
        proj_key = validate_project_key(payload.project_key)
    except ValueError as exc:
        raise AppError(code="INVALID_PROJECT_KEY", message=str(exc), status_code=status.HTTP_400_BAD_REQUEST) from exc
    ensure_project_access(db, auth.user, proj_key, require_approve=True)

    due_iso: str | None = None
    if payload.due_date_iso and payload.due_date_iso.strip():
        candidate = payload.due_date_iso.strip()
        try:
            date.fromisoformat(candidate)
        except ValueError as exc:
            raise AppError(
                code="INVALID_DUE_DATE",
                message="Due date must be a valid calendar date in YYYY-MM-DD format.",
                status_code=status.HTTP_400_BAD_REQUEST,
            ) from exc
        due_iso = candidate

    assignee_account_id: str | None = None
    assignee_canonical_name: str | None = None
    if payload.assignee_display_name and payload.assignee_display_name.strip():
        allowed_users = resolve_assignable_users(db, user=auth.user, project_key=proj_key, settings=settings)
        needle = payload.assignee_display_name.strip().lower()
        matched_user = next((u for u in allowed_users if u.display_name.strip().lower() == needle), None)
        if matched_user is None:
            raise AppError(
                code="INVALID_JIRA_ASSIGNEE",
                message="Selected Jira assignee does not match an active Jira or workspace team member.",
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        assignee_canonical_name = matched_user.display_name
        if matched_user.source in ("jira", "mock_jira"):
            assignee_account_id = matched_user.account_id

    ext_item = db.get(ExtractedItem, draft.item_id) if draft.item_id else None
    desc_paragraphs: list[dict[str, Any]] = []
    if payload.description.strip():
        desc_paragraphs.append(
            {
                "type": "paragraph",
                "content": [{"type": "text", "text": payload.description.strip()}],
            }
        )
    if ext_item is not None and ext_item.source_text.strip():
        desc_paragraphs.append(
            {
                "type": "paragraph",
                "content": [
                    {"type": "text", "text": "Meeting evidence: ", "marks": [{"type": "strong"}]},
                    {"type": "text", "text": f"\"{ext_item.source_text.strip()}\""},
                ],
            }
        )
    desc_adf: dict[str, Any] | None = (
        {"type": "doc", "version": 1, "content": desc_paragraphs} if desc_paragraphs else None
    )

    adapter = _resolve_adapter_for_posting(
        db, user=auth.user, connection_id=payload.connection_id, settings=settings
    )
    try:
        created = adapter.create_issue(
            proj_key,
            summary=payload.summary.strip(),
            description_adf=desc_adf,
            issue_type=payload.issue_type.strip() or "Task",
            assignee_account_id=assignee_account_id,
            due_date_iso=due_iso,
        )
    except JiraAdapterError as exc:
        raise AppError(
            code=exc.code,
            message=exc.message,
            status_code=exc.http_status or status.HTTP_502_BAD_GATEWAY,
            retryable=exc.retryable,
            next_action="Verify your Jira project permissions and issue type name, then retry.",
        ) from exc

    draft.jira_issue_key = created.issue_key
    draft.project_key = created.project_key
    if assignee_canonical_name:
        draft.jira_assignee_display_name = assignee_canonical_name
    elif created.assignee_display_name:
        draft.jira_assignee_display_name = created.assignee_display_name

    flags_cleared = {"conflicting_issue_keys", "issue_not_found", "low_match_signal"}
    if ext_item is not None:
        ext_item.selected_issue_key = created.issue_key
        ext_item.match_decision = "match"
        if due_iso:
            ext_item.explicit_due_date_text = due_iso
            flags_cleared.add("deadline_ambiguous")
        ext_item.uncertainty_flags = [f for f in (ext_item.uncertainty_flags or []) if f not in flags_cleared]
    draft.blocking_flags = [f for f in (draft.blocking_flags or []) if f not in flags_cleared]

    if draft.status == DraftState.NEEDS_ISSUE.value:
        assert_draft_transition(draft.status, DraftState.PENDING_REVIEW.value)
        draft.status = DraftState.PENDING_REVIEW.value
    elif draft.status == DraftState.APPROVED.value:
        assert_draft_transition(draft.status, DraftState.PENDING_REVIEW.value)
        draft.status = DraftState.PENDING_REVIEW.value

    if draft.current_revision_id:
        old_rev = db.get(DraftRevision, draft.current_revision_id)
        if old_rev is not None:
            new_num = old_rev.revision_number + 1
            owner = db.get(User, draft.work_owner_user_id) if draft.work_owner_user_id else None
            adf = build_adf_comment(
                kind=ext_item.kind if ext_item else "update",
                body_text=old_rev.body_text,
                draft_id=draft.id,
                revision_number=new_num,
                work_owner_label=owner.display_name if owner else None,
            )
            chash = compute_revision_content_hash(
                jira_issue_key=created.issue_key,
                body_text=old_rev.body_text,
                adf_json=adf,
            )
            new_rev = DraftRevision(
                tenant_id=draft.tenant_id,
                draft_id=draft.id,
                revision_number=new_num,
                jira_issue_key=created.issue_key,
                body_text=old_rev.body_text,
                adf_json=adf,
                content_hash=chash,
                author_user_id=auth.user.id,
                edit_note=f"Created & linked new Jira ticket: {created.issue_key}",
            )
            db.add(new_rev)
            db.flush()
            draft.current_revision_id = new_rev.id

    record_provider_usage(
        db,
        tenant_id=auth.user.tenant_id,
        provider="jira",
    )
    record_audit_event(
        db,
        tenant_id=draft.tenant_id,
        actor_user_id=auth.user.id,
        action="ISSUE_CREATED",
        entity_type="draft",
        entity_id=draft.id,
        project_key=created.project_key,
        revision_id=draft.current_revision_id,
        metadata={
            "jira_issue_key": created.issue_key,
            "issue_type": payload.issue_type.strip() or "Task",
            "mode": adapter.mode,
        },
    )
    db.commit()
    db.refresh(draft)
    return CreateIssueResponse(
        issue_key=created.issue_key,
        project_key=created.project_key,
        summary=created.summary,
        browse_url=created.browse_url,
        is_mock=(adapter.mode == "mock"),
        draft=_draft_to_response(db, draft),
    )


@router.post("/drafts/{draft_id}/post", response_model=PostAttemptResponse)
def trigger_post_approved_draft(
    draft_id: str,
    payload: DraftPostRequest,
    _rl: None = Depends(rate_limit_dependency("draft_post", limit=20, window_seconds=60)),
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> PostAttemptResponse:
    draft = db.get(Draft, draft_id)
    if draft is None:
        raise AppError(code="DRAFT_NOT_FOUND", message="Draft not found.", status_code=status.HTTP_404_NOT_FOUND)
    ensure_same_tenant(auth.user, draft.tenant_id)
    ensure_project_access(db, auth.user, draft.project_key, require_approve=True)
    adapter = _resolve_adapter_for_posting(
        db, user=auth.user, connection_id=payload.connection_id, settings=settings
    )
    attempt = post_approved_draft(
        db,
        draft_id=draft.id,
        adapter=adapter,
        actor_user_id=auth.user.id,
        dry_run=payload.dry_run,
    )

    fields_synced: list[str] = []
    field_sync_warning: str | None = None
    if payload.sync_issue_fields and not payload.dry_run and attempt.result_class == "POSTED":
        db.refresh(draft)
        ext_item = db.get(ExtractedItem, draft.item_id) if draft.item_id else None
        rev = db.get(DraftRevision, attempt.revision_id)
        due_iso = _extract_valid_iso_date(ext_item.explicit_due_date_text if ext_item else None) or (
            _extract_valid_iso_date(rev.body_text) if rev else None
        )
        assignee_account_id: str | None = None
        if draft.jira_assignee_display_name:
            allowed_users = resolve_assignable_users(
                db, user=auth.user, project_key=draft.project_key, settings=settings
            )
            needle = draft.jira_assignee_display_name.strip().lower()
            matched_u = next((u for u in allowed_users if u.display_name.strip().lower() == needle), None)
            if matched_u and matched_u.source in ("jira", "mock_jira"):
                assignee_account_id = matched_u.account_id
            else:
                field_sync_warning = (
                    f"Comment posted, but Assignee '{draft.jira_assignee_display_name}' "
                    "was not matched to a live Jira account ID."
                )
        try:
            fields_synced = adapter.update_issue_fields(
                attempt.jira_issue_key,
                assignee_account_id=assignee_account_id,
                due_date_iso=due_iso,
            )
            record_audit_event(
                db,
                tenant_id=draft.tenant_id,
                actor_user_id=auth.user.id,
                action="ISSUE_FIELDS_SYNCED",
                entity_type="draft",
                entity_id=draft.id,
                project_key=draft.project_key,
                revision_id=attempt.revision_id,
                metadata={"jira_issue_key": attempt.jira_issue_key, "fields": fields_synced},
            )
            db.commit()
        except JiraAdapterError as exc:
            field_sync_warning = (
                f"Comment posted to {attempt.jira_issue_key}, but syncing Jira fields failed: {exc.message}"
            )
            record_audit_event(
                db,
                tenant_id=draft.tenant_id,
                actor_user_id=auth.user.id,
                action="ISSUE_FIELDS_SYNC_FAILED",
                entity_type="draft",
                entity_id=draft.id,
                project_key=draft.project_key,
                revision_id=attempt.revision_id,
                outcome="failure",
                metadata={"error_code": exc.code, "http_status": exc.http_status},
            )
            db.commit()

    record_provider_usage(
        db,
        tenant_id=auth.user.tenant_id,
        provider="jira",
        rate_limited=(attempt.http_status == 429),
    )
    db.commit()
    event_bus.publish(
        tenant_id=draft.tenant_id,
        event_type="draft.posted" if attempt.result_class == "POSTED" else "draft.updated",
        entity_id=draft.id,
        project_key=draft.project_key,
    )
    if attempt.result_class in ("POSTED", "POST_UNCERTAIN", "POST_FAILED") and not payload.dry_run:
        evt_map = {
            "POSTED": "DRAFT_POSTED",
            "POST_UNCERTAIN": "POST_UNCERTAIN",
            "POST_FAILED": "POST_FAILED",
        }
        send_notification(
            settings,
            NotificationEvent(
                event_type=evt_map[attempt.result_class],
                project_key=draft.project_key,
                issue_key=attempt.jira_issue_key,
                draft_id=draft.id,
                actor_name=auth.user.display_name,
            ),
        )
    return PostAttemptResponse(
        id=attempt.id,
        draft_id=attempt.draft_id,
        revision_id=attempt.revision_id,
        content_hash=attempt.content_hash,
        idempotency_key=attempt.idempotency_key,
        jira_issue_key=attempt.jira_issue_key,
        result_class=attempt.result_class,
        http_status=attempt.http_status,
        jira_comment_id=attempt.jira_comment_id,
        error_code=attempt.error_code,
        error_summary=attempt.error_summary,
        fields_synced=fields_synced,
        field_sync_warning=field_sync_warning,
        created_at=attempt.created_at,
        completed_at=attempt.completed_at,
    )


@router.post("/drafts/{draft_id}/reconcile")
def reconcile_draft(
    draft_id: str,
    connection_id: str | None = Query(default=None),
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    draft = db.get(Draft, draft_id)
    if draft is None:
        raise AppError(code="DRAFT_NOT_FOUND", message="Draft not found.", status_code=status.HTTP_404_NOT_FOUND)
    ensure_same_tenant(auth.user, draft.tenant_id)
    ensure_project_access(db, auth.user, draft.project_key)
    adapter = _resolve_adapter_for_posting(
        db, user=auth.user, connection_id=connection_id, settings=settings
    )
    return reconcile_uncertain_post(db, draft_id=draft.id, adapter=adapter, actor_user_id=auth.user.id)


@router.get("/drafts/{draft_id}/audit", response_model=list[AuditEventResponse])
def get_draft_audit(
    draft_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[AuditEventResponse]:
    draft = db.get(Draft, draft_id)
    if draft is None:
        raise AppError(code="DRAFT_NOT_FOUND", message="Draft not found.", status_code=status.HTTP_404_NOT_FOUND)
    ensure_same_tenant(user, draft.tenant_id)
    ensure_project_access(db, user, draft.project_key)
    events = db.scalars(
        select(AuditEvent)
        .where(AuditEvent.tenant_id == user.tenant_id, AuditEvent.entity_id == draft.id)
        .order_by(AuditEvent.created_at.desc())
    ).all()
    return [
        AuditEventResponse(
            id=e.id,
            actor_user_id=e.actor_user_id,
            actor_type=e.actor_type,
            action=e.action,
            entity_type=e.entity_type,
            entity_id=e.entity_id,
            project_key=e.project_key,
            revision_id=e.revision_id,
            outcome=e.outcome,
            correlation_id=e.correlation_id,
            metadata=dict(e.metadata_json or {}),
            created_at=e.created_at,
        )
        for e in events
    ]


# ---------------------------------------------------------------------------
# Audit explorer, directory, aliases & dashboard summary
# ---------------------------------------------------------------------------


@router.get("/audit", response_model=list[AuditEventResponse])
def list_audit_events(
    action: str | None = Query(default=None),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=200),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[AuditEventResponse]:
    ensure_role(user, AUDIT_READ_ROLES)
    stmt = select(AuditEvent).where(AuditEvent.tenant_id == user.tenant_id)
    if action:
        stmt = stmt.where(AuditEvent.action == action.strip().upper())
    rows = db.scalars(stmt.order_by(AuditEvent.created_at.desc()).offset(offset).limit(limit)).all()
    return [
        AuditEventResponse(
            id=e.id,
            actor_user_id=e.actor_user_id,
            actor_type=e.actor_type,
            action=e.action,
            entity_type=e.entity_type,
            entity_id=e.entity_id,
            project_key=e.project_key,
            revision_id=e.revision_id,
            outcome=e.outcome,
            correlation_id=e.correlation_id,
            metadata=dict(e.metadata_json or {}),
            created_at=e.created_at,
        )
        for e in rows
    ]


@router.get("/users/directory", response_model=list[DirectoryUserResponse])
def list_workspace_directory(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[DirectoryUserResponse]:
    rows = db.scalars(
        select(User).where(User.tenant_id == user.tenant_id, User.is_active.is_(True)).order_by(User.display_name.asc())
    ).all()
    access_rows = db.scalars(select(ProjectAccess).where(ProjectAccess.tenant_id == user.tenant_id)).all()
    keys_by_user: dict[str, list[str]] = {}
    for acc in access_rows:
        if acc.can_read:
            keys_by_user.setdefault(acc.user_id, []).append(acc.project_key)
    return [
        DirectoryUserResponse(
            id=u.id,
            display_name=u.display_name,
            email=u.email,
            role=u.role,
            is_active=u.is_active,
            project_keys=sorted(set(keys_by_user.get(u.id, []))),
        )
        for u in rows
    ]


def _sync_jira_email_for_account(account_id: str, jira_email: str | None) -> str:
    if jira_email and "@" in jira_email:
        return jira_email.strip().lower()
    slug = re.sub(r"[^a-z0-9]+", "-", account_id.strip().lower()).strip("-")[:48] or "user"
    digest = sha256_hex(account_id.strip())[:8]
    return f"jira-{slug}-{digest}@jira-synced.local"


@router.post("/users/sync-jira", response_model=JiraMemberSyncResponse)
def sync_jira_members_to_directory(
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> JiraMemberSyncResponse:
    """Sync assignable Jira team members into the workspace directory (least privilege, read-only)."""
    authorized_keys = sorted(get_authorized_project_keys(db, auth.user))
    added = 0
    existing = 0
    source = "workspace"
    seen_accounts: dict[str, tuple[str, str | None, set[str]]] = {}

    for pk in authorized_keys:
        options = resolve_assignable_users(db, user=auth.user, project_key=pk, settings=settings)
        for opt in options:
            if opt.source not in ("jira", "mock_jira"):
                continue
            source = opt.source
            entry = seen_accounts.get(opt.account_id)
            if entry is None:
                seen_accounts[opt.account_id] = (opt.display_name.strip(), opt.email, {pk})
            else:
                entry[2].add(pk)

    # Resolve the logged-in user's own verified Jira account_id so we NEVER guess identity by first name.
    my_jira_account_id: str | None = None
    active_conns = db.scalars(
        select(JiraConnection)
        .where(
            JiraConnection.tenant_id == auth.user.tenant_id,
            JiraConnection.state == "CONNECTED",
        )
        .order_by(JiraConnection.created_at.desc())
    ).all()
    my_conn = next((c for c in active_conns if c.mode == "oauth_3lo" and c.user_id == auth.user.id), None)
    if my_conn is not None:
        if not my_conn.jira_account_id:
            try:
                adapter = build_adapter_for_connection(db, my_conn, settings)
                perms = adapter.check_permissions(authorized_keys[:1])
                my_conn.jira_account_id = perms.jira_account_id
                my_conn.account_display_name = perms.account_display_name or my_conn.account_display_name
                my_conn.account_email = perms.account_email or my_conn.account_email
            except (AppError, JiraAdapterError):
                pass
        my_jira_account_id = my_conn.jira_account_id

    all_users = db.scalars(select(User).where(User.tenant_id == auth.user.tenant_id)).all()
    users_by_email: dict[str, User] = {u.email.strip().lower(): u for u in all_users}
    users_by_jira_id: dict[str, User] = {
        u.jira_account_id: u for u in all_users if u.jira_account_id
    }

    for acct_id, (display_name, jira_email, project_set) in seen_accounts.items():
        if not display_name:
            continue
        norm_email = _sync_jira_email_for_account(acct_id, jira_email)
        matched: User | None = None
        if my_jira_account_id and acct_id == my_jira_account_id:
            matched = auth.user
        elif acct_id in users_by_jira_id:
            matched = users_by_jira_id[acct_id]
        elif jira_email and "@" in jira_email:
            matched = users_by_email.get(norm_email)
        else:
            # Atlassian hides emails by GDPR policy; match strictly by deterministic account_id slug only.
            matched = users_by_email.get(norm_email)

        if matched is None:
            matched = User(
                tenant_id=auth.user.tenant_id,
                email=norm_email,
                display_name=display_name,
                password_hash=hash_password(secrets.token_urlsafe(32)),
                role=UserRole.MEMBER.value,
                jira_account_id=acct_id,
                is_active=True,
            )
            db.add(matched)
            db.flush()
            users_by_email[norm_email] = matched
            users_by_jira_id[acct_id] = matched
            added += 1
        else:
            if not matched.is_active:
                matched.is_active = True
            if not matched.jira_account_id:
                matched.jira_account_id = acct_id
            # Keep matched user's display name aligned with their authoritative Jira profile name.
            if (my_jira_account_id and acct_id == my_jira_account_id) or (jira_email and "@" in jira_email):
                if matched.display_name != display_name:
                    matched.display_name = display_name
            existing += 1

        existing_access = {
            acc.project_key
            for acc in db.scalars(
                select(ProjectAccess).where(
                    ProjectAccess.tenant_id == auth.user.tenant_id,
                    ProjectAccess.user_id == matched.id,
                )
            ).all()
        }
        for pk in sorted(project_set):
            if pk not in existing_access:
                db.add(
                    ProjectAccess(
                        tenant_id=auth.user.tenant_id,
                        user_id=matched.id,
                        project_key=pk,
                        can_read=True,
                        can_approve=False,
                        can_admin=False,
                    )
                )

    record_audit_event(
        db,
        tenant_id=auth.user.tenant_id,
        actor_user_id=auth.user.id,
        action="JIRA_MEMBERS_SYNCED",
        entity_type="tenant",
        entity_id=auth.user.tenant_id,
        metadata={"added": added, "existing": existing, "source": source, "project_keys": authorized_keys},
    )
    db.commit()
    event_bus.publish(
        tenant_id=auth.user.tenant_id,
        event_type="directory.synced",
        entity_id=auth.user.tenant_id,
        project_key=None,
    )

    members = list_workspace_directory(user=auth.user, db=db)
    return JiraMemberSyncResponse(
        added=added,
        existing=existing,
        project_keys=authorized_keys,
        source=source,
        members=members,
    )


@router.delete("/users/directory/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
def deactivate_workspace_member(
    user_id: str,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> None:
    """Admin-only soft deactivation of a workspace member (preserves audit history)."""
    ensure_role(auth.user, ADMIN_ROLES)
    if user_id == auth.user.id:
        raise AppError(
            code="CANNOT_DEACTIVATE_SELF",
            message="You cannot deactivate your own active admin account.",
            status_code=status.HTTP_400_BAD_REQUEST,
        )
    target = db.get(User, user_id)
    if target is None or target.tenant_id != auth.user.tenant_id:
        raise AppError(code="USER_NOT_FOUND", message="Workspace member not found.", status_code=404)
    target.is_active = False
    record_audit_event(
        db,
        tenant_id=auth.user.tenant_id,
        actor_user_id=auth.user.id,
        action="USER_DEACTIVATED",
        entity_type="user",
        entity_id=target.id,
        metadata={"role": target.role},
    )
    db.commit()


@router.get("/aliases", response_model=list[AliasResponse])
def list_aliases(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[AliasResponse]:
    rows = db.scalars(select(SpeakerAlias).where(SpeakerAlias.tenant_id == user.tenant_id)).all()
    users_by_id = {
        u.id: u.display_name
        for u in db.scalars(select(User).where(User.tenant_id == user.tenant_id)).all()
    }
    return [
        AliasResponse(
            id=a.id,
            user_id=a.user_id,
            user_display_name=users_by_id.get(a.user_id),
            alias_text=a.alias_text,
            approved=a.approved,
        )
        for a in rows
    ]


@router.post("/aliases", response_model=AliasResponse, status_code=status.HTTP_201_CREATED)
def create_alias(
    payload: AliasCreateRequest,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> AliasResponse:
    ensure_role(auth.user, TRIAGE_ROLES)
    target = db.get(User, payload.user_id)
    if target is None or target.tenant_id != auth.user.tenant_id:
        raise AppError(code="USER_NOT_FOUND", message="User not found in workspace.", status_code=404)
    alias = SpeakerAlias(
        tenant_id=auth.user.tenant_id,
        user_id=target.id,
        alias_text=payload.alias_text.strip(),
        alias_normalized=payload.alias_text.strip().lower(),
        approved=True,
    )
    db.add(alias)
    db.commit()
    db.refresh(alias)
    return AliasResponse(
        id=alias.id,
        user_id=target.id,
        user_display_name=target.display_name,
        alias_text=alias.alias_text,
        approved=alias.approved,
    )


@router.get("/dashboard/summary", response_model=DashboardSummaryResponse)
def dashboard_summary(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> DashboardSummaryResponse:
    authorized = sorted(get_authorized_project_keys(db, user))
    meetings_processed = 0
    drafts_awaiting_review = 0
    needs_issue_triage = 0
    blockers_triage = 0
    updates_posted = 0
    failed_or_uncertain = 0
    recent_meetings: list[dict[str, Any]] = []
    recent_posts: list[dict[str, Any]] = []

    if authorized:
        meetings_processed = int(
            db.scalar(
                select(func.count(Meeting.id)).where(
                    Meeting.tenant_id == user.tenant_id,
                    Meeting.project_key.in_(authorized),
                )
            )
            or 0
        )
        drafts_awaiting_review = int(
            db.scalar(
                select(func.count(Draft.id)).where(
                    Draft.tenant_id == user.tenant_id,
                    Draft.project_key.in_(authorized),
                    Draft.status == DraftState.PENDING_REVIEW.value,
                )
            )
            or 0
        )
        needs_issue_triage = int(
            db.scalar(
                select(func.count(Draft.id)).where(
                    Draft.tenant_id == user.tenant_id,
                    Draft.project_key.in_(authorized),
                    Draft.status == DraftState.NEEDS_ISSUE.value,
                )
            )
            or 0
        )
        updates_posted = int(
            db.scalar(
                select(func.count(Draft.id)).where(
                    Draft.tenant_id == user.tenant_id,
                    Draft.project_key.in_(authorized),
                    Draft.status == DraftState.POSTED.value,
                )
            )
            or 0
        )
        failed_or_uncertain = int(
            db.scalar(
                select(func.count(Draft.id)).where(
                    Draft.tenant_id == user.tenant_id,
                    Draft.project_key.in_(authorized),
                    Draft.status.in_(
                        [
                            DraftState.POST_FAILED.value,
                            DraftState.POST_UNCERTAIN.value,
                            DraftState.MANUAL_REVIEW.value,
                        ]
                    ),
                )
            )
            or 0
        )
        blocker_rows = db.scalars(
            select(Draft)
            .join(ExtractedItem, Draft.item_id == ExtractedItem.id)
            .where(
                Draft.tenant_id == user.tenant_id,
                Draft.project_key.in_(authorized),
                ExtractedItem.kind == "blocker",
                Draft.status.in_([DraftState.NEEDS_ISSUE.value, DraftState.PENDING_REVIEW.value]),
            )
        ).all()
        blockers_triage = len(blocker_rows)

        rm_rows = db.scalars(
            select(Meeting)
            .where(Meeting.tenant_id == user.tenant_id, Meeting.project_key.in_(authorized))
            .order_by(Meeting.created_at.desc())
            .limit(5)
        ).all()
        recent_meetings = [
            {
                "id": m.id,
                "title": m.title,
                "project_key": m.project_key,
                "source_type": m.source_type,
                "is_demo": m.is_demo,
                "created_at": m.created_at.isoformat(),
            }
            for m in rm_rows
        ]

        rp_rows = db.scalars(
            select(Draft)
            .where(
                Draft.tenant_id == user.tenant_id,
                Draft.project_key.in_(authorized),
                Draft.status == DraftState.POSTED.value,
            )
            .order_by(Draft.posted_at.desc())
            .limit(5)
        ).all()
        recent_posts = [
            {
                "draft_id": d.id,
                "jira_issue_key": d.jira_issue_key,
                "posted_comment_id": d.posted_comment_id,
                "posted_comment_url": d.posted_comment_url,
                "posted_at": d.posted_at.isoformat() if d.posted_at else None,
            }
            for d in rp_rows
        ]

    active_conn = db.scalar(
        select(JiraConnection).where(
            JiraConnection.tenant_id == user.tenant_id,
            JiraConnection.state == "CONNECTED",
        )
    )
    return DashboardSummaryResponse(
        meetings_processed=meetings_processed,
        drafts_awaiting_review=drafts_awaiting_review,
        needs_issue_triage=needs_issue_triage,
        blockers_awaiting_triage=blockers_triage,
        updates_posted=updates_posted,
        failed_or_uncertain_posts=failed_or_uncertain,
        jira_connected=active_conn is not None,
        jira_is_mock=(active_conn.mode == "mock") if active_conn else settings.is_mock_jira,
        llm_is_mock=settings.is_mock_llm,
        recent_meetings=recent_meetings,
        recent_posts=recent_posts,
    )
