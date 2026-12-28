"""Deny-by-default authorization policy combining tenant, role, and project access."""

from __future__ import annotations

from collections.abc import Iterable

from fastapi import status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.db.models import ProjectAccess, User, UserRole

ADMIN_ROLES: frozenset[str] = frozenset({UserRole.PROJECT_ADMIN.value})
TRIAGE_ROLES: frozenset[str] = frozenset({UserRole.TEAM_LEAD.value, UserRole.PROJECT_ADMIN.value})
APPROVAL_ROLES: frozenset[str] = frozenset(
    {UserRole.WORK_OWNER.value, UserRole.TEAM_LEAD.value, UserRole.PROJECT_ADMIN.value}
)
AUDIT_READ_ROLES: frozenset[str] = frozenset(
    {UserRole.AUDITOR.value, UserRole.TEAM_LEAD.value, UserRole.PROJECT_ADMIN.value}
)


def ensure_interactive_user(user: User) -> None:
    """Deny system workers from interactive API usage."""
    if not user.is_active or user.role == UserRole.SYSTEM_WORKER.value:
        raise AppError(
            code="FORBIDDEN_ACCOUNT",
            message="This account is not permitted to perform interactive actions.",
            status_code=status.HTTP_403_FORBIDDEN,
        )


def ensure_role(user: User, allowed_roles: Iterable[str]) -> None:
    """Verify the authenticated user holds one of the allowed application roles."""
    if user.role not in set(allowed_roles):
        raise AppError(
            code="INSUFFICIENT_ROLE",
            message="Your role does not permit this action.",
            status_code=status.HTTP_403_FORBIDDEN,
            next_action="Contact a project administrator if you need elevated access.",
        )


def get_authorized_project_keys(db: Session, user: User) -> set[str]:
    """Return the exact set of Jira project keys granted to this user inside their tenant.

    NOTE: A global role (including project_admin or auditor) NEVER bypasses explicit
    project_access rows (R-02 / docs/01 §4).
    """
    rows = db.scalars(
        select(ProjectAccess.project_key).where(
            ProjectAccess.tenant_id == user.tenant_id,
            ProjectAccess.user_id == user.id,
            ProjectAccess.can_read.is_(True),
        )
    ).all()
    return {r.upper() for r in rows}


def ensure_project_access(
    db: Session,
    user: User,
    project_key: str,
    *,
    require_approve: bool = False,
    require_admin: bool = False,
) -> ProjectAccess:
    """Enforce tenant + explicit project_access membership."""
    normalized = project_key.strip().upper()
    access = db.scalar(
        select(ProjectAccess).where(
            ProjectAccess.tenant_id == user.tenant_id,
            ProjectAccess.user_id == user.id,
            ProjectAccess.project_key == normalized,
        )
    )
    if access is None or not access.can_read:
        raise AppError(
            code="PROJECT_ACCESS_DENIED",
            message=f"You do not have access to project {normalized}.",
            status_code=status.HTTP_403_FORBIDDEN,
            next_action="Request project membership from your workspace administrator.",
        )
    if require_approve and not access.can_approve:
        raise AppError(
            code="PROJECT_APPROVAL_DENIED",
            message=f"You do not have approval permission for project {normalized}.",
            status_code=status.HTTP_403_FORBIDDEN,
        )
    if require_admin and not access.can_admin:
        raise AppError(
            code="PROJECT_ADMIN_DENIED",
            message=f"You do not have admin permission for project {normalized}.",
            status_code=status.HTTP_403_FORBIDDEN,
        )
    return access


def ensure_same_tenant(user: User, resource_tenant_id: str) -> None:
    """Prevent cross-tenant resource reads or mutations (returns 404 to avoid ID probing)."""
    if user.tenant_id != resource_tenant_id:
        raise AppError(
            code="RESOURCE_NOT_FOUND",
            message="Requested resource was not found.",
            status_code=status.HTTP_404_NOT_FOUND,
        )
