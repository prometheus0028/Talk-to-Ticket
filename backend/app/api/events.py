"""Authenticated Server-Sent Events (SSE) live stream, draft presence, and usage summary API."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, get_current_user, require_csrf
from app.core.errors import AppError
from app.core.policy import (
    AUDIT_READ_ROLES,
    ensure_project_access,
    ensure_role,
    ensure_same_tenant,
    get_authorized_project_keys,
)
from app.db.base import get_db
from app.db.models import Draft, User
from app.services.event_bus import event_bus
from app.services.rate_limiter import list_usage_summary

router = APIRouter(tags=["events"])


@router.get("/events/stream")
async def stream_live_events(
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> StreamingResponse:
    """Stream tenant- and project-scoped content-minimal live invalidation events."""
    project_keys = frozenset(get_authorized_project_keys(db, user))
    tenant_id = user.tenant_id
    # Release DB connection & SQLite read transaction immediately BEFORE starting the long-lived SSE stream.
    # Otherwise every open browser tab holds a DB lock/pool slot indefinitely (causing slow commits/purges).
    db.close()
    loop = asyncio.get_running_loop()
    queue = event_bus.subscribe(
        tenant_id=tenant_id,
        project_keys=project_keys,
        loop=loop,
    )

    async def _event_generator() -> AsyncIterator[str]:
        try:
            yield "event: connected\ndata: {\"ok\": true}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    ev = await asyncio.wait_for(queue.get(), timeout=20.0)
                    payload = json.dumps(ev.to_public_dict())
                    yield f"event: {ev.event_type}\ndata: {payload}\n\n"
                except TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            event_bus.unsubscribe(queue)

    return StreamingResponse(
        _event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/drafts/{draft_id}/presence")
def heartbeat_draft_presence(
    draft_id: str,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    """Record soft presence so teammates see who else is viewing/reviewing this draft."""
    draft = db.get(Draft, draft_id)
    if draft is None:
        raise AppError(code="DRAFT_NOT_FOUND", message="Draft not found.", status_code=status.HTTP_404_NOT_FOUND)
    ensure_same_tenant(auth.user, draft.tenant_id)
    ensure_project_access(db, auth.user, draft.project_key)
    viewers = event_bus.touch_presence(
        tenant_id=draft.tenant_id,
        draft_id=draft.id,
        user_id=auth.user.id,
        display_name=auth.user.display_name,
    )
    event_bus.publish(
        tenant_id=draft.tenant_id,
        event_type="presence.updated",
        entity_id=draft.id,
        project_key=draft.project_key,
    )
    return {"draft_id": draft.id, "viewers": viewers}


@router.get("/drafts/{draft_id}/presence")
def get_draft_presence(
    draft_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    draft = db.get(Draft, draft_id)
    if draft is None:
        raise AppError(code="DRAFT_NOT_FOUND", message="Draft not found.", status_code=status.HTTP_404_NOT_FOUND)
    ensure_same_tenant(user, draft.tenant_id)
    ensure_project_access(db, user, draft.project_key)
    viewers = event_bus.get_presence(tenant_id=draft.tenant_id, draft_id=draft.id)
    return {"draft_id": draft.id, "viewers": viewers}


@router.get("/usage/summary")
def get_usage_summary(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    """Return daily provider request counts and active 429 backoff windows for the tenant."""
    ensure_role(user, AUDIT_READ_ROLES)
    return {"items": list_usage_summary(db, tenant_id=user.tenant_id)}
