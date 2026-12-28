"""Atlassian Personal Data Reporting API client & GDPR erasure/rectification handler.

Official endpoint for OAuth 2.0 (3LO) apps:
    POST https://api.atlassian.com/app/report-accounts/
    - Batches up to 90 accounts per request.
    - 204 No Content: no action needed.
    - 200 OK: returns accounts with status "closed" (erase PII) or "updated" (refresh PII).

CLI runner (for Azure Container Apps Job / cron scheduling):
    python -m app.services.personal_data_reporting [--tenant-id <id>]
"""

from __future__ import annotations

import argparse
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.crypto import TokenCipher, TokenEncryptionError
from app.core.logging import configure_logging, get_logger
from app.core.security import hash_password
from app.db.base import init_db_runtime
from app.db.models import (
    JiraConnection,
    JiraConnectionState,
    JiraIssueSnapshot,
    MeetingSpeakerMap,
    SpeakerAlias,
    Tenant,
    User,
)
from app.integrations.jira.oauth import OAuthError, refresh_access_token
from app.services.audit_service import record_audit_event
from app.services.rate_limiter import record_provider_usage

logger = get_logger(__name__)

ATLASSIAN_REPORT_ACCOUNTS_URL = "https://api.atlassian.com/app/report-accounts/"
_BATCH_SIZE = 90
_DELETED_EMAIL_DOMAIN = "@deleted.local"


class PersonalDataReportError(RuntimeError):
    """Typed error raised when reporting personal data to Atlassian fails."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        http_status: int | None = None,
        retry_after_seconds: int | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status
        self.retry_after_seconds = retry_after_seconds


@dataclass(frozen=True)
class PersonalDataReportSummary:
    tenant_id: str
    status: str  # COMPLETED | SKIPPED_NO_CONNECTION | SKIPPED_NO_ACCOUNTS | RATE_LIMITED
    checked: int
    batches: int
    closed_erased: int
    updated_refreshed: int
    updated_pending: int
    cycle_period_seconds: int | None = None
    retry_after_seconds: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "tenant_id": self.tenant_id,
            "status": self.status,
            "checked": self.checked,
            "batches": self.batches,
            "closed_erased": self.closed_erased,
            "updated_refreshed": self.updated_refreshed,
            "updated_pending": self.updated_pending,
            "cycle_period_seconds": self.cycle_period_seconds,
            "retry_after_seconds": self.retry_after_seconds,
        }


def _to_rfc3339_utc(dt: datetime | None) -> str:
    target = dt or datetime.now(UTC)
    if target.tzinfo is None:
        target = target.replace(tzinfo=UTC)
    return target.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _parse_int_header(value: str | None) -> int | None:
    if not value:
        return None
    try:
        parsed = int(value.strip())
        return parsed if parsed > 0 else None
    except ValueError:
        return None


def _get_valid_access_token(
    db: Session,
    conn: JiraConnection,
    settings: Settings,
) -> str:
    if not conn.access_token_encrypted:
        raise PersonalDataReportError(
            "REAUTH_REQUIRED",
            "Jira OAuth connection has no stored access token.",
            http_status=401,
        )
    cipher = TokenCipher(settings)
    now = datetime.now(UTC)
    expires = conn.token_expires_at
    if expires is not None and expires.tzinfo is None:
        expires = expires.replace(tzinfo=UTC)
    try:
        token = cipher.decrypt(conn.access_token_encrypted)
        if expires is not None and expires <= now + timedelta(seconds=60):
            if not conn.refresh_token_encrypted:
                raise PersonalDataReportError(
                    "TOKEN_EXPIRED",
                    "Jira OAuth access token expired and cannot be refreshed.",
                    http_status=401,
                )
            refreshed = refresh_access_token(
                settings=settings,
                refresh_token=cipher.decrypt(conn.refresh_token_encrypted),
            )
            token = str(refreshed["access_token"])
            conn.access_token_encrypted = cipher.encrypt(token)
            if refreshed.get("refresh_token"):
                conn.refresh_token_encrypted = cipher.encrypt(str(refreshed["refresh_token"]))
            conn.token_expires_at = now + timedelta(seconds=int(refreshed.get("expires_in", 3600)))
            db.flush()
        return token
    except (TokenEncryptionError, OAuthError) as exc:
        raise PersonalDataReportError(
            "REAUTH_REQUIRED",
            "Could not obtain a valid Atlassian OAuth token for personal data reporting.",
            http_status=401,
        ) from exc


def _erase_closed_user_pii(
    db: Session,
    *,
    user: User,
    account_id: str,
    actor_user_id: str | None,
) -> None:
    """Anonymize a closed Atlassian account while keeping FK integrity and audit_events intact."""
    user.display_name = "Former User"
    user.email = f"deleted-{user.id}{_DELETED_EMAIL_DOMAIN}"
    user.jira_account_id = None
    user.is_active = False
    user.password_hash = hash_password(secrets.token_urlsafe(32))

    # Remove personal speaker aliases and clear meeting speaker links.
    db.execute(delete(SpeakerAlias).where(SpeakerAlias.user_id == user.id))
    for sm in db.scalars(select(MeetingSpeakerMap).where(MeetingSpeakerMap.resolved_user_id == user.id)).all():
        sm.resolved_user_id = None

    # Wipe tokens on any personal Jira connections owned by this user.
    for pconn in db.scalars(
        select(JiraConnection).where(
            JiraConnection.tenant_id == user.tenant_id,
            JiraConnection.user_id == user.id,
            JiraConnection.scope == "personal",
        )
    ).all():
        pconn.access_token_encrypted = None
        pconn.refresh_token_encrypted = None
        pconn.webhook_secret_encrypted = None
        pconn.account_display_name = None
        pconn.account_email = None
        pconn.jira_account_id = None
        pconn.state = JiraConnectionState.DISCONNECTED.value

    # Scrub cached assignee identity fields on snapshots referencing this accountId.
    for snap in db.scalars(
        select(JiraIssueSnapshot).where(
            JiraIssueSnapshot.tenant_id == user.tenant_id,
            JiraIssueSnapshot.assignee_account_id == account_id,
        )
    ).all():
        snap.assignee_account_id = None
        snap.assignee_display_name = None

    record_audit_event(
        db,
        tenant_id=user.tenant_id,
        actor_user_id=actor_user_id,
        actor_type="user" if actor_user_id else "system_worker",
        action="PERSONAL_DATA_ACCOUNT_ERASED",
        entity_type="user",
        entity_id=user.id,
        metadata={"reason": "atlassian_account_closed"},
    )


def _refresh_updated_user_pii(
    http: httpx.Client,
    *,
    access_token: str,
    cloud_id: str | None,
    user: User,
    account_id: str,
    db: Session,
    actor_user_id: str | None,
) -> bool:
    """Refresh name/email from Jira Cloud /rest/api/3/user?accountId=...; return True if refreshed."""
    if not cloud_id:
        return False
    url = f"https://api.atlassian.com/ex/jira/{cloud_id}/rest/api/3/user"
    try:
        resp = http.get(
            url,
            params={"accountId": account_id},
            headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
        )
    except httpx.HTTPError:
        return False
    if resp.status_code >= 400:
        return False
    data = resp.json()
    if not isinstance(data, dict):
        return False
    new_name = str(data.get("displayName") or "").strip()
    new_email = str(data.get("emailAddress") or "").strip().lower()
    changed = False
    if new_name and user.display_name != new_name:
        user.display_name = new_name[:200]
        changed = True
    if new_email and "@" in new_email and user.email != new_email:
        conflict = db.scalar(
            select(User.id).where(User.tenant_id == user.tenant_id, User.email == new_email, User.id != user.id)
        )
        if conflict is None:
            user.email = new_email[:255]
            changed = True
    if changed:
        record_audit_event(
            db,
            tenant_id=user.tenant_id,
            actor_user_id=actor_user_id,
            actor_type="user" if actor_user_id else "system_worker",
            action="PERSONAL_DATA_ACCOUNT_REFRESHED",
            entity_type="user",
            entity_id=user.id,
            metadata={"reason": "atlassian_account_updated"},
        )
    return True


def report_and_reconcile_personal_data(
    db: Session,
    *,
    settings: Settings,
    tenant_id: str,
    connection: JiraConnection | None = None,
    actor_user_id: str | None = None,
    client: httpx.Client | None = None,
) -> PersonalDataReportSummary:
    """Report stored Atlassian accountIds in batches of 90 and apply closed/updated actions."""
    conn = connection
    if conn is None:
        conns = db.scalars(
            select(JiraConnection)
            .where(
                JiraConnection.tenant_id == tenant_id,
                JiraConnection.mode == "oauth_3lo",
                JiraConnection.state == JiraConnectionState.CONNECTED.value,
            )
            .order_by(JiraConnection.created_at.desc())
        ).all()
        conn = next((c for c in conns if c.scope == "workspace"), conns[0] if conns else None)

    if conn is None:
        return PersonalDataReportSummary(
            tenant_id=tenant_id,
            status="SKIPPED_NO_CONNECTION",
            checked=0,
            batches=0,
            closed_erased=0,
            updated_refreshed=0,
            updated_pending=0,
        )

    users = [
        u
        for u in db.scalars(
            select(User).where(
                User.tenant_id == tenant_id,
                User.jira_account_id.is_not(None),
            )
        ).all()
        if u.jira_account_id and not u.email.endswith(_DELETED_EMAIL_DOMAIN)
    ]
    if not users:
        return PersonalDataReportSummary(
            tenant_id=tenant_id,
            status="SKIPPED_NO_ACCOUNTS",
            checked=0,
            batches=0,
            closed_erased=0,
            updated_refreshed=0,
            updated_pending=0,
        )

    access_token = _get_valid_access_token(db, conn, settings)
    users_by_acct: dict[str, list[User]] = {}
    for u in users:
        if u.jira_account_id:
            users_by_acct.setdefault(u.jira_account_id, []).append(u)
    distinct_accts = list(users_by_acct.items())

    batches = 0
    closed_erased = 0
    updated_refreshed = 0
    updated_pending = 0
    cycle_period_seconds: int | None = None

    owns_client = client is None
    http = client or httpx.Client(timeout=settings.jira_request_timeout_seconds)
    try:
        for start in range(0, len(distinct_accts), _BATCH_SIZE):
            chunk = distinct_accts[start : start + _BATCH_SIZE]
            payload = {
                "accounts": [
                    {
                        "accountId": acct_id,
                        "updatedAt": _to_rfc3339_utc(max(u.created_at for u in grp)),
                    }
                    for acct_id, grp in chunk
                ]
            }
            batches += 1
            try:
                resp = http.post(
                    ATLASSIAN_REPORT_ACCOUNTS_URL,
                    json=payload,
                    headers={
                        "Authorization": f"Bearer {access_token}",
                        "Content-Type": "application/json",
                        "Accept": "application/json",
                    },
                )
            except httpx.HTTPError as exc:
                raise PersonalDataReportError(
                    "REPORT_API_UNAVAILABLE",
                    "Could not reach Atlassian Personal Data Reporting API.",
                    http_status=502,
                ) from exc

            cycle_header = _parse_int_header(resp.headers.get("Cycle-Period"))
            if cycle_header is not None:
                cycle_period_seconds = cycle_header

            if resp.status_code == 429:
                retry_after = _parse_int_header(resp.headers.get("Retry-After")) or 60
                record_provider_usage(
                    db,
                    tenant_id=tenant_id,
                    provider="jira",
                    rate_limited=True,
                    retry_after_seconds=retry_after,
                )
                db.commit()
                return PersonalDataReportSummary(
                    tenant_id=tenant_id,
                    status="RATE_LIMITED",
                    checked=start,
                    batches=batches,
                    closed_erased=closed_erased,
                    updated_refreshed=updated_refreshed,
                    updated_pending=updated_pending,
                    cycle_period_seconds=cycle_period_seconds,
                    retry_after_seconds=retry_after,
                )

            record_provider_usage(db, tenant_id=tenant_id, provider="jira")

            if resp.status_code == 204:
                continue
            if resp.status_code >= 400:
                raise PersonalDataReportError(
                    "REPORT_API_REJECTED",
                    f"Atlassian Personal Data Reporting API returned HTTP {resp.status_code}.",
                    http_status=resp.status_code,
                )

            body = resp.json() if resp.content else {}
            accounts = body.get("accounts", []) if isinstance(body, dict) else []
            for entry in accounts if isinstance(accounts, list) else []:
                if not isinstance(entry, dict):
                    continue
                acct_id = str(entry.get("accountId") or "").strip()
                acct_status = str(entry.get("status") or "").strip().lower()
                matched_users = users_by_acct.get(acct_id, [])
                if acct_status == "closed":
                    for u in matched_users:
                        _erase_closed_user_pii(db, user=u, account_id=acct_id, actor_user_id=actor_user_id)
                        closed_erased += 1
                elif acct_status == "updated":
                    for u in matched_users:
                        refreshed_ok = _refresh_updated_user_pii(
                            http,
                            access_token=access_token,
                            cloud_id=conn.cloud_id,
                            user=u,
                            account_id=acct_id,
                            db=db,
                            actor_user_id=actor_user_id,
                        )
                        if refreshed_ok:
                            updated_refreshed += 1
                        else:
                            updated_pending += 1
    finally:
        if owns_client:
            http.close()

    record_audit_event(
        db,
        tenant_id=tenant_id,
        actor_user_id=actor_user_id,
        actor_type="user" if actor_user_id else "system_worker",
        action="PERSONAL_DATA_REPORT_RUN",
        entity_type="tenant",
        entity_id=tenant_id,
        metadata={
            "checked": len(distinct_accts),
            "batches": batches,
            "closed_erased": closed_erased,
            "updated_refreshed": updated_refreshed,
            "updated_pending": updated_pending,
        },
    )
    db.commit()

    return PersonalDataReportSummary(
        tenant_id=tenant_id,
        status="COMPLETED",
        checked=len(distinct_accts),
        batches=batches,
        closed_erased=closed_erased,
        updated_refreshed=updated_refreshed,
        updated_pending=updated_pending,
        cycle_period_seconds=cycle_period_seconds,
    )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Run Atlassian Personal Data Reporting API check.")
    parser.add_argument("--tenant-id", default=None, help="Limit run to a single tenant UUID.")
    args = parser.parse_args(argv)

    configure_logging("INFO")
    settings = get_settings()
    _engine, factory = init_db_runtime(settings)
    with factory() as db:
        if args.tenant_id:
            tenant_ids = [args.tenant_id]
        else:
            tenant_ids = [t.id for t in db.scalars(select(Tenant)).all()]
        for tid in tenant_ids:
            try:
                summary = report_and_reconcile_personal_data(db, settings=settings, tenant_id=tid)
                logger.info("personal_data_report_completed", **summary.to_dict())
            except PersonalDataReportError as exc:
                logger.error("personal_data_report_failed", tenant_id=tid, error_code=exc.code)


if __name__ == "__main__":
    main()
