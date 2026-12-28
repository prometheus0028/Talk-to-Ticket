"""Configurable reviewer selection policy (strictly separate from work owner and Jira assignee)."""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import ProjectAccess, Tenant, User, UserRole


@dataclass(frozen=True)
class ReviewerDecision:
    reviewer_user_id: str | None
    reason: str
    flags: list[str] = field(default_factory=list)


def _user_can_approve_project(db: Session, tenant_id: str, user_id: str, project_key: str) -> bool:
    access = db.scalar(
        select(ProjectAccess).where(
            ProjectAccess.tenant_id == tenant_id,
            ProjectAccess.user_id == user_id,
            ProjectAccess.project_key == project_key.upper(),
            ProjectAccess.can_read.is_(True),
            ProjectAccess.can_approve.is_(True),
        )
    )
    return access is not None


def select_reviewer(
    db: Session,
    *,
    tenant: Tenant,
    project_key: str,
    designated_reviewer_id: str | None,
    work_owner_user_id: str | None,
    jira_assignee_account_id: str | None = None,
) -> ReviewerDecision:
    """Apply policy order and explain why reviewer was selected (or why unresolved)."""
    # 1. Explicit designated reviewer on meeting (if still authorized).
    if designated_reviewer_id:
        user = db.get(User, designated_reviewer_id)
        if (
            user is not None
            and user.tenant_id == tenant.id
            and user.is_active
            and _user_can_approve_project(db, tenant.id, user.id, project_key)
        ):
            if user.id != work_owner_user_id or tenant.allow_self_approval:
                return ReviewerDecision(
                    reviewer_user_id=user.id,
                    reason=f"Explicitly designated meeting reviewer ({user.display_name}).",
                )

    # 2. Work owner (when policy permits self-approval; default True).
    if work_owner_user_id and tenant.allow_self_approval:
        owner = db.get(User, work_owner_user_id)
        if (
            owner is not None
            and owner.is_active
            and _user_can_approve_project(db, tenant.id, owner.id, project_key)
        ):
            return ReviewerDecision(
                reviewer_user_id=owner.id,
                reason="Assigned to work owner (workspace allows self-approval).",
            )

    # 3. Project lead or team lead with approval permission (different from work owner if disallowed).
    lead_rows = db.scalars(
        select(ProjectAccess).where(
            ProjectAccess.tenant_id == tenant.id,
            ProjectAccess.project_key == project_key.upper(),
            ProjectAccess.can_approve.is_(True),
            ProjectAccess.is_project_lead.is_(True),
        )
    ).all()
    for pa in lead_rows:
        if not tenant.allow_self_approval and pa.user_id == work_owner_user_id:
            continue
        lead_user = db.get(User, pa.user_id)
        if lead_user is not None and lead_user.is_active:
            return ReviewerDecision(
                reviewer_user_id=lead_user.id,
                reason=f"Selected project lead ({lead_user.display_name}) per reviewer policy.",
            )

    # Fallback: any active team_lead / project_admin authorized to approve this project.
    all_approvers = db.scalars(
        select(ProjectAccess).where(
            ProjectAccess.tenant_id == tenant.id,
            ProjectAccess.project_key == project_key.upper(),
            ProjectAccess.can_approve.is_(True),
        )
    ).all()
    for pa in all_approvers:
        if not tenant.allow_self_approval and pa.user_id == work_owner_user_id:
            continue
        u = db.get(User, pa.user_id)
        if u is not None and u.is_active and u.role in (UserRole.TEAM_LEAD.value, UserRole.PROJECT_ADMIN.value):
            return ReviewerDecision(
                reviewer_user_id=u.id,
                reason=f"Selected authorized lead/admin ({u.display_name}) because self-approval is disabled.",
            )

    # 4. Optional Jira assignee fallback — strictly labeled and never promoted to work owner!
    if tenant.route_fallback_to_jira_assignee and jira_assignee_account_id:
        assignee_user = db.scalar(
            select(User).where(
                User.tenant_id == tenant.id,
                User.jira_account_id == jira_assignee_account_id,
                User.is_active.is_(True),
            )
        )
        if assignee_user is not None and _user_can_approve_project(db, tenant.id, assignee_user.id, project_key):
            return ReviewerDecision(
                reviewer_user_id=assignee_user.id,
                reason="routed to current Jira assignee (fallback; not verified work owner)",
                flags=["reviewer_is_assignee_fallback"],
            )

    return ReviewerDecision(
        reviewer_user_id=None,
        reason="No eligible reviewer available for this project; routed to triage.",
        flags=["reviewer_unresolved"],
    )
