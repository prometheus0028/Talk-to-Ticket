"""Speech transcription discard/status endpoints (never approve or post to Jira)."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, get_current_user, require_csrf
from app.core.config import Settings, get_settings
from app.core.errors import AppError
from app.core.policy import ensure_project_access, ensure_same_tenant
from app.core.rate_limit import rate_limit_dependency
from app.db.base import get_db
from app.db.models import Meeting, MeetingFile, User
from app.schemas.meetings import MeetingFileResponse
from app.services.storage import get_storage_backend
from app.services.tts_adapter import TtsError, synthesize_azure_tts_mp3

router = APIRouter(prefix="/speech", tags=["speech"])


class TtsRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    voice: str | None = Field(default=None, max_length=80)


def _load_audio_file(db: Session, user: User, job_id: str) -> tuple[Meeting, MeetingFile]:
    mf = db.get(MeetingFile, job_id)
    if mf is None or mf.file_kind != "audio":
        raise AppError(
            code="TRANSCRIPTION_JOB_NOT_FOUND",
            message="Audio transcription job was not found.",
            status_code=status.HTTP_404_NOT_FOUND,
        )
    ensure_same_tenant(user, mf.tenant_id)
    meeting = db.get(Meeting, mf.meeting_id)
    if meeting is None:
        raise AppError(
            code="MEETING_NOT_FOUND",
            message="Meeting was not found.",
            status_code=status.HTTP_404_NOT_FOUND,
        )
    ensure_project_access(db, user, meeting.project_key)
    return meeting, mf


@router.get("/transcriptions/{job_id}", response_model=MeetingFileResponse)
def get_transcription_job(
    job_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MeetingFileResponse:
    _meeting, mf = _load_audio_file(db, user, job_id)
    return MeetingFileResponse(
        id=mf.id,
        meeting_id=mf.meeting_id,
        file_kind=mf.file_kind,
        source_order=mf.source_order,
        original_filename=mf.original_filename,
        detected_mime=mf.detected_mime,
        size_bytes=mf.size_bytes,
        sha256_hash=mf.sha256_hash,
        parse_status=mf.parse_status,
        parse_warnings=list(mf.parse_warnings or []),
        extracted_sections=list(mf.extracted_sections_json or []),
        page_count=mf.page_count,
        purged_at=mf.purged_at,
        created_at=mf.created_at,
    )


@router.delete("/transcriptions/{job_id}", status_code=status.HTTP_204_NO_CONTENT)
def discard_audio_recording(
    job_id: str,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> None:
    """Hard-delete raw uploaded/recorded audio file per user privacy discard request."""
    _meeting, mf = _load_audio_file(db, auth.user, job_id)
    if mf.storage_key:
        get_storage_backend(settings).delete(mf.storage_key)
        mf.storage_key = None
    mf.purged_at = datetime.now(UTC)
    mf.parse_status = "AUDIO_PURGED"
    db.commit()


@router.post("/tts")
def synthesize_speech(
    payload: TtsRequest,
    _rl: None = Depends(rate_limit_dependency("speech_tts", limit=30, window_seconds=60)),
    _auth: AuthContext = Depends(require_csrf),
    settings: Settings = Depends(get_settings),
) -> Response:
    """Read-only Azure AI Speech Neural TTS endpoint (returns MP3 bytes; never mutates Jira)."""
    try:
        audio_bytes = synthesize_azure_tts_mp3(
            settings=settings,
            text=payload.text,
            voice=payload.voice,
        )
    except TtsError as exc:
        http_status = status.HTTP_503_SERVICE_UNAVAILABLE if exc.code == "TTS_NOT_CONFIGURED" else 502
        if exc.code in ("TTS_EMPTY_TEXT", "TTS_INVALID_REGION"):
            http_status = status.HTTP_400_BAD_REQUEST
        raise AppError(
            code=exc.code,
            message=exc.message,
            status_code=http_status,
            next_action="Use built-in browser speech playback or check Azure Speech settings.",
        ) from exc
    return Response(content=audio_bytes, media_type="audio/mpeg")
