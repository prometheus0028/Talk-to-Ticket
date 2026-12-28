"""Transactional retention purge service honoring legal holds and CONTENT_PURGED invariants."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import (
    NON_TERMINAL_DRAFT_STATES,
    Draft,
    DraftRevision,
    DraftState,
    ExtractedItem,
    Meeting,
    MeetingFile,
    RetentionJob,
    Tenant,
    Transcript,
    TranscriptTurn,
)
from app.services.audit_service import record_audit_event
from app.services.storage import get_storage_backend


def purge_meeting_content(
    db: Session,
    *,
    meeting: Meeting,
    requested_by_user_id: str | None,
    settings: Settings,
) -> RetentionJob:
    """Purge a meeting's uploaded files, transcript, extracted items, and non-terminal drafts.

    Respects legal_hold on tenant or meeting and uses bulk SQL updates so purging stays instant
    regardless of transcript length or draft count.
    """
    job = RetentionJob(
        tenant_id=meeting.tenant_id,
        requested_by_user_id=requested_by_user_id,
        scope="meeting",
        target_id=meeting.id,
        status="RUNNING",
    )
    db.add(job)
    db.flush()

    tenant = db.get(Tenant, meeting.tenant_id)
    if meeting.legal_hold or (tenant is not None and tenant.legal_hold):
        job.status = "SKIPPED_LEGAL_HOLD"
        job.items_skipped_legal_hold = 1
        job.completed_at = datetime.now(UTC)
        record_audit_event(
            db,
            tenant_id=meeting.tenant_id,
            actor_user_id=requested_by_user_id,
            action="RETENTION_SKIPPED_LEGAL_HOLD",
            entity_type="meeting",
            entity_id=meeting.id,
            project_key=meeting.project_key,
        )
        db.commit()
        db.refresh(job)
        return job

    now = datetime.now(UTC)
    purged_count = 0
    storage = get_storage_backend(settings)

    file_rows = db.execute(
        select(MeetingFile.storage_key, MeetingFile.purged_at).where(MeetingFile.meeting_id == meeting.id)
    ).all()
    for storage_key, purged_at in file_rows:
        if storage_key:
            try:
                storage.delete(storage_key)
            except FileNotFoundError:
                pass
        if purged_at is None:
            purged_count += 1
    if file_rows:
        db.execute(
            update(MeetingFile)
            .where(MeetingFile.meeting_id == meeting.id)
            .values(storage_key=None, purged_at=now, parse_status="PURGED")
        )

    tr_id = db.scalar(select(Transcript.id).where(Transcript.meeting_id == meeting.id))
    if tr_id is not None:
        db.execute(delete(TranscriptTurn).where(TranscriptTurn.transcript_id == tr_id))
        db.execute(
            update(Transcript)
            .where(Transcript.id == tr_id)
            .values(normalized_text="[PURGED]", purged_at=now)
        )
        purged_count += 1

    item_res = db.execute(
        update(ExtractedItem)
        .where(ExtractedItem.meeting_id == meeting.id)
        .values(source_text="[PURGED]", model_reasoning_summary="", purged_at=now)
    )
    purged_count += int(getattr(item_res, "rowcount", 0) or 0)

    # Atomically transition actionable drafts to non-actionable terminal CONTENT_PURGED.
    actionable_draft_ids = list(
        db.scalars(
            select(Draft.id).where(
                Draft.meeting_id == meeting.id,
                Draft.status.in_(NON_TERMINAL_DRAFT_STATES),
            )
        ).all()
    )
    if actionable_draft_ids:
        db.execute(
            update(DraftRevision)
            .where(DraftRevision.draft_id.in_(actionable_draft_ids))
            .values(body_text="[PURGED]", adf_json={})
        )
        db.execute(
            update(Draft)
            .where(Draft.id.in_(actionable_draft_ids))
            .values(status=DraftState.CONTENT_PURGED.value, purged_at=now)
        )
        purged_count += len(actionable_draft_ids)

    meeting.purged_at = now
    meeting.summary_text = None
    job.status = "COMPLETED"
    job.items_purged = purged_count
    job.completed_at = now
    record_audit_event(
        db,
        tenant_id=meeting.tenant_id,
        actor_user_id=requested_by_user_id,
        action="RETENTION_PURGED",
        entity_type="meeting",
        entity_id=meeting.id,
        project_key=meeting.project_key,
        metadata={"items_purged": purged_count, "job_id": job.id},
    )
    db.commit()
    db.refresh(job)
    return job
