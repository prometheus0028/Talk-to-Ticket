"""Meetings, MoM/transcript uploads, parsing preview, transcript edits, and speaker mapping API."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, File, Form, Header, Query, Response, UploadFile, status
from sqlalchemy import delete, func, insert, select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.api.deps import AuthContext, get_current_user, require_csrf
from app.core.config import Settings, get_settings
from app.core.crypto import sha256_hex
from app.core.errors import AppError
from app.core.policy import TRIAGE_ROLES, ensure_project_access, ensure_same_tenant, get_authorized_project_keys
from app.core.rate_limit import rate_limit_dependency
from app.db.base import get_db
from app.db.models import (
    Draft,
    ExtractedItem,
    JiraConnection,
    Meeting,
    MeetingFile,
    MeetingSpeakerMap,
    ProcessingRun,
    Transcript,
    TranscriptTurn,
    User,
)
from app.schemas.meetings import (
    MeetingCreateRequest,
    MeetingDetailResponse,
    MeetingFileResponse,
    MeetingResponse,
    SpeakerMappingResponse,
    SpeakerMappingUpdateRequest,
    TranscriptionJobResponse,
    TranscriptResponse,
    TranscriptTurnResponse,
    TranscriptUpdateRequest,
)
from app.services.audit_service import record_audit_event
from app.services.jql_builder import normalize_spoken_issue_keys, validate_project_key
from app.services.malware_scanner import MalwareScanError, scan_bytes_for_malware
from app.services.mom_parser import parse_document_bytes
from app.services.owner_resolver import suggest_speakers_from_introductions
from app.services.storage import StorageSecurityError, get_storage_backend
from app.services.stt_adapter import TranscriptionError, transcribe_audio_bytes
from app.services.transcript_parser import parse_plain_transcript
from app.services.upload_guard import UploadValidationError, validate_upload

router = APIRouter(prefix="/meetings", tags=["meetings"])

_UPLOAD_CHUNK_BYTES = 1024 * 1024  # 1 MiB


async def _read_upload_bounded(file: UploadFile, max_bytes: int) -> bytes:
    """Read an uploaded file in 1 MiB chunks, failing fast once size exceeds max_bytes."""
    limit = max_bytes + 1
    buf = bytearray()
    while len(buf) < limit:
        chunk = await file.read(min(_UPLOAD_CHUNK_BYTES, limit - len(buf)))
        if not chunk:
            break
        buf.extend(chunk)
    return bytes(buf)


def _load_authorized_meeting(db: Session, user: User, meeting_id: str) -> Meeting:
    meeting = db.get(Meeting, meeting_id)
    if meeting is None:
        raise AppError(
            code="MEETING_NOT_FOUND",
            message="Meeting was not found.",
            status_code=status.HTTP_404_NOT_FOUND,
        )
    ensure_same_tenant(user, meeting.tenant_id)
    ensure_project_access(db, user, meeting.project_key)
    return meeting


def _file_to_response(f: MeetingFile) -> MeetingFileResponse:
    return MeetingFileResponse(
        id=f.id,
        meeting_id=f.meeting_id,
        file_kind=f.file_kind,
        source_order=f.source_order,
        original_filename=f.original_filename,
        detected_mime=f.detected_mime,
        size_bytes=f.size_bytes,
        sha256_hash=f.sha256_hash,
        parse_status=f.parse_status,
        parse_warnings=list(f.parse_warnings or []),
        extracted_sections=list(f.extracted_sections_json or []),
        page_count=f.page_count,
        purged_at=f.purged_at,
        created_at=f.created_at,
    )


def _transcript_to_response(db: Session, tr: Transcript) -> TranscriptResponse:
    turns = db.scalars(
        select(TranscriptTurn)
        .where(TranscriptTurn.transcript_id == tr.id)
        .order_by(TranscriptTurn.turn_index.asc())
    ).all()
    return TranscriptResponse(
        id=tr.id,
        meeting_id=tr.meeting_id,
        source_kind=tr.source_kind,
        parser_version=tr.parser_version,
        normalized_text=tr.normalized_text,
        language=tr.language,
        transcription_provider=tr.transcription_provider,
        diarization_confirmed=tr.diarization_confirmed,
        confidence_avg=tr.confidence_avg,
        warnings=list(tr.warnings or []),
        purged_at=tr.purged_at,
        turns=[
            TranscriptTurnResponse(
                id=t.id,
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
            for t in turns
        ],
    )


def _batch_meeting_summaries(db: Session, meetings: list[Meeting]) -> list[MeetingResponse]:
    """Build MeetingResponse summaries with constant query count (avoids N+1 per-meeting queries)."""
    if not meetings:
        return []
    meeting_ids = [m.id for m in meetings]

    file_counts: dict[str, int] = {
        mid: int(cnt)
        for mid, cnt in db.execute(
            select(MeetingFile.meeting_id, func.count(MeetingFile.id))
            .where(MeetingFile.meeting_id.in_(meeting_ids))
            .group_by(MeetingFile.meeting_id)
        ).all()
    }
    transcript_ids: set[str] = set(
        db.scalars(
            select(Transcript.meeting_id).where(Transcript.meeting_id.in_(meeting_ids))
        ).all()
    )
    latest_run_by_meeting: dict[str, str] = {}
    for mid, state in db.execute(
        select(ProcessingRun.meeting_id, ProcessingRun.state)
        .where(ProcessingRun.meeting_id.in_(meeting_ids))
        .order_by(ProcessingRun.created_at.desc())
    ).all():
        if mid not in latest_run_by_meeting:
            latest_run_by_meeting[mid] = state

    # Batch duplicate content_fingerprint lookups scoped by tenant_id.
    fps = {m.content_fingerprint for m in meetings if m.content_fingerprint}
    tenant_ids = {m.tenant_id for m in meetings}
    dups_by_key: dict[tuple[str, str, str], list[str]] = {}
    if fps:
        for other_id, tid, pkey, fp in db.execute(
            select(Meeting.id, Meeting.tenant_id, Meeting.project_key, Meeting.content_fingerprint).where(
                Meeting.tenant_id.in_(sorted(tenant_ids)),
                Meeting.content_fingerprint.in_(sorted(fps)),
            )
        ).all():
            if fp is not None:
                dups_by_key.setdefault((tid, pkey, fp), []).append(other_id)

    results: list[MeetingResponse] = []
    for meeting in meetings:
        dup_ids = (
            [
                oid
                for oid in dups_by_key.get(
                    (meeting.tenant_id, meeting.project_key, meeting.content_fingerprint), []
                )
                if oid != meeting.id
            ]
            if meeting.content_fingerprint
            else []
        )
        results.append(
            MeetingResponse(
                id=meeting.id,
                tenant_id=meeting.tenant_id,
                project_key=meeting.project_key,
                connection_id=meeting.connection_id,
                created_by_user_id=meeting.created_by_user_id,
                designated_reviewer_id=meeting.designated_reviewer_id,
                title=meeting.title,
                meeting_date=meeting.meeting_date,
                timezone=meeting.timezone,
                source_type=meeting.source_type,
                attendees=list(meeting.attendees_json or []),
                summary_text=meeting.summary_text,
                content_fingerprint=meeting.content_fingerprint,
                duplicate_meeting_ids=dup_ids,
                duplicate_acknowledged=meeting.duplicate_acknowledged,
                legal_hold=meeting.legal_hold,
                purged_at=meeting.purged_at,
                is_demo=meeting.is_demo,
                file_count=file_counts.get(meeting.id, 0),
                has_transcript=meeting.id in transcript_ids,
                latest_run_state=latest_run_by_meeting.get(meeting.id),
                created_at=meeting.created_at,
                updated_at=meeting.updated_at,
            )
        )
    return results


def _meeting_to_summary(db: Session, meeting: Meeting) -> MeetingResponse:
    return _batch_meeting_summaries(db, [meeting])[0]


def _replace_transcript(
    db: Session,
    *,
    meeting: Meeting,
    source_kind: str,
    normalized_text: str,
    turns_data: list[dict[str, Any]],
    warnings: list[str],
    language: str | None = None,
    transcription_provider: str | None = None,
    transcription_job_id: str | None = None,
    diarization_confirmed: bool = True,
    confidence_avg: float | None = None,
) -> Transcript:
    tr = db.scalar(select(Transcript).where(Transcript.meeting_id == meeting.id))
    if tr is None:
        tr = Transcript(
            tenant_id=meeting.tenant_id,
            meeting_id=meeting.id,
            source_kind=source_kind,
            normalized_text=normalized_text,
            warnings=warnings,
            language=language,
            transcription_provider=transcription_provider,
            transcription_job_id=transcription_job_id,
            diarization_confirmed=diarization_confirmed,
            confidence_avg=confidence_avg,
        )
        db.add(tr)
        db.flush()
    else:
        tr.source_kind = source_kind
        tr.normalized_text = normalized_text
        tr.warnings = warnings
        tr.language = language
        tr.transcription_provider = transcription_provider
        tr.transcription_job_id = transcription_job_id
        tr.diarization_confirmed = diarization_confirmed
        tr.confidence_avg = confidence_avg
        db.execute(delete(TranscriptTurn).where(TranscriptTurn.transcript_id == tr.id))
        db.flush()

    if turns_data:
        db.execute(
            insert(TranscriptTurn),
            [
                {
                    "id": str(uuid.uuid4()),
                    "tenant_id": meeting.tenant_id,
                    "transcript_id": tr.id,
                    **td,
                }
                for td in turns_data
            ],
        )
    meeting.content_fingerprint = sha256_hex(normalized_text.strip().lower()) if normalized_text.strip() else None
    db.flush()
    return tr


@router.post("", response_model=MeetingResponse, status_code=status.HTTP_201_CREATED)
def create_meeting(
    payload: MeetingCreateRequest,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> MeetingResponse:
    try:
        proj_key = validate_project_key(payload.project_key)
    except ValueError as exc:
        raise AppError(
            code="INVALID_PROJECT_KEY",
            message=str(exc),
            status_code=status.HTTP_400_BAD_REQUEST,
        ) from exc
    ensure_project_access(db, auth.user, proj_key)
    if payload.connection_id:
        conn = db.get(JiraConnection, payload.connection_id)
        if conn is None or conn.tenant_id != auth.user.tenant_id:
            raise AppError(
                code="CONNECTION_NOT_FOUND",
                message="Selected Jira connection was not found in this workspace.",
                status_code=status.HTTP_404_NOT_FOUND,
            )
        if conn.mode == "oauth_3lo" and conn.scope != "workspace" and conn.user_id != auth.user.id:
            raise AppError(
                code="CONNECTION_ACCESS_DENIED",
                message="You cannot link another user's personal Jira connection.",
                status_code=status.HTTP_403_FORBIDDEN,
            )
    if payload.designated_reviewer_id:
        reviewer = db.get(User, payload.designated_reviewer_id)
        if reviewer is None or reviewer.tenant_id != auth.user.tenant_id or not reviewer.is_active:
            raise AppError(
                code="INVALID_REVIEWER",
                message="Designated reviewer was not found in this workspace.",
                status_code=status.HTTP_400_BAD_REQUEST,
            )
    meeting = Meeting(
        tenant_id=auth.user.tenant_id,
        project_key=proj_key,
        connection_id=payload.connection_id,
        created_by_user_id=auth.user.id,
        designated_reviewer_id=payload.designated_reviewer_id,
        title=payload.title.strip(),
        meeting_date=payload.meeting_date,
        timezone=payload.timezone.strip() or "UTC",
        source_type=payload.source_type,
        attendees_json=[a.strip() for a in payload.attendees if a.strip()],
    )
    db.add(meeting)
    db.flush()
    record_audit_event(
        db,
        tenant_id=auth.user.tenant_id,
        actor_user_id=auth.user.id,
        action="MEETING_CREATED",
        entity_type="meeting",
        entity_id=meeting.id,
        project_key=proj_key,
        metadata={"source_type": payload.source_type},
    )
    db.commit()
    db.refresh(meeting)
    return _meeting_to_summary(db, meeting)


@router.get("", response_model=list[MeetingResponse])
def list_meetings(
    project_key: str | None = Query(default=None, max_length=32),
    q: str | None = Query(default=None, max_length=120),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=25, ge=1, le=100),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[MeetingResponse]:
    authorized = get_authorized_project_keys(db, user)
    if not authorized:
        return []
    stmt = select(Meeting).where(
        Meeting.tenant_id == user.tenant_id,
        Meeting.project_key.in_(sorted(authorized)),
    )
    if project_key:
        norm = project_key.strip().upper()
        if norm not in authorized:
            raise AppError(
                code="PROJECT_ACCESS_DENIED",
                message=f"You do not have access to project {norm}.",
                status_code=status.HTTP_403_FORBIDDEN,
            )
        stmt = stmt.where(Meeting.project_key == norm)
    if q and q.strip():
        escaped = q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        stmt = stmt.where(Meeting.title.ilike(f"%{escaped}%", escape="\\"))
    rows = db.scalars(stmt.order_by(Meeting.created_at.desc()).offset(offset).limit(limit)).all()
    return _batch_meeting_summaries(db, list(rows))


@router.get("/{meeting_id}", response_model=MeetingDetailResponse)
def get_meeting(
    meeting_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MeetingDetailResponse:
    meeting = _load_authorized_meeting(db, user, meeting_id)
    summary = _meeting_to_summary(db, meeting)
    files = db.scalars(
        select(MeetingFile)
        .where(MeetingFile.meeting_id == meeting.id)
        .order_by(MeetingFile.source_order.asc(), MeetingFile.created_at.asc())
    ).all()
    tr = db.scalar(select(Transcript).where(Transcript.meeting_id == meeting.id))
    sp_maps = db.scalars(select(MeetingSpeakerMap).where(MeetingSpeakerMap.meeting_id == meeting.id)).all()
    return MeetingDetailResponse(
        **summary.model_dump(),
        files=[_file_to_response(f) for f in files],
        transcript=_transcript_to_response(db, tr) if tr is not None else None,
        speaker_maps=[
            SpeakerMappingResponse(
                speaker_label=s.speaker_label,
                resolved_user_id=s.resolved_user_id,
                confirmed=s.confirmed,
            )
            for s in sp_maps
        ],
    )


@router.post("/{meeting_id}/files", response_model=MeetingFileResponse, status_code=status.HTTP_201_CREATED)
async def upload_meeting_file(
    meeting_id: str,
    file: UploadFile = File(...),
    file_kind: str = Form(default="mom"),
    source_order: int = Form(default=0),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    _rl: None = Depends(rate_limit_dependency("meeting_upload", limit=30, window_seconds=60)),
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> MeetingFileResponse:
    meeting = _load_authorized_meeting(db, auth.user, meeting_id)
    if idempotency_key:
        existing = db.scalar(
            select(MeetingFile).where(
                MeetingFile.meeting_id == meeting.id,
                MeetingFile.idempotency_key == idempotency_key,
            )
        )
        if existing is not None:
            return _file_to_response(existing)

    data = await _read_upload_bounded(file, settings.max_upload_bytes)
    try:
        validated = validate_upload(
            filename=file.filename or "upload",
            content_type=file.content_type,
            data=data,
            file_kind=file_kind,
            settings=settings,
        )
    except UploadValidationError as exc:
        raise AppError(
            code=exc.code,
            message=exc.message,
            status_code=status.HTTP_400_BAD_REQUEST,
            next_action=exc.next_action,
        ) from exc

    try:
        scan_result = await run_in_threadpool(scan_bytes_for_malware, settings, data)
    except MalwareScanError as exc:
        raise AppError(
            code=exc.code,
            message=exc.message,
            status_code=exc.status_code,
            next_action="Remove any suspicious content or contact your security administrator.",
        ) from exc

    storage = get_storage_backend(settings)
    storage_key = storage.save_bytes(
        category="audio" if validated.file_kind == "audio" else "docs",
        extension=validated.extension,
        data=data,
    )
    record = MeetingFile(
        tenant_id=meeting.tenant_id,
        meeting_id=meeting.id,
        file_kind=validated.file_kind,
        source_order=source_order,
        original_filename=validated.sanitized_filename,
        detected_mime=validated.detected_mime,
        size_bytes=validated.size_bytes,
        sha256_hash=sha256_hex(data),
        idempotency_key=idempotency_key,
        storage_key=storage_key,
        parse_status="UPLOADED",
        parse_warnings=[scan_result.warning] if scan_result.warning else [],
        audio_retention_expires_at=(
            datetime.now(UTC) + timedelta(hours=settings.retention_raw_audio_hours)
            if validated.file_kind == "audio"
            else None
        ),
    )
    db.add(record)
    db.flush()
    record_audit_event(
        db,
        tenant_id=meeting.tenant_id,
        actor_user_id=auth.user.id,
        action="FILE_UPLOADED",
        entity_type="meeting_file",
        entity_id=record.id,
        project_key=meeting.project_key,
        metadata={"file_kind": record.file_kind, "size_bytes": record.size_bytes, "mime": record.detected_mime},
    )
    db.commit()
    db.refresh(record)
    return _file_to_response(record)


@router.get("/{meeting_id}/files", response_model=list[MeetingFileResponse])
def list_meeting_files(
    meeting_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[MeetingFileResponse]:
    meeting = _load_authorized_meeting(db, user, meeting_id)
    rows = db.scalars(
        select(MeetingFile)
        .where(MeetingFile.meeting_id == meeting.id)
        .order_by(MeetingFile.source_order.asc(), MeetingFile.created_at.asc())
    ).all()
    return [_file_to_response(r) for r in rows]


@router.get("/{meeting_id}/files/{file_id}/download")
def download_meeting_file(
    meeting_id: str,
    file_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> Response:
    meeting = _load_authorized_meeting(db, user, meeting_id)
    record = db.get(MeetingFile, file_id)
    if record is None or record.meeting_id != meeting.id:
        raise AppError(
            code="FILE_NOT_FOUND",
            message="File was not found.",
            status_code=status.HTTP_404_NOT_FOUND,
        )
    if not record.storage_key or record.purged_at is not None:
        raise AppError(
            code="FILE_PURGED",
            message="File content has been deleted under retention policy.",
            status_code=status.HTTP_410_GONE,
        )
    storage = get_storage_backend(settings)
    try:
        content = storage.read_bytes(record.storage_key)
    except (StorageSecurityError, FileNotFoundError) as exc:
        raise AppError(
            code="FILE_UNAVAILABLE",
            message="Stored file is unavailable.",
            status_code=status.HTTP_404_NOT_FOUND,
        ) from exc
    safe_media_type = (
        "text/plain; charset=utf-8"
        if record.original_filename.lower().endswith((".txt", ".md", ".vtt", ".srt"))
        else record.detected_mime
    )
    return Response(
        content=content,
        media_type=safe_media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{record.original_filename}"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )


@router.delete("/{meeting_id}/files/{file_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_meeting_file(
    meeting_id: str,
    file_id: str,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> None:
    meeting = _load_authorized_meeting(db, auth.user, meeting_id)
    if meeting.created_by_user_id != auth.user.id and auth.user.role not in TRIAGE_ROLES:
        raise AppError(
            code="INSUFFICIENT_ROLE",
            message="Only the meeting creator or a lead/admin can delete uploaded files.",
            status_code=status.HTTP_403_FORBIDDEN,
        )
    record = db.get(MeetingFile, file_id)
    if record is None or record.meeting_id != meeting.id:
        raise AppError(
            code="FILE_NOT_FOUND",
            message="File was not found.",
            status_code=status.HTTP_404_NOT_FOUND,
        )
    if record.storage_key:
        get_storage_backend(settings).delete(record.storage_key)
    db.delete(record)
    db.commit()


@router.post("/{meeting_id}/parse", response_model=TranscriptResponse)
def parse_meeting_files(
    meeting_id: str,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> TranscriptResponse:
    meeting = _load_authorized_meeting(db, auth.user, meeting_id)
    files = db.scalars(
        select(MeetingFile)
        .where(
            MeetingFile.meeting_id == meeting.id,
            MeetingFile.file_kind.in_(("mom", "transcript")),
            MeetingFile.purged_at.is_(None),
        )
        .order_by(MeetingFile.source_order.asc(), MeetingFile.created_at.asc())
    ).all()
    if not files:
        raise AppError(
            code="NO_FILES_TO_PARSE",
            message="Upload a MoM or transcript file before parsing.",
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    storage = get_storage_backend(settings)
    combined_lines: list[str] = []
    combined_turns: list[dict[str, Any]] = []
    all_warnings: list[str] = []
    detected_attendees: list[str] = list(meeting.attendees_json or [])
    cursor = 0

    for mf in files:
        if not mf.storage_key:
            continue
        ext = f".{mf.original_filename.rsplit('.', 1)[-1].lower()}" if "." in mf.original_filename else ".txt"
        raw = storage.read_bytes(mf.storage_key)
        parsed = parse_document_bytes(extension=ext, data=raw, ocr_enabled=settings.ocr_enabled)
        mf.parse_status = "PARSED_WITH_WARNINGS" if parsed.warnings else "PARSED"
        mf.parse_warnings = list(parsed.warnings)
        mf.extracted_sections_json = list(parsed.sections)
        mf.page_count = parsed.page_count
        all_warnings.extend(parsed.warnings)
        for att in parsed.attendees_detected:
            if att not in detected_attendees:
                detected_attendees.append(att)

        for turn in parsed.turns:
            rendered = f"{turn.speaker_label}: {turn.text}" if turn.speaker_label else turn.text
            start_off = cursor
            end_off = cursor + len(rendered)
            combined_lines.append(rendered)
            cursor = end_off + 1
            combined_turns.append(
                {
                    "file_id": mf.id,
                    "turn_index": len(combined_turns),
                    "speaker_label": turn.speaker_label,
                    "text": turn.text,
                    "start_time_label": turn.start_time_label,
                    "end_time_label": turn.end_time_label,
                    "start_offset": start_off,
                    "end_offset": end_off,
                    "page_number": turn.page_number,
                    "section_heading": turn.section_heading,
                    "table_ref": turn.table_ref,
                    "confidence": turn.confidence,
                }
            )

    meeting.attendees_json = detected_attendees
    tr = _replace_transcript(
        db,
        meeting=meeting,
        source_kind="mom" if any(f.file_kind == "mom" for f in files) else "upload",
        normalized_text="\n".join(combined_lines),
        turns_data=combined_turns,
        warnings=list(dict.fromkeys(all_warnings)),
        diarization_confirmed=True,
    )
    db.commit()
    db.refresh(tr)
    return _transcript_to_response(db, tr)


@router.put("/{meeting_id}/transcript", response_model=TranscriptResponse)
def update_transcript(
    meeting_id: str,
    payload: TranscriptUpdateRequest,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> TranscriptResponse:
    meeting = _load_authorized_meeting(db, auth.user, meeting_id)
    cleaned_input = normalize_spoken_issue_keys(payload.text, [meeting.project_key])
    parsed = parse_plain_transcript(cleaned_input)
    turns_data = [
        {
            "file_id": None,
            "turn_index": t.turn_index,
            "speaker_label": t.speaker_label,
            "text": t.text,
            "start_time_label": t.start_time_label,
            "end_time_label": t.end_time_label,
            "start_offset": t.start_offset,
            "end_offset": t.end_offset,
            "page_number": t.page_number,
            "section_heading": t.section_heading,
            "table_ref": t.table_ref,
            "confidence": t.confidence,
        }
        for t in parsed.turns
    ]
    tr = _replace_transcript(
        db,
        meeting=meeting,
        source_kind=payload.source_kind,
        normalized_text=parsed.normalized_text,
        turns_data=turns_data,
        warnings=parsed.warnings,
        diarization_confirmed=True,
    )
    if payload.acknowledge_duplicate:
        meeting.duplicate_acknowledged = True
    saved_turns = list(
        db.scalars(
            select(TranscriptTurn)
            .where(TranscriptTurn.transcript_id == tr.id)
            .order_by(TranscriptTurn.turn_index.asc())
        ).all()
    )
    suggest_speakers_from_introductions(
        db, tenant_id=meeting.tenant_id, meeting_id=meeting.id, turns=saved_turns
    )
    record_audit_event(
        db,
        tenant_id=meeting.tenant_id,
        actor_user_id=auth.user.id,
        action="TRANSCRIPT_EDITED",
        entity_type="transcript",
        entity_id=tr.id,
        project_key=meeting.project_key,
        metadata={"turn_count": len(turns_data)},
    )
    db.commit()
    db.refresh(tr)
    return _transcript_to_response(db, tr)


@router.put("/{meeting_id}/speakers", response_model=list[SpeakerMappingResponse])
def update_speaker_mappings(
    meeting_id: str,
    payload: SpeakerMappingUpdateRequest,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> list[SpeakerMappingResponse]:
    meeting = _load_authorized_meeting(db, auth.user, meeting_id)
    results: list[SpeakerMappingResponse] = []
    for entry in payload.mappings:
        label = entry.speaker_label.strip()
        if entry.resolved_user_id:
            target = db.get(User, entry.resolved_user_id)
            if target is None or target.tenant_id != meeting.tenant_id:
                raise AppError(
                    code="INVALID_SPEAKER_USER",
                    message="Mapped user does not exist in this workspace.",
                    status_code=status.HTTP_400_BAD_REQUEST,
                )
        row = db.scalar(
            select(MeetingSpeakerMap).where(
                MeetingSpeakerMap.meeting_id == meeting.id,
                MeetingSpeakerMap.speaker_label == label,
            )
        )
        if row is None:
            row = MeetingSpeakerMap(
                tenant_id=meeting.tenant_id,
                meeting_id=meeting.id,
                speaker_label=label,
                resolved_user_id=entry.resolved_user_id,
                confirmed=entry.confirmed,
            )
            db.add(row)
        else:
            row.resolved_user_id = entry.resolved_user_id
            row.confirmed = entry.confirmed
        results.append(
            SpeakerMappingResponse(
                speaker_label=label,
                resolved_user_id=entry.resolved_user_id,
                confirmed=entry.confirmed,
            )
        )
    tr = db.scalar(select(Transcript).where(Transcript.meeting_id == meeting.id))
    all_confirmed = all(m.confirmed for m in payload.mappings)
    if tr is not None:
        tr.diarization_confirmed = all_confirmed
    confirmed_labels = {m.speaker_label.strip() for m in payload.mappings if m.confirmed}
    if confirmed_labels:
        items = db.scalars(select(ExtractedItem).where(ExtractedItem.meeting_id == meeting.id)).all()
        cleared_item_ids: set[str] = set()
        for it in items:
            if "speaker_unconfirmed" not in (it.uncertainty_flags or []):
                continue
            if it.speaker_label in confirmed_labels or (not it.speaker_label and all_confirmed):
                it.uncertainty_flags = [f for f in (it.uncertainty_flags or []) if f != "speaker_unconfirmed"]
                cleared_item_ids.add(it.id)
        if cleared_item_ids:
            linked_drafts = db.scalars(
                select(Draft).where(Draft.meeting_id == meeting.id, Draft.item_id.in_(cleared_item_ids))
            ).all()
            for dr in linked_drafts:
                if "speaker_unconfirmed" in (dr.blocking_flags or []):
                    dr.blocking_flags = [f for f in (dr.blocking_flags or []) if f != "speaker_unconfirmed"]
    record_audit_event(
        db,
        tenant_id=meeting.tenant_id,
        actor_user_id=auth.user.id,
        action="SPEAKER_MAPPED",
        entity_type="meeting",
        entity_id=meeting.id,
        project_key=meeting.project_key,
        metadata={"mapping_count": len(results)},
    )
    db.commit()
    return results


@router.post(
    "/{meeting_id}/recording-upload",
    response_model=TranscriptionJobResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upload_recording_and_transcribe(
    meeting_id: str,
    file: UploadFile = File(...),
    _rl: None = Depends(rate_limit_dependency("audio_stt", limit=10, window_seconds=60)),
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> TranscriptionJobResponse:
    meeting = _load_authorized_meeting(db, auth.user, meeting_id)
    data = await _read_upload_bounded(file, settings.max_upload_bytes)
    try:
        validated = validate_upload(
            filename=file.filename or "recording.webm",
            content_type=file.content_type,
            data=data,
            file_kind="audio",
            settings=settings,
        )
    except UploadValidationError as exc:
        raise AppError(
            code=exc.code,
            message=exc.message,
            status_code=status.HTTP_400_BAD_REQUEST,
            next_action=exc.next_action,
        ) from exc

    try:
        scan_result = await run_in_threadpool(scan_bytes_for_malware, settings, data)
    except MalwareScanError as exc:
        raise AppError(
            code=exc.code,
            message=exc.message,
            status_code=exc.status_code,
            next_action="Remove any suspicious content or contact your security administrator.",
        ) from exc

    storage = get_storage_backend(settings)
    storage_key = await run_in_threadpool(
        storage.save_bytes,
        category="audio",
        extension=validated.extension,
        data=data,
    )
    expires_at = datetime.now(UTC) + timedelta(hours=settings.retention_raw_audio_hours)
    mf = MeetingFile(
        tenant_id=meeting.tenant_id,
        meeting_id=meeting.id,
        file_kind="audio",
        source_order=0,
        original_filename=validated.sanitized_filename,
        detected_mime=validated.detected_mime,
        size_bytes=validated.size_bytes,
        sha256_hash=sha256_hex(data),
        storage_key=storage_key,
        parse_status="TRANSCRIBING",
        parse_warnings=[scan_result.warning] if scan_result.warning else [],
        audio_retention_expires_at=expires_at,
    )
    db.add(mf)
    db.flush()
    record_audit_event(
        db,
        tenant_id=meeting.tenant_id,
        actor_user_id=auth.user.id,
        action="TRANSCRIPTION_STARTED",
        entity_type="meeting_file",
        entity_id=mf.id,
        project_key=meeting.project_key,
        metadata={"provider": settings.transcription_provider, "size_bytes": mf.size_bytes},
    )

    try:
        stt = await run_in_threadpool(
            transcribe_audio_bytes,
            settings=settings,
            filename=validated.sanitized_filename,
            data=data,
        )
    except TranscriptionError as exc:
        mf.parse_status = "TRANSCRIPTION_FAILED"
        mf.parse_warnings = [exc.code]
        db.commit()
        raise AppError(
            code=exc.code,
            message=exc.message,
            status_code=status.HTTP_502_BAD_GATEWAY,
            next_action=exc.next_action,
        ) from exc

    mf.parse_status = "TRANSCRIBED"
    mf.parse_warnings = list(stt.warnings)
    normalized_stt_text = normalize_spoken_issue_keys(stt.normalized_text, [meeting.project_key])
    turns_data = [
        {
            "file_id": mf.id,
            "turn_index": t.turn_index,
            "speaker_label": t.speaker_label,
            "text": normalize_spoken_issue_keys(t.text, [meeting.project_key]),
            "start_time_label": t.start_time_label,
            "end_time_label": t.end_time_label,
            "start_offset": t.start_offset,
            "end_offset": t.end_offset,
            "confidence": t.confidence,
        }
        for t in stt.turns
    ]
    tr = _replace_transcript(
        db,
        meeting=meeting,
        source_kind="audio_stt",
        normalized_text=normalized_stt_text,
        turns_data=turns_data,
        warnings=list(stt.warnings),
        language=stt.language,
        transcription_provider=stt.provider,
        transcription_job_id=mf.id,
        diarization_confirmed=False,
        confidence_avg=stt.confidence_avg,
    )
    stt_turns = list(
        db.scalars(
            select(TranscriptTurn)
            .where(TranscriptTurn.transcript_id == tr.id)
            .order_by(TranscriptTurn.turn_index.asc())
        ).all()
    )
    suggest_speakers_from_introductions(
        db, tenant_id=meeting.tenant_id, meeting_id=meeting.id, turns=stt_turns
    )
    record_audit_event(
        db,
        tenant_id=meeting.tenant_id,
        actor_user_id=auth.user.id,
        action="TRANSCRIPTION_COMPLETED",
        entity_type="meeting_file",
        entity_id=mf.id,
        project_key=meeting.project_key,
        metadata={"provider": stt.provider, "is_mock": stt.is_mock, "turn_count": len(turns_data)},
    )
    db.commit()
    db.refresh(tr)
    return TranscriptionJobResponse(
        job_id=mf.id,
        meeting_id=meeting.id,
        file_id=mf.id,
        provider=stt.provider,
        is_mock=stt.is_mock,
        transcript=_transcript_to_response(db, tr),
        audio_retention_expires_at=expires_at,
    )
