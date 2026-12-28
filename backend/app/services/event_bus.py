"""Content-minimal live event bus & soft draft presence tracker for SSE broadcasting.

Events carry ONLY non-sensitive identifiers (tenant_id, project_key, event_type, entity_id, ts) —
never transcripts, draft bodies, emails, or tokens.
"""

from __future__ import annotations

import asyncio
import threading
import time
from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True)
class LiveEvent:
    tenant_id: str
    event_type: str
    entity_id: str
    project_key: str | None = None
    ts: float = 0.0

    def to_public_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data.pop("tenant_id", None)
        return data


class LiveEventBus:
    """Thread-safe async pub/sub bus (single-process default; swap for Redis/PG NOTIFY at multi-replica scale)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subscribers: list[tuple[str, frozenset[str], asyncio.AbstractEventLoop, asyncio.Queue[LiveEvent]]] = []
        self._presence: dict[tuple[str, str], dict[str, tuple[str, float]]] = {}

    def subscribe(
        self,
        *,
        tenant_id: str,
        project_keys: frozenset[str],
        loop: asyncio.AbstractEventLoop,
    ) -> asyncio.Queue[LiveEvent]:
        queue: asyncio.Queue[LiveEvent] = asyncio.Queue(maxsize=100)
        with self._lock:
            self._subscribers.append((tenant_id, project_keys, loop, queue))
        return queue

    def unsubscribe(self, queue: asyncio.Queue[LiveEvent]) -> None:
        with self._lock:
            self._subscribers = [s for s in self._subscribers if s[3] is not queue]

    def publish(
        self,
        *,
        tenant_id: str,
        event_type: str,
        entity_id: str,
        project_key: str | None = None,
    ) -> None:
        ev = LiveEvent(
            tenant_id=tenant_id,
            event_type=event_type,
            entity_id=entity_id,
            project_key=project_key.upper() if project_key else None,
            ts=time.time(),
        )
        with self._lock:
            targets = list(self._subscribers)
        for sub_tenant, sub_projects, loop, queue in targets:
            if sub_tenant != tenant_id:
                continue
            if ev.project_key and ev.project_key not in sub_projects:
                continue

            def _enqueue(q: asyncio.Queue[LiveEvent] = queue, item: LiveEvent = ev) -> None:
                if q.full():
                    try:
                        q.get_nowait()
                    except asyncio.QueueEmpty:
                        pass
                try:
                    q.put_nowait(item)
                except asyncio.QueueFull:
                    pass

            try:
                loop.call_soon_threadsafe(_enqueue)
            except RuntimeError:
                pass

    def touch_presence(
        self,
        *,
        tenant_id: str,
        draft_id: str,
        user_id: str,
        display_name: str,
        ttl_seconds: float = 45.0,
    ) -> list[dict[str, str]]:
        now = time.time()
        cutoff = now - ttl_seconds
        key = (tenant_id, draft_id)
        with self._lock:
            viewers = self._presence.setdefault(key, {})
            # Prune expired entries first.
            stale = [uid for uid, (_name, exp) in viewers.items() if exp < cutoff]
            for uid in stale:
                viewers.pop(uid, None)
            viewers[user_id] = (display_name, now)
            active = [{"user_id": uid, "display_name": name} for uid, (name, _ts) in viewers.items()]
        active.sort(key=lambda item: item["display_name"].lower())
        return active

    def get_presence(
        self,
        *,
        tenant_id: str,
        draft_id: str,
        ttl_seconds: float = 45.0,
    ) -> list[dict[str, str]]:
        cutoff = time.time() - ttl_seconds
        key = (tenant_id, draft_id)
        with self._lock:
            viewers = self._presence.get(key)
            if not viewers:
                return []
            stale = [uid for uid, (_name, exp) in viewers.items() if exp < cutoff]
            for uid in stale:
                viewers.pop(uid, None)
            active = [{"user_id": uid, "display_name": name} for uid, (name, _ts) in viewers.items()]
        active.sort(key=lambda item: item["display_name"].lower())
        return active


event_bus = LiveEventBus()
