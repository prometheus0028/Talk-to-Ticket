"""Durable DB-backed job queue with atomic lease claiming, heartbeats, and crash recovery."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import Session

from app.db.models import ProcessingJob


def enqueue_job(
    db: Session,
    *,
    tenant_id: str,
    job_type: str,
    entity_id: str,
    payload: dict[str, Any] | None = None,
    max_attempts: int = 3,
) -> ProcessingJob:
    """Persist a durable job row ready for worker lease claiming."""
    job = ProcessingJob(
        tenant_id=tenant_id,
        job_type=job_type,
        entity_id=entity_id,
        payload_json=payload or {},
        status="PENDING",
        attempt_count=0,
        max_attempts=max_attempts,
    )
    db.add(job)
    db.flush()
    return job


def recover_expired_leases(db: Session) -> int:
    """Re-queue LEASED jobs whose worker heartbeat lease has expired."""
    now = datetime.now(UTC)
    stmt = (
        update(ProcessingJob)
        .where(
            and_(
                ProcessingJob.status == "LEASED",
                ProcessingJob.lease_expires_at.is_not(None),
                ProcessingJob.lease_expires_at < now,
            )
        )
        .values(status="PENDING", lease_owner=None, lease_expires_at=None, updated_at=now)
    )
    result = db.execute(stmt)
    db.commit()
    return int(result.rowcount or 0)  # type: ignore[attr-defined]


def claim_next_job(
    db: Session,
    *,
    worker_id: str,
    lease_seconds: int = 120,
    job_type: str | None = None,
) -> ProcessingJob | None:
    """Atomically claim one eligible PENDING or expired-LEASED job."""
    now = datetime.now(UTC)
    expires = now + timedelta(seconds=lease_seconds)

    query = select(ProcessingJob).where(
        or_(
            ProcessingJob.status == "PENDING",
            and_(
                ProcessingJob.status == "LEASED",
                ProcessingJob.lease_expires_at.is_not(None),
                ProcessingJob.lease_expires_at < now,
            ),
        ),
        ProcessingJob.attempt_count < ProcessingJob.max_attempts,
    )
    if job_type:
        query = query.where(ProcessingJob.job_type == job_type)
    candidate = db.scalar(query.order_by(ProcessingJob.created_at.asc()).limit(1))
    if candidate is None:
        return None

    # Compare-and-swap update so concurrent workers cannot double-claim the same job.
    cas = (
        update(ProcessingJob)
        .where(
            ProcessingJob.id == candidate.id,
            or_(
                ProcessingJob.status == "PENDING",
                and_(
                    ProcessingJob.status == "LEASED",
                    ProcessingJob.lease_expires_at.is_not(None),
                    ProcessingJob.lease_expires_at < now,
                ),
            ),
        )
        .values(
            status="LEASED",
            lease_owner=worker_id,
            lease_expires_at=expires,
            heartbeat_at=now,
            attempt_count=candidate.attempt_count + 1,
            updated_at=now,
        )
    )
    result = db.execute(cas)
    if int(result.rowcount or 0) != 1:  # type: ignore[attr-defined]
        db.rollback()
        return None
    db.commit()
    db.refresh(candidate)
    return candidate


def heartbeat_job(db: Session, *, job_id: str, worker_id: str, lease_seconds: int = 120) -> None:
    """Extend an active worker lease."""
    now = datetime.now(UTC)
    db.execute(
        update(ProcessingJob)
        .where(ProcessingJob.id == job_id, ProcessingJob.lease_owner == worker_id)
        .values(heartbeat_at=now, lease_expires_at=now + timedelta(seconds=lease_seconds), updated_at=now)
    )
    db.commit()


def complete_job(db: Session, *, job_id: str) -> None:
    now = datetime.now(UTC)
    db.execute(
        update(ProcessingJob)
        .where(ProcessingJob.id == job_id)
        .values(status="DONE", lease_owner=None, lease_expires_at=None, updated_at=now)
    )
    db.commit()


def fail_job(db: Session, *, job_id: str, error_message: str, permanent: bool = False) -> None:
    now = datetime.now(UTC)
    job = db.get(ProcessingJob, job_id)
    if job is None:
        return
    job.last_error = error_message[:500]
    job.lease_owner = None
    job.lease_expires_at = None
    job.status = "FAILED" if (permanent or job.attempt_count >= job.max_attempts) else "PENDING"
    job.updated_at = now
    db.commit()
