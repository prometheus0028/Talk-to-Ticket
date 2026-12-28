"""Signed incoming Jira webhook receiver for real-time issue snapshot freshness."""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Header, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.crypto import TokenCipher, TokenEncryptionError, sha256_hex
from app.core.errors import AppError
from app.core.rate_limit import rate_limit_dependency
from app.db.base import get_db
from app.db.models import JiraConnection, JiraIssueSnapshot, WebhookEvent
from app.services.audit_service import record_audit_event
from app.services.event_bus import event_bus

router = APIRouter(prefix="/webhooks", tags=["webhooks"])


def _verify_hmac_signature(raw_body: bytes, secret: str, signature_header: str | None) -> bool:
    if not signature_header:
        return False
    provided = signature_header.strip()
    if provided.lower().startswith("sha256="):
        provided = provided[7:]
    expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.lower(), provided.lower())


def _parse_jira_timestamp(raw: Any) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    if text.endswith("+0000"):
        text = text[:-5] + "+00:00"
    elif text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    except ValueError:
        return None


@router.post("/jira/{connection_id}")
async def receive_jira_webhook(
    connection_id: str,
    request: Request,
    x_hub_signature: str | None = Header(default=None, alias="X-Hub-Signature"),
    x_atlassian_webhook_identifier: str | None = Header(default=None, alias="X-Atlassian-Webhook-Identifier"),
    _rl: None = Depends(rate_limit_dependency("jira_webhook", limit=120, window_seconds=60)),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict[str, object]:
    """Verify HMAC-SHA256 signature, deduplicate delivery, update snapshot, and broadcast live SSE."""
    conn = db.get(JiraConnection, connection_id)
    if conn is None or not conn.webhook_secret_encrypted:
        raise AppError(
            code="WEBHOOK_UNAUTHORIZED",
            message="Webhook secret is not configured for this connection.",
            status_code=status.HTTP_401_UNAUTHORIZED,
        )
    cipher = TokenCipher(settings)
    try:
        secret = cipher.decrypt(conn.webhook_secret_encrypted)
    except TokenEncryptionError as exc:
        raise AppError(
            code="WEBHOOK_SECRET_INVALID",
            message="Stored webhook secret could not be verified.",
            status_code=status.HTTP_401_UNAUTHORIZED,
        ) from exc

    raw_body = await request.body()
    if not _verify_hmac_signature(raw_body, secret, x_hub_signature):
        raise AppError(
            code="INVALID_WEBHOOK_SIGNATURE",
            message="Webhook HMAC signature verification failed.",
            status_code=status.HTTP_401_UNAUTHORIZED,
        )

    try:
        payload: dict[str, Any] = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AppError(
            code="INVALID_WEBHOOK_PAYLOAD",
            message="Webhook payload must be valid JSON.",
            status_code=status.HTTP_400_BAD_REQUEST,
        ) from exc

    event_type = str(payload.get("webhookEvent", "unknown")).strip()[:100]
    event_id = (
        (x_atlassian_webhook_identifier or "").strip()
        or str(payload.get("timestamp", "")) + ":" + sha256_hex(raw_body.decode("utf-8", errors="replace"))[:16]
    )[:128]

    existing = db.scalar(select(WebhookEvent).where(WebhookEvent.event_id == event_id))
    if existing is not None:
        return {"accepted": True, "duplicate": True, "event_id": event_id}

    issue_obj = payload.get("issue") if isinstance(payload.get("issue"), dict) else None
    issue_key: str | None = None
    project_key: str | None = None
    summary_text = ""

    if issue_obj is not None:
        raw_key = str(issue_obj.get("key", "")).strip().upper()
        raw_fields = issue_obj.get("fields")
        fields: dict[str, Any] = raw_fields if isinstance(raw_fields, dict) else {}
        if raw_key and "-" in raw_key:
            issue_key = raw_key
            raw_proj = fields.get("project")
            proj_obj: dict[str, Any] = raw_proj if isinstance(raw_proj, dict) else {}
            project_key = str(proj_obj.get("key", raw_key.split("-", 1)[0])).strip().upper()
            summary_text = str(fields.get("summary", ""))[:500]
            raw_status = fields.get("status")
            status_obj: dict[str, Any] = raw_status if isinstance(raw_status, dict) else {}
            raw_assignee = fields.get("assignee")
            assignee_obj: dict[str, Any] = raw_assignee if isinstance(raw_assignee, dict) else {}
            remote_updated = _parse_jira_timestamp(fields.get("updated")) or datetime.now(UTC)
            is_deleted = event_type == "jira:issue_deleted"

            snap = db.scalar(
                select(JiraIssueSnapshot).where(
                    JiraIssueSnapshot.tenant_id == conn.tenant_id,
                    JiraIssueSnapshot.project_key == project_key,
                    JiraIssueSnapshot.issue_key == issue_key,
                )
            )
            if snap is None:
                snap = JiraIssueSnapshot(
                    tenant_id=conn.tenant_id,
                    project_key=project_key,
                    issue_key=issue_key,
                    summary=summary_text or issue_key,
                    status_name=str(status_obj.get("name", "Unknown")),
                    assignee_account_id=(
                        str(assignee_obj.get("accountId")) if assignee_obj.get("accountId") else None
                    ),
                    assignee_display_name=(
                        str(assignee_obj.get("displayName")) if assignee_obj.get("displayName") else None
                    ),
                    remote_updated_at=remote_updated,
                    is_deleted_remote=is_deleted,
                    fetched_at=datetime.now(UTC),
                )
                db.add(snap)
            else:
                if summary_text:
                    snap.summary = summary_text
                if status_obj.get("name"):
                    snap.status_name = str(status_obj["name"])
                if "assignee" in fields:
                    snap.assignee_account_id = (
                        str(assignee_obj.get("accountId")) if assignee_obj.get("accountId") else None
                    )
                    snap.assignee_display_name = (
                        str(assignee_obj.get("displayName")) if assignee_obj.get("displayName") else None
                    )
                snap.remote_updated_at = remote_updated
                snap.is_deleted_remote = is_deleted
                snap.fetched_at = datetime.now(UTC)

    wh_row = WebhookEvent(
        tenant_id=conn.tenant_id,
        connection_id=conn.id,
        event_id=event_id,
        event_type=event_type,
        issue_key=issue_key,
        status="PROCESSED",
        summary=summary_text[:300],
        processed_at=datetime.now(UTC),
    )
    db.add(wh_row)
    record_audit_event(
        db,
        tenant_id=conn.tenant_id,
        actor_user_id=None,
        actor_type="system_worker",
        action="JIRA_WEBHOOK_PROCESSED",
        entity_type="jira_connection",
        entity_id=conn.id,
        project_key=project_key,
        metadata={"event_type": event_type, "issue_key": issue_key or ""},
    )
    db.commit()

    event_bus.publish(
        tenant_id=conn.tenant_id,
        event_type="jira.issue_updated",
        entity_id=issue_key or conn.id,
        project_key=project_key,
    )
    return {
        "accepted": True,
        "duplicate": False,
        "event_id": event_id,
        "event_type": event_type,
        "issue_key": issue_key,
    }
