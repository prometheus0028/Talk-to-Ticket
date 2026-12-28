"""Append-only audit event recording with strict content/secret redaction."""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.core.logging import correlation_id_ctx, redact_value
from app.db.models import AuditEvent

_FORBIDDEN_META_KEYS = frozenset(
    {
        "transcript",
        "normalized_text",
        "source_text",
        "body_text",
        "adf_json",
        "access_token",
        "refresh_token",
        "client_secret",
        "password",
        "api_key",
        "authorization",
        "cookie",
    }
)


def sanitize_audit_metadata(metadata: dict[str, Any] | None) -> dict[str, Any]:
    """Strip full transcript/draft bodies and redact any secret-looking metadata fields."""
    if not metadata:
        return {}
    cleaned: dict[str, Any] = {}
    for k, v in metadata.items():
        key = str(k)
        if key.lower() in _FORBIDDEN_META_KEYS:
            cleaned[key] = "[REDACTED]"
        else:
            cleaned[key] = redact_value(v, key)
    return cleaned


def record_audit_event(
    db: Session,
    *,
    tenant_id: str,
    action: str,
    entity_type: str,
    entity_id: str,
    actor_user_id: str | None = None,
    actor_type: str = "user",
    project_key: str | None = None,
    revision_id: str | None = None,
    outcome: str = "success",
    metadata: dict[str, Any] | None = None,
) -> AuditEvent:
    """Append a single content-minimal audit record to the current transaction."""
    event = AuditEvent(
        tenant_id=tenant_id,
        actor_user_id=actor_user_id,
        actor_type=actor_type,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        project_key=project_key,
        revision_id=revision_id,
        outcome=outcome,
        correlation_id=correlation_id_ctx.get(),
        metadata_json=sanitize_audit_metadata(metadata),
    )
    db.add(event)
    db.flush()
    return event
