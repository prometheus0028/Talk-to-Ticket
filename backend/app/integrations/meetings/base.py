"""Shared contract for optional HTTPS meeting auto-capture providers."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol


class MeetingCaptureError(RuntimeError):
    """Typed error raised when an external meeting transcript sync fails."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        http_status: int | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status
        self.retryable = retryable


@dataclass(frozen=True)
class CapturedMeetingDTO:
    provider: str  # teams | zoom | google_meet
    external_meeting_id: str
    title: str
    transcript_text: str
    transcript_format: str = "vtt"  # vtt | txt
    meeting_date: datetime | None = None
    attendees: list[str] = field(default_factory=list)


class MeetingCaptureProvider(Protocol):
    provider_name: str

    def is_configured(self) -> bool: ...

    def fetch_recent_transcripts(
        self,
        *,
        since: datetime,
        limit: int = 10,
    ) -> list[CapturedMeetingDTO]: ...
