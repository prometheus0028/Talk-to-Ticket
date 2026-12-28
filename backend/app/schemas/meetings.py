"""Pydantic schemas for meetings, files, parsed previews, transcripts, and speaker maps."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class MeetingCreateRequest(BaseModel):
    title: str = Field(min_length=2, max_length=300)
    project_key: str = Field(min_length=2, max_length=32)
    meeting_date: datetime | None = None
    timezone: str = Field(default="UTC", max_length=64)
    source_type: str = Field(default="transcript_paste", max_length=32)
    attendees: list[str] = Field(default_factory=list)
    connection_id: str | None = None
    designated_reviewer_id: str | None = None


class MeetingFileResponse(BaseModel):
    id: str
    meeting_id: str
    file_kind: str
    source_order: int
    original_filename: str
    detected_mime: str
    size_bytes: int
    sha256_hash: str
    parse_status: str
    parse_warnings: list[str] = Field(default_factory=list)
    extracted_sections: list[dict[str, Any]] = Field(default_factory=list)
    page_count: int | None = None
    purged_at: datetime | None = None
    created_at: datetime


class TranscriptTurnResponse(BaseModel):
    id: str
    turn_index: int
    speaker_label: str | None = None
    text: str
    start_time_label: str | None = None
    end_time_label: str | None = None
    start_offset: int
    end_offset: int
    page_number: int | None = None
    section_heading: str | None = None
    table_ref: str | None = None
    confidence: float | None = None


class TranscriptResponse(BaseModel):
    id: str
    meeting_id: str
    source_kind: str
    parser_version: str
    normalized_text: str
    language: str | None = None
    transcription_provider: str | None = None
    diarization_confirmed: bool
    confidence_avg: float | None = None
    warnings: list[str] = Field(default_factory=list)
    turns: list[TranscriptTurnResponse] = Field(default_factory=list)
    purged_at: datetime | None = None


class SpeakerMappingEntry(BaseModel):
    speaker_label: str = Field(min_length=1, max_length=128)
    resolved_user_id: str | None = None
    confirmed: bool = True


class SpeakerMappingUpdateRequest(BaseModel):
    mappings: list[SpeakerMappingEntry]


class SpeakerMappingResponse(BaseModel):
    speaker_label: str
    resolved_user_id: str | None = None
    confirmed: bool


class TranscriptUpdateRequest(BaseModel):
    text: str = Field(max_length=250_000)
    source_kind: str = Field(default="paste", max_length=32)
    acknowledge_duplicate: bool = False


class MeetingResponse(BaseModel):
    id: str
    tenant_id: str
    project_key: str
    connection_id: str | None = None
    created_by_user_id: str
    designated_reviewer_id: str | None = None
    title: str
    meeting_date: datetime | None = None
    timezone: str
    source_type: str
    attendees: list[str] = Field(default_factory=list)
    summary_text: str | None = None
    content_fingerprint: str | None = None
    duplicate_meeting_ids: list[str] = Field(default_factory=list)
    duplicate_acknowledged: bool = False
    legal_hold: bool = False
    purged_at: datetime | None = None
    is_demo: bool = False
    file_count: int = 0
    has_transcript: bool = False
    latest_run_state: str | None = None
    created_at: datetime
    updated_at: datetime


class MeetingDetailResponse(MeetingResponse):
    files: list[MeetingFileResponse] = Field(default_factory=list)
    transcript: TranscriptResponse | None = None
    speaker_maps: list[SpeakerMappingResponse] = Field(default_factory=list)


class TranscriptionJobResponse(BaseModel):
    job_id: str
    meeting_id: str
    file_id: str
    provider: str
    is_mock: bool
    transcript: TranscriptResponse
    audio_retention_expires_at: datetime | None = None
