"""Governance policy toggle (Option B), pending-approval reminders, and efficiency metrics API."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from statistics import median
from typing import Any

from fastapi import APIRouter, Depends, Query, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, get_current_user, require_csrf
from app.core.config import Settings, get_settings
from app.core.errors import AppError
from app.core.policy import (
    ADMIN_ROLES,
    TRIAGE_ROLES,
    ensure_role,
    get_authorized_project_keys,
)
from app.core.rate_limit import rate_limit_dependency
from app.db.base import get_db
from app.db.models import (
    Approval,
    AuditEvent,
    Draft,
    DraftState,
    ExtractedItem,
    IssueCandidate,
    JiraConnection,
    Meeting,
    ProjectAccess,
    SpeakerAlias,
    Tenant,
    User,
)
from app.services.audit_service import record_audit_event
from app.services.reminder_service import send_pending_approval_reminders

router = APIRouter(tags=["governance"])


class GovernanceSettingsResponse(BaseModel):
    allow_self_approval: bool
    route_fallback_to_jira_assignee: bool
    app_env: str
    reminder_channels: list[str] = Field(default_factory=list)


class GovernanceSettingsUpdateRequest(BaseModel):
    allow_self_approval: bool | None = None
    route_fallback_to_jira_assignee: bool | None = None


class ReminderSendRequest(BaseModel):
    min_age_hours: int = Field(default=24, ge=0, le=720)
    cooldown_hours: int = Field(default=24, ge=1, le=720)
    dry_run: bool = False


class ReminderSendResponse(BaseModel):
    tenant_id: str
    dry_run: bool
    eligible: int
    sent: int
    channels_delivered: list[str] = Field(default_factory=list)
    skipped_cooldown: int
    draft_ids: list[str] = Field(default_factory=list)


class DashboardMetricsResponse(BaseModel):
    # Measured operational metrics (from real DB records)
    approvals_count: int
    active_review_count: int = 0
    timing_source: str = "none"  # active_review | queue_turnaround | mixed | none
    median_approval_seconds: float | None = None
    avg_approval_seconds: float | None = None
    under_30s_count: int
    under_30s_rate: float | None = None
    ai_match_total: int
    ai_match_accepted: int
    ai_match_acceptance_rate: float | None = None
    evidence_items_total: int
    evidence_valid_count: int
    evidence_valid_rate: float | None = None
    posted_count: int
    pending_review_count: int
    needs_issue_count: int
    # Derived ROI estimate (explicitly marked as estimate using configurable baseline)
    is_estimate: bool = True
    baseline_manual_minutes: float
    estimated_minutes_saved: float
    estimated_hours_saved: float
    hourly_rate_inr: float
    estimated_value_saved_inr: float


def _configured_reminder_channels(settings: Settings) -> list[str]:
    channels: list[str] = []
    if settings.slack_webhook_url.strip():
        channels.append("slack")
    if settings.teams_webhook_url.strip():
        channels.append("teams")
    if settings.notification_webhook_url.strip():
        channels.append("webhook")
    if settings.has_smtp_email:
        channels.append("email")
    return channels


def _ensure_utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


@router.get("/settings/governance", response_model=GovernanceSettingsResponse)
def get_governance_settings(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> GovernanceSettingsResponse:
    tenant = db.get(Tenant, user.tenant_id)
    if tenant is None:
        raise AppError(
            code="TENANT_NOT_FOUND",
            message="Workspace not found.",
            status_code=status.HTTP_404_NOT_FOUND,
        )
    return GovernanceSettingsResponse(
        allow_self_approval=bool(tenant.allow_self_approval),
        route_fallback_to_jira_assignee=bool(tenant.route_fallback_to_jira_assignee),
        app_env=settings.app_env,
        reminder_channels=_configured_reminder_channels(settings),
    )


@router.put("/settings/governance", response_model=GovernanceSettingsResponse)
def update_governance_settings(
    payload: GovernanceSettingsUpdateRequest,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> GovernanceSettingsResponse:
    """Admin-only workspace governance policy toggle (Option B: allowed in production with audit trail)."""
    ensure_role(auth.user, ADMIN_ROLES)
    tenant = db.get(Tenant, auth.user.tenant_id)
    if tenant is None:
        raise AppError(
            code="TENANT_NOT_FOUND",
            message="Workspace not found.",
            status_code=status.HTTP_404_NOT_FOUND,
        )

    changes: dict[str, dict[str, Any]] = {}
    if payload.allow_self_approval is not None and payload.allow_self_approval != tenant.allow_self_approval:
        changes["allow_self_approval"] = {
            "from": bool(tenant.allow_self_approval),
            "to": bool(payload.allow_self_approval),
        }
        tenant.allow_self_approval = payload.allow_self_approval
    if (
        payload.route_fallback_to_jira_assignee is not None
        and payload.route_fallback_to_jira_assignee != tenant.route_fallback_to_jira_assignee
    ):
        changes["route_fallback_to_jira_assignee"] = {
            "from": bool(tenant.route_fallback_to_jira_assignee),
            "to": bool(payload.route_fallback_to_jira_assignee),
        }
        tenant.route_fallback_to_jira_assignee = payload.route_fallback_to_jira_assignee

    if changes:
        record_audit_event(
            db,
            tenant_id=tenant.id,
            actor_user_id=auth.user.id,
            action="GOVERNANCE_POLICY_UPDATED",
            entity_type="tenant",
            entity_id=tenant.id,
            metadata={"changes": changes, "app_env": settings.app_env},
        )
        db.commit()
        db.refresh(tenant)

    return GovernanceSettingsResponse(
        allow_self_approval=bool(tenant.allow_self_approval),
        route_fallback_to_jira_assignee=bool(tenant.route_fallback_to_jira_assignee),
        app_env=settings.app_env,
        reminder_channels=_configured_reminder_channels(settings),
    )


@router.post("/reminders/send", response_model=ReminderSendResponse)
def send_reminders_now(
    payload: ReminderSendRequest,
    _rl: None = Depends(rate_limit_dependency("reminders_send", limit=10, window_seconds=60)),
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> ReminderSendResponse:
    """Trigger cooldown-protected, content-minimal reminders for stale drafts awaiting review."""
    ensure_role(auth.user, TRIAGE_ROLES)
    authorized_keys = get_authorized_project_keys(db, auth.user)
    summary = send_pending_approval_reminders(
        db,
        settings=settings,
        tenant_id=auth.user.tenant_id,
        project_keys=authorized_keys,
        min_age_hours=payload.min_age_hours,
        cooldown_hours=payload.cooldown_hours,
        dry_run=payload.dry_run,
        actor_user_id=auth.user.id,
    )
    return ReminderSendResponse(**summary.to_dict())


@router.get("/dashboard/metrics", response_model=DashboardMetricsResponse)
def dashboard_metrics(
    baseline_manual_minutes: float = Query(default=4.0, ge=0.5, le=120.0),
    hourly_rate_inr: float = Query(default=0.0, ge=0.0, le=50000.0),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> DashboardMetricsResponse:
    """Return measured approval latency, match acceptance, evidence validity, and estimated savings."""
    authorized = sorted(get_authorized_project_keys(db, user))
    if not authorized:
        return DashboardMetricsResponse(
            approvals_count=0,
            under_30s_count=0,
            ai_match_total=0,
            ai_match_accepted=0,
            evidence_items_total=0,
            evidence_valid_count=0,
            posted_count=0,
            pending_review_count=0,
            needs_issue_count=0,
            is_estimate=True,
            baseline_manual_minutes=round(baseline_manual_minutes, 2),
            estimated_minutes_saved=0.0,
            estimated_hours_saved=0.0,
            hourly_rate_inr=round(hourly_rate_inr, 2),
            estimated_value_saved_inr=0.0,
        )

    drafts = db.scalars(
        select(Draft).where(Draft.tenant_id == user.tenant_id, Draft.project_key.in_(authorized))
    ).all()
    draft_by_id = {d.id: d for d in drafts}
    posted_count = sum(1 for d in drafts if d.status == DraftState.POSTED.value)
    pending_review_count = sum(1 for d in drafts if d.status == DraftState.PENDING_REVIEW.value)
    needs_issue_count = sum(1 for d in drafts if d.status == DraftState.NEEDS_ISSUE.value)

    # Measured approval duration: prefer client-recorded active foreground review time
    # when present; fall back to wall-clock turnaround (approval.created_at - draft.created_at).
    approval_durations: list[float] = []
    active_review_count = 0
    fallback_turnaround_count = 0
    if draft_by_id:
        approvals = db.scalars(
            select(Approval)
            .where(
                Approval.tenant_id == user.tenant_id,
                Approval.decision == "APPROVED",
                Approval.draft_id.in_(list(draft_by_id.keys())),
            )
            .order_by(Approval.created_at.asc())
        ).all()
        seen_drafts: set[str] = set()
        for app_row in approvals:
            if app_row.draft_id in seen_drafts:
                continue
            seen_drafts.add(app_row.draft_id)
            if app_row.active_review_seconds is not None and app_row.active_review_seconds >= 0:
                approval_durations.append(float(app_row.active_review_seconds))
                active_review_count += 1
            else:
                draft = draft_by_id[app_row.draft_id]
                elapsed = (_ensure_utc(app_row.created_at) - _ensure_utc(draft.created_at)).total_seconds()
                if elapsed >= 0:
                    approval_durations.append(elapsed)
                    fallback_turnaround_count += 1

    if active_review_count > 0 and fallback_turnaround_count > 0:
        timing_source = "mixed"
    elif active_review_count > 0:
        timing_source = "active_review"
    elif fallback_turnaround_count > 0:
        timing_source = "queue_turnaround"
    else:
        timing_source = "none"

    approvals_count = len(approval_durations)
    median_sec = round(float(median(approval_durations)), 1) if approval_durations else None
    avg_sec = round(sum(approval_durations) / approvals_count, 1) if approval_durations else None
    under_30s_count = sum(1 for sec in approval_durations if sec <= 30.0)
    under_30s_rate = round((under_30s_count / approvals_count) * 100.0, 1) if approvals_count else None

    # AI match acceptance vs manual overrides
    override_draft_ids: set[str] = set()
    if draft_by_id:
        override_draft_ids = set(
            db.scalars(
                select(AuditEvent.entity_id).where(
                    AuditEvent.tenant_id == user.tenant_id,
                    AuditEvent.action.in_(("ISSUE_SELECTED", "ISSUE_CREATED")),
                    AuditEvent.entity_id.in_(list(draft_by_id.keys())),
                )
            ).all()
        )

    item_ids = [d.item_id for d in drafts if d.item_id]
    top_candidate_by_item: dict[str, str] = {}
    items_by_id: dict[str, ExtractedItem] = {}
    if item_ids:
        items = db.scalars(
            select(ExtractedItem).where(
                ExtractedItem.tenant_id == user.tenant_id,
                ExtractedItem.id.in_(item_ids),
            )
        ).all()
        items_by_id = {it.id: it for it in items}
        top_cands = db.scalars(
            select(IssueCandidate).where(
                IssueCandidate.tenant_id == user.tenant_id,
                IssueCandidate.item_id.in_(item_ids),
                IssueCandidate.rank == 1,
            )
        ).all()
        top_candidate_by_item = {c.item_id: c.issue_key for c in top_cands}

    evidence_items_total = len(items_by_id)
    evidence_valid_count = sum(1 for it in items_by_id.values() if it.evidence_valid)
    evidence_valid_rate = (
        round((evidence_valid_count / evidence_items_total) * 100.0, 1) if evidence_items_total else None
    )

    ai_match_total = 0
    ai_match_accepted = 0
    for d in drafts:
        if not d.item_id or not d.jira_issue_key:
            continue
        top_key = top_candidate_by_item.get(d.item_id)
        if not top_key:
            continue
        ai_match_total += 1
        if d.jira_issue_key == top_key and d.id not in override_draft_ids:
            ai_match_accepted += 1
    ai_match_acceptance_rate = (
        round((ai_match_accepted / ai_match_total) * 100.0, 1) if ai_match_total else None
    )

    # Derived savings estimate: subtract actual review time (capped at baseline) when measured
    avg_review_min = (avg_sec / 60.0) if avg_sec is not None else 0.5
    effective_net_minutes_per_post = max(0.0, baseline_manual_minutes - min(avg_review_min, baseline_manual_minutes))
    estimated_minutes_saved = round(posted_count * effective_net_minutes_per_post, 1)
    estimated_hours_saved = round(estimated_minutes_saved / 60.0, 2)
    estimated_value_saved_inr = round(estimated_hours_saved * hourly_rate_inr, 2)

    return DashboardMetricsResponse(
        approvals_count=approvals_count,
        active_review_count=active_review_count,
        timing_source=timing_source,
        median_approval_seconds=median_sec,
        avg_approval_seconds=avg_sec,
        under_30s_count=under_30s_count,
        under_30s_rate=under_30s_rate,
        ai_match_total=ai_match_total,
        ai_match_accepted=ai_match_accepted,
        ai_match_acceptance_rate=ai_match_acceptance_rate,
        evidence_items_total=evidence_items_total,
        evidence_valid_count=evidence_valid_count,
        evidence_valid_rate=evidence_valid_rate,
        posted_count=posted_count,
        pending_review_count=pending_review_count,
        needs_issue_count=needs_issue_count,
        is_estimate=True,
        baseline_manual_minutes=round(baseline_manual_minutes, 2),
        estimated_minutes_saved=estimated_minutes_saved,
        estimated_hours_saved=estimated_hours_saved,
        hourly_rate_inr=round(hourly_rate_inr, 2),
        estimated_value_saved_inr=estimated_value_saved_inr,
    )


@router.get("/users/me/export")
def export_my_personal_data(
    _rl: None = Depends(rate_limit_dependency("user_export", limit=5, window_seconds=60)),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Response:
    """Self-service GDPR JSON export strictly scoped to the authenticated user (never includes secrets)."""
    access_rows = db.scalars(
        select(ProjectAccess).where(
            ProjectAccess.tenant_id == user.tenant_id,
            ProjectAccess.user_id == user.id,
        )
    ).all()
    alias_rows = db.scalars(
        select(SpeakerAlias).where(
            SpeakerAlias.tenant_id == user.tenant_id,
            SpeakerAlias.user_id == user.id,
        )
    ).all()
    conn_rows = db.scalars(
        select(JiraConnection).where(
            JiraConnection.tenant_id == user.tenant_id,
            JiraConnection.user_id == user.id,
        )
    ).all()
    meeting_rows = db.scalars(
        select(Meeting)
        .where(Meeting.tenant_id == user.tenant_id, Meeting.created_by_user_id == user.id)
        .order_by(Meeting.created_at.desc())
        .limit(500)
    ).all()
    draft_rows = db.scalars(
        select(Draft)
        .where(
            Draft.tenant_id == user.tenant_id,
            or_(Draft.work_owner_user_id == user.id, Draft.reviewer_user_id == user.id),
        )
        .order_by(Draft.created_at.desc())
        .limit(500)
    ).all()
    approval_rows = db.scalars(
        select(Approval)
        .where(Approval.tenant_id == user.tenant_id, Approval.approver_user_id == user.id)
        .order_by(Approval.created_at.desc())
        .limit(500)
    ).all()
    audit_rows = db.scalars(
        select(AuditEvent)
        .where(AuditEvent.tenant_id == user.tenant_id, AuditEvent.actor_user_id == user.id)
        .order_by(AuditEvent.created_at.desc())
        .limit(500)
    ).all()

    record_audit_event(
        db,
        tenant_id=user.tenant_id,
        actor_user_id=user.id,
        action="USER_DATA_EXPORTED",
        entity_type="user",
        entity_id=user.id,
        metadata={"meetings": len(meeting_rows), "drafts": len(draft_rows), "approvals": len(approval_rows)},
    )
    db.commit()

    payload = {
        "exported_at": datetime.now(UTC).isoformat(),
        "schema_version": "1.0",
        "profile": {
            "id": user.id,
            "tenant_id": user.tenant_id,
            "email": user.email,
            "display_name": user.display_name,
            "role": user.role,
            "jira_account_id": user.jira_account_id,
            "is_active": user.is_active,
            "created_at": user.created_at.isoformat(),
        },
        "project_access": [
            {
                "project_key": r.project_key,
                "can_read": r.can_read,
                "can_approve": r.can_approve,
                "can_admin": r.can_admin,
                "is_project_lead": r.is_project_lead,
            }
            for r in access_rows
        ],
        "speaker_aliases": [
            {"alias_text": a.alias_text, "approved": a.approved, "created_at": a.created_at.isoformat()}
            for a in alias_rows
        ],
        "jira_connections": [
            {
                "id": c.id,
                "mode": c.mode,
                "scope": c.scope,
                "state": c.state,
                "site_name": c.site_name,
                "site_url": c.site_url,
                "selected_project_keys": list(c.selected_project_keys or []),
                "created_at": c.created_at.isoformat(),
            }
            for c in conn_rows
        ],
        "meetings_created": [
            {
                "id": m.id,
                "project_key": m.project_key,
                "title": m.title,
                "source_type": m.source_type,
                "created_at": m.created_at.isoformat(),
                "purged_at": m.purged_at.isoformat() if m.purged_at else None,
            }
            for m in meeting_rows
        ],
        "drafts_associated": [
            {
                "id": d.id,
                "meeting_id": d.meeting_id,
                "project_key": d.project_key,
                "jira_issue_key": d.jira_issue_key,
                "status": d.status,
                "posted_comment_id": d.posted_comment_id,
                "created_at": d.created_at.isoformat(),
                "posted_at": d.posted_at.isoformat() if d.posted_at else None,
            }
            for d in draft_rows
        ],
        "approvals_given": [
            {
                "id": a.id,
                "draft_id": a.draft_id,
                "revision_id": a.revision_id,
                "decision": a.decision,
                "active_review_seconds": a.active_review_seconds,
                "created_at": a.created_at.isoformat(),
            }
            for a in approval_rows
        ],
        "audit_events_by_me": [
            {
                "id": e.id,
                "action": e.action,
                "entity_type": e.entity_type,
                "entity_id": e.entity_id,
                "project_key": e.project_key,
                "outcome": e.outcome,
                "created_at": e.created_at.isoformat(),
            }
            for e in audit_rows
        ],
    }
    return Response(
        content=json.dumps(payload, indent=2),
        media_type="application/json",
        headers={
            "Content-Disposition": 'attachment; filename="talk-to-ticket-export.json"',
            "Cache-Control": "no-store",
        },
    )
