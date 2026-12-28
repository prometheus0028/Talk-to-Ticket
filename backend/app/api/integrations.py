"""Optional meeting auto-capture API endpoints (Microsoft Teams, Zoom, Google Meet)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, get_current_user, require_csrf
from app.core.config import Settings, get_settings
from app.core.crypto import sha256_hex
from app.core.errors import AppError
from app.core.policy import TRIAGE_ROLES, ensure_project_access, ensure_role
from app.core.rate_limit import rate_limit_dependency
from app.db.base import get_db
from app.db.models import Meeting, Transcript, TranscriptTurn
from app.integrations.meetings.base import MeetingCaptureError, MeetingCaptureProvider
from app.integrations.meetings.google_meet_adapter import GoogleMeetCaptureAdapter
from app.integrations.meetings.teams_adapter import TeamsCaptureAdapter
from app.integrations.meetings.zoom_adapter import ZoomCaptureAdapter
from app.services.audit_service import record_audit_event
from app.services.jql_builder import validate_project_key
from app.services.transcript_parser import parse_plain_transcript, parse_vtt_or_srt

router = APIRouter(prefix="/integrations/meetings", tags=["meeting-integrations"])

CaptureProviderName = Literal["teams", "zoom", "google_meet"]


class ProviderStatusItem(BaseModel):
    provider: CaptureProviderName
    display_name: str
    configured: bool
    setup_hint: str


class MeetingCaptureStatusResponse(BaseModel):
    providers: list[ProviderStatusItem]


class MeetingSyncRequest(BaseModel):
    provider: CaptureProviderName
    project_key: str = Field(min_length=2, max_length=32)
    lookback_days: int = Field(default=7, ge=1, le=90)
    limit: int = Field(default=10, ge=1, le=30)


class SyncedMeetingSummary(BaseModel):
    id: str
    title: str
    external_meeting_id: str
    project_key: str
    turn_count: int


class MeetingSyncResponse(BaseModel):
    provider: CaptureProviderName
    project_key: str
    fetched: int
    imported: int
    skipped_duplicates: int
    meetings: list[SyncedMeetingSummary] = Field(default_factory=list)


def _build_provider(provider: CaptureProviderName, settings: Settings) -> MeetingCaptureProvider:
    if provider == "teams":
        return TeamsCaptureAdapter(settings)
    if provider == "zoom":
        return ZoomCaptureAdapter(settings)
    return GoogleMeetCaptureAdapter(settings)


@router.get("/status", response_model=MeetingCaptureStatusResponse)
def get_meeting_capture_status(
    _user: object = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
) -> MeetingCaptureStatusResponse:
    """Return non-secret configuration readiness for optional meeting auto-capture providers."""
    return MeetingCaptureStatusResponse(
        providers=[
            ProviderStatusItem(
                provider="teams",
                display_name="Microsoft Teams",
                configured=settings.has_teams_capture and bool(settings.teams_capture_organizer_user_id.strip()),
                setup_hint="Configure Microsoft Graph app credentials and Teams application access policy.",
            ),
            ProviderStatusItem(
                provider="zoom",
                display_name="Zoom",
                configured=settings.has_zoom_capture,
                setup_hint="Configure Zoom Server-to-Server OAuth credentials with cloud recording read scope.",
            ),
            ProviderStatusItem(
                provider="google_meet",
                display_name="Google Meet",
                configured=settings.has_gmeet_capture,
                setup_hint="Share the Meet Recordings Drive folder with a Google service account (read-only).",
            ),
        ]
    )


@router.post("/sync", response_model=MeetingSyncResponse)
def sync_external_meetings(
    payload: MeetingSyncRequest,
    _rl: None = Depends(rate_limit_dependency("meeting_capture_sync", limit=10, window_seconds=60)),
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> MeetingSyncResponse:
    """Pull recent transcripts from an enabled provider, deduplicate, and create draft-ready meetings."""
    ensure_role(auth.user, TRIAGE_ROLES)
    try:
        proj_key = validate_project_key(payload.project_key)
    except ValueError as exc:
        raise AppError(
            code="INVALID_PROJECT_KEY",
            message=str(exc),
            status_code=status.HTTP_400_BAD_REQUEST,
        ) from exc
    ensure_project_access(db, auth.user, proj_key)

    adapter = _build_provider(payload.provider, settings)
    since = datetime.now(UTC) - timedelta(days=payload.lookback_days)
    try:
        captured = adapter.fetch_recent_transcripts(since=since, limit=payload.limit)
    except MeetingCaptureError as exc:
        raise AppError(
            code=exc.code,
            message=exc.message,
            status_code=exc.http_status or status.HTTP_502_BAD_GATEWAY,
            retryable=exc.retryable,
            next_action="Verify provider credentials in server configuration and retry.",
        ) from exc

    imported_items: list[SyncedMeetingSummary] = []
    skipped_duplicates = 0

    for dto in captured:
        existing = db.scalar(
            select(Meeting.id).where(
                Meeting.tenant_id == auth.user.tenant_id,
                Meeting.external_provider == dto.provider,
                Meeting.external_meeting_id == dto.external_meeting_id,
            )
        )
        if existing is not None:
            skipped_duplicates += 1
            continue

        parsed = (
            parse_vtt_or_srt(dto.transcript_text)
            if dto.transcript_format == "vtt"
            else parse_plain_transcript(dto.transcript_text)
        )
        if not parsed.normalized_text.strip():
            continue

        meeting = Meeting(
            tenant_id=auth.user.tenant_id,
            project_key=proj_key,
            created_by_user_id=auth.user.id,
            title=dto.title[:280],
            meeting_date=dto.meeting_date,
            timezone="UTC",
            source_type=f"{dto.provider}_auto",
            external_provider=dto.provider,
            external_meeting_id=dto.external_meeting_id,
            attendees_json=list(dto.attendees),
            content_fingerprint=sha256_hex(parsed.normalized_text),
        )
        db.add(meeting)
        db.flush()

        transcript = Transcript(
            tenant_id=auth.user.tenant_id,
            meeting_id=meeting.id,
            source_kind="upload",
            normalized_text=parsed.normalized_text,
            diarization_confirmed=False,
            warnings=list(parsed.warnings),
        )
        db.add(transcript)
        db.flush()

        for t in parsed.turns:
            db.add(
                TranscriptTurn(
                    tenant_id=auth.user.tenant_id,
                    transcript_id=transcript.id,
                    turn_index=t.turn_index,
                    speaker_label=t.speaker_label,
                    text=t.text,
                    start_time_label=t.start_time_label,
                    end_time_label=t.end_time_label,
                    start_offset=t.start_offset,
                    end_offset=t.end_offset,
                    page_number=t.page_number,
                    section_heading=t.section_heading,
                    table_ref=t.table_ref,
                    confidence=t.confidence,
                )
            )
        imported_items.append(
            SyncedMeetingSummary(
                id=meeting.id,
                title=meeting.title,
                external_meeting_id=dto.external_meeting_id,
                project_key=proj_key,
                turn_count=len(parsed.turns),
            )
        )

    record_audit_event(
        db,
        tenant_id=auth.user.tenant_id,
        actor_user_id=auth.user.id,
        action="MEETINGS_AUTO_SYNCED",
        entity_type="tenant",
        entity_id=auth.user.tenant_id,
        project_key=proj_key,
        metadata={
            "provider": payload.provider,
            "fetched": len(captured),
            "imported": len(imported_items),
            "skipped_duplicates": skipped_duplicates,
        },
    )
    db.commit()

    return MeetingSyncResponse(
        provider=payload.provider,
        project_key=proj_key,
        fetched=len(captured),
        imported=len(imported_items),
        skipped_duplicates=skipped_duplicates,
        meetings=imported_items,
    )
