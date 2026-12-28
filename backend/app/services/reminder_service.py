"""Pending-approval reminder service for absent owners / reviewers.

Dispatches strictly content-minimal nudges (project key, issue key, wait hours, login-gated link)
via configured Slack / Teams / generic webhook / optional SMTP email, obeying a per-draft cooldown.

CLI runner (Azure Container Apps Job / cron before weekly meetings):
    python -m app.services.reminder_service [--min-age-hours 24] [--cooldown-hours 24] [--dry-run]
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.logging import configure_logging, get_logger
from app.db.base import init_db_runtime
from app.db.models import Draft, DraftState, Tenant, User
from app.services.audit_service import record_audit_event
from app.services.notifications import NotificationEvent, send_notification

logger = get_logger(__name__)

_REMINDABLE_STATES = (DraftState.PENDING_REVIEW.value, DraftState.NEEDS_ISSUE.value)


@dataclass(frozen=True)
class ReminderRunSummary:
    tenant_id: str
    dry_run: bool
    eligible: int
    sent: int
    channels_delivered: list[str]
    skipped_cooldown: int
    draft_ids: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "tenant_id": self.tenant_id,
            "dry_run": self.dry_run,
            "eligible": self.eligible,
            "sent": self.sent,
            "channels_delivered": self.channels_delivered,
            "skipped_cooldown": self.skipped_cooldown,
            "draft_ids": self.draft_ids,
        }


def send_pending_approval_reminders(
    db: Session,
    *,
    settings: Settings,
    tenant_id: str,
    project_keys: set[str] | None = None,
    min_age_hours: int = 24,
    cooldown_hours: int = 24,
    dry_run: bool = False,
    actor_user_id: str | None = None,
    client: httpx.Client | None = None,
) -> ReminderRunSummary:
    """Find stale unapproved drafts and send cooldown-protected content-minimal reminders."""
    now = datetime.now(UTC)
    age_cutoff = now - timedelta(hours=max(0, min_age_hours))
    cooldown_cutoff = now - timedelta(hours=max(1, cooldown_hours))

    stmt = select(Draft).where(
        Draft.tenant_id == tenant_id,
        Draft.status.in_(_REMINDABLE_STATES),
        Draft.purged_at.is_(None),
    )
    if project_keys is not None:
        if not project_keys:
            return ReminderRunSummary(
                tenant_id=tenant_id,
                dry_run=dry_run,
                eligible=0,
                sent=0,
                channels_delivered=[],
                skipped_cooldown=0,
                draft_ids=[],
            )
        stmt = stmt.where(Draft.project_key.in_(sorted(project_keys)))

    candidates = db.scalars(stmt.order_by(Draft.created_at.asc())).all()
    eligible_drafts: list[tuple[Draft, int]] = []
    skipped_cooldown = 0

    for d in candidates:
        created = d.created_at if d.created_at.tzinfo else d.created_at.replace(tzinfo=UTC)
        if created > age_cutoff:
            continue
        if d.last_reminded_at is not None:
            last = d.last_reminded_at if d.last_reminded_at.tzinfo else d.last_reminded_at.replace(tzinfo=UTC)
            if last > cooldown_cutoff:
                skipped_cooldown += 1
                continue
        age_hours = max(0, int((now - created).total_seconds() // 3600))
        eligible_drafts.append((d, age_hours))

    if dry_run or not eligible_drafts:
        return ReminderRunSummary(
            tenant_id=tenant_id,
            dry_run=dry_run,
            eligible=len(eligible_drafts),
            sent=0,
            channels_delivered=[],
            skipped_cooldown=skipped_cooldown,
            draft_ids=[d.id for d, _ in eligible_drafts],
        )

    sent = 0
    channel_set: set[str] = set()
    reminded_ids: list[str] = []

    for d, age_hours in eligible_drafts:
        recipient_id = d.reviewer_user_id or d.work_owner_user_id
        recipient = db.get(User, recipient_id) if recipient_id else None
        delivered = send_notification(
            settings,
            NotificationEvent(
                event_type="PENDING_APPROVAL_REMINDER",
                project_key=d.project_key,
                issue_key=d.jira_issue_key,
                draft_id=d.id,
                actor_name=recipient.display_name if recipient else None,
                age_hours=age_hours,
            ),
            recipient_email=recipient.email if recipient else None,
            client=client,
        )
        d.last_reminded_at = now
        d.reminder_count = int(d.reminder_count or 0) + 1
        channel_set.update(delivered)
        reminded_ids.append(d.id)
        if delivered:
            sent += 1

    record_audit_event(
        db,
        tenant_id=tenant_id,
        actor_user_id=actor_user_id,
        actor_type="user" if actor_user_id else "system_worker",
        action="REMINDERS_SENT",
        entity_type="tenant",
        entity_id=tenant_id,
        metadata={
            "eligible": len(eligible_drafts),
            "sent": sent,
            "skipped_cooldown": skipped_cooldown,
            "channels": sorted(channel_set),
        },
    )
    db.commit()

    return ReminderRunSummary(
        tenant_id=tenant_id,
        dry_run=False,
        eligible=len(eligible_drafts),
        sent=sent,
        channels_delivered=sorted(channel_set),
        skipped_cooldown=skipped_cooldown,
        draft_ids=reminded_ids,
    )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Send pending approval reminders for absent owners.")
    parser.add_argument("--tenant-id", default=None, help="Limit run to a single tenant UUID.")
    parser.add_argument("--min-age-hours", type=int, default=24, help="Minimum draft age before reminding.")
    parser.add_argument("--cooldown-hours", type=int, default=24, help="Minimum hours between reminders.")
    parser.add_argument("--dry-run", action="store_true", help="List eligible drafts without sending.")
    args = parser.parse_args(argv)

    configure_logging("INFO")
    settings = get_settings()
    _engine, factory = init_db_runtime(settings)
    with factory() as db:
        tenant_ids = [args.tenant_id] if args.tenant_id else [t.id for t in db.scalars(select(Tenant)).all()]
        for tid in tenant_ids:
            summary = send_pending_approval_reminders(
                db,
                settings=settings,
                tenant_id=tid,
                min_age_hours=args.min_age_hours,
                cooldown_hours=args.cooldown_hours,
                dry_run=args.dry_run,
            )
            logger.info("reminders_run_completed", **summary.to_dict())


if __name__ == "__main__":
    main()
