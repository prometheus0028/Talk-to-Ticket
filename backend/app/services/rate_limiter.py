"""Shared DB-backed per-tenant usage counters and 429 Retry-After backoff coordination."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import UsageCounter


def _today_utc() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d")


def record_provider_usage(
    db: Session,
    *,
    tenant_id: str,
    provider: str,
    increment: int = 1,
    rate_limited: bool = False,
    retry_after_seconds: int | None = None,
) -> UsageCounter:
    """Increment daily provider counter and optionally record a shared 429 Retry-After window."""
    today = _today_utc()
    row = db.scalar(
        select(UsageCounter).where(
            UsageCounter.tenant_id == tenant_id,
            UsageCounter.usage_date == today,
            UsageCounter.provider == provider,
        )
    )
    if row is None:
        row = UsageCounter(
            tenant_id=tenant_id,
            usage_date=today,
            provider=provider,
            request_count=0,
            rate_limited_count=0,
        )
        db.add(row)
        db.flush()
    row.request_count += max(0, increment)
    if rate_limited:
        row.rate_limited_count += 1
    if retry_after_seconds and retry_after_seconds > 0:
        target = datetime.now(UTC) + timedelta(seconds=retry_after_seconds)
        current = row.retry_after_until
        if current is not None and current.tzinfo is None:
            current = current.replace(tzinfo=UTC)
        if current is None or target > current:
            row.retry_after_until = target
    row.updated_at = datetime.now(UTC)
    db.flush()
    return row


def get_active_backoff_seconds(db: Session, *, tenant_id: str, provider: str) -> int:
    """Return remaining shared backoff seconds if a provider recently returned 429."""
    today = _today_utc()
    row = db.scalar(
        select(UsageCounter).where(
            UsageCounter.tenant_id == tenant_id,
            UsageCounter.usage_date == today,
            UsageCounter.provider == provider,
        )
    )
    if row is None or row.retry_after_until is None:
        return 0
    until = row.retry_after_until
    if until.tzinfo is None:
        until = until.replace(tzinfo=UTC)
    remaining = int((until - datetime.now(UTC)).total_seconds())
    return max(0, remaining)


def list_usage_summary(db: Session, *, tenant_id: str, limit_days: int = 14) -> list[dict[str, object]]:
    rows = db.scalars(
        select(UsageCounter)
        .where(UsageCounter.tenant_id == tenant_id)
        .order_by(UsageCounter.usage_date.desc(), UsageCounter.provider.asc())
        .limit(limit_days * 5)
    ).all()
    now = datetime.now(UTC)
    results: list[dict[str, object]] = []
    for r in rows:
        until = r.retry_after_until
        if until is not None and until.tzinfo is None:
            until = until.replace(tzinfo=UTC)
        backoff = max(0, int((until - now).total_seconds())) if until else 0
        results.append(
            {
                "usage_date": r.usage_date,
                "provider": r.provider,
                "request_count": r.request_count,
                "rate_limited_count": r.rate_limited_count,
                "backoff_seconds_remaining": backoff,
            }
        )
    return results
