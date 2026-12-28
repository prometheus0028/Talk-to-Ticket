"""Canonical relational data model and state-transition invariants for Talk to Ticket."""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, utcnow


def new_id() -> str:
    """Generate a compact UUID4 string identifier."""
    return str(uuid.uuid4())


# ---------------------------------------------------------------------------
# Enums & State Machines
# ---------------------------------------------------------------------------


class UserRole(StrEnum):
    MEMBER = "member"
    WORK_OWNER = "work_owner"
    TEAM_LEAD = "team_lead"
    PROJECT_ADMIN = "project_admin"
    AUDITOR = "auditor"
    SYSTEM_WORKER = "system_worker"


class JiraConnectionState(StrEnum):
    NOT_CONNECTED = "NOT_CONNECTED"
    AUTH_PENDING = "AUTH_PENDING"
    CONNECTED = "CONNECTED"
    INSUFFICIENT_PERMISSION = "INSUFFICIENT_PERMISSION"
    TOKEN_EXPIRED = "TOKEN_EXPIRED"  # noqa: S105
    REAUTH_REQUIRED = "REAUTH_REQUIRED"
    RATE_LIMITED = "RATE_LIMITED"
    JIRA_UNAVAILABLE = "JIRA_UNAVAILABLE"
    DISCONNECTED = "DISCONNECTED"


class RunState(StrEnum):
    QUEUED = "QUEUED"
    PARSING = "PARSING"
    TRANSCRIBING = "TRANSCRIBING"
    EXTRACTING = "EXTRACTING"
    MATCHING = "MATCHING"
    RESOLVING = "RESOLVING"
    DRAFTING = "DRAFTING"
    COMPLETED = "COMPLETED"
    NEEDS_INPUT = "NEEDS_INPUT"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class DraftState(StrEnum):
    NEEDS_ISSUE = "NEEDS_ISSUE"
    PENDING_REVIEW = "PENDING_REVIEW"
    APPROVED = "APPROVED"
    POSTING = "POSTING"
    POSTED = "POSTED"
    POST_FAILED = "POST_FAILED"
    POST_UNCERTAIN = "POST_UNCERTAIN"
    MANUAL_REVIEW = "MANUAL_REVIEW"
    REJECTED = "REJECTED"
    WITHDRAWN = "WITHDRAWN"
    DRY_RUN_DONE = "DRY_RUN_DONE"
    CONTENT_PURGED = "CONTENT_PURGED"


class StatementKind(StrEnum):
    PROGRESS = "progress"
    BLOCKER = "blocker"
    NEXT_STEP = "next_step"
    DECISION = "decision"
    RISK = "risk"
    QUESTION = "question"
    INFORMATIONAL = "informational"


ALLOWED_RUN_TRANSITIONS: dict[str, frozenset[str]] = {
    RunState.QUEUED.value: frozenset(
        {RunState.PARSING.value, RunState.TRANSCRIBING.value, RunState.FAILED.value, RunState.CANCELLED.value}
    ),
    RunState.PARSING.value: frozenset(
        {
            RunState.TRANSCRIBING.value,
            RunState.EXTRACTING.value,
            RunState.NEEDS_INPUT.value,
            RunState.FAILED.value,
            RunState.CANCELLED.value,
        }
    ),
    RunState.TRANSCRIBING.value: frozenset(
        {RunState.EXTRACTING.value, RunState.NEEDS_INPUT.value, RunState.FAILED.value, RunState.CANCELLED.value}
    ),
    RunState.EXTRACTING.value: frozenset(
        {RunState.MATCHING.value, RunState.NEEDS_INPUT.value, RunState.FAILED.value, RunState.CANCELLED.value}
    ),
    RunState.MATCHING.value: frozenset(
        {RunState.RESOLVING.value, RunState.FAILED.value, RunState.CANCELLED.value}
    ),
    RunState.RESOLVING.value: frozenset(
        {RunState.DRAFTING.value, RunState.FAILED.value, RunState.CANCELLED.value}
    ),
    RunState.DRAFTING.value: frozenset(
        {RunState.COMPLETED.value, RunState.FAILED.value, RunState.CANCELLED.value}
    ),
    RunState.NEEDS_INPUT.value: frozenset(
        {RunState.PARSING.value, RunState.EXTRACTING.value, RunState.CANCELLED.value}
    ),
    RunState.COMPLETED.value: frozenset(),
    RunState.FAILED.value: frozenset({RunState.QUEUED.value}),
    RunState.CANCELLED.value: frozenset(),
}

ALLOWED_DRAFT_TRANSITIONS: dict[str, frozenset[str]] = {
    DraftState.NEEDS_ISSUE.value: frozenset(
        {DraftState.PENDING_REVIEW.value, DraftState.REJECTED.value, DraftState.CONTENT_PURGED.value}
    ),
    DraftState.PENDING_REVIEW.value: frozenset(
        {
            DraftState.PENDING_REVIEW.value,
            DraftState.NEEDS_ISSUE.value,
            DraftState.APPROVED.value,
            DraftState.REJECTED.value,
            DraftState.CONTENT_PURGED.value,
        }
    ),
    DraftState.APPROVED.value: frozenset(
        {
            DraftState.PENDING_REVIEW.value,
            DraftState.WITHDRAWN.value,
            DraftState.POSTING.value,
            DraftState.DRY_RUN_DONE.value,
            DraftState.CONTENT_PURGED.value,
        }
    ),
    DraftState.POSTING.value: frozenset(
        {DraftState.POSTED.value, DraftState.POST_FAILED.value, DraftState.POST_UNCERTAIN.value}
    ),
    DraftState.POST_FAILED.value: frozenset(
        {
            DraftState.APPROVED.value,
            DraftState.PENDING_REVIEW.value,
            DraftState.REJECTED.value,
            DraftState.CONTENT_PURGED.value,
        }
    ),
    DraftState.POST_UNCERTAIN.value: frozenset(
        {DraftState.POSTED.value, DraftState.MANUAL_REVIEW.value, DraftState.CONTENT_PURGED.value}
    ),
    DraftState.MANUAL_REVIEW.value: frozenset(
        {DraftState.POSTED.value, DraftState.APPROVED.value, DraftState.REJECTED.value, DraftState.CONTENT_PURGED.value}
    ),
    DraftState.WITHDRAWN.value: frozenset({DraftState.PENDING_REVIEW.value, DraftState.CONTENT_PURGED.value}),
    DraftState.POSTED.value: frozenset(),
    DraftState.REJECTED.value: frozenset({DraftState.CONTENT_PURGED.value}),
    DraftState.DRY_RUN_DONE.value: frozenset({DraftState.APPROVED.value, DraftState.CONTENT_PURGED.value}),
    DraftState.CONTENT_PURGED.value: frozenset(),
}

NON_TERMINAL_DRAFT_STATES: frozenset[str] = frozenset(
    {
        DraftState.NEEDS_ISSUE.value,
        DraftState.PENDING_REVIEW.value,
        DraftState.APPROVED.value,
        DraftState.POST_FAILED.value,
        DraftState.POST_UNCERTAIN.value,
        DraftState.MANUAL_REVIEW.value,
        DraftState.WITHDRAWN.value,
        DraftState.DRY_RUN_DONE.value,
    }
)


def assert_draft_transition(current_state: str, next_state: str) -> None:
    """Validate draft state machine transition against ALLOWED_DRAFT_TRANSITIONS."""
    allowed = ALLOWED_DRAFT_TRANSITIONS.get(current_state, frozenset())
    if next_state not in allowed:
        raise ValueError(f"Illegal draft transition: {current_state} -> {next_state}")


def assert_run_transition(current_state: str, next_state: str) -> None:
    """Validate run state machine transition against ALLOWED_RUN_TRANSITIONS."""
    allowed = ALLOWED_RUN_TRANSITIONS.get(current_state, frozenset())
    if next_state not in allowed:
        raise ValueError(f"Illegal run transition: {current_state} -> {next_state}")


# ---------------------------------------------------------------------------
# Identity, Tenancy & Access
# ---------------------------------------------------------------------------


class Tenant(Base):
    __tablename__ = "tenants"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    slug: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    allow_self_approval: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    route_fallback_to_jira_assignee: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    legal_hold: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    retention_raw_audio_hours: Mapped[int] = mapped_column(Integer, default=24, nullable=False)
    retention_uploaded_files_days: Mapped[int] = mapped_column(Integer, default=90, nullable=False)
    retention_transcripts_days: Mapped[int] = mapped_column(Integer, default=90, nullable=False)
    retention_drafts_days: Mapped[int] = mapped_column(Integer, default=365, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("tenant_id", "email", name="uq_users_tenant_email"),
        Index("ix_users_tenant_display_name", "tenant_id", "display_name"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True)
    email: Mapped[str] = mapped_column(String(255), nullable=False)
    display_name: Mapped[str] = mapped_column(String(200), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(32), default=UserRole.MEMBER.value, nullable=False)
    jira_account_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class ProjectAccess(Base):
    __tablename__ = "project_access"
    __table_args__ = (
        UniqueConstraint("tenant_id", "user_id", "project_key", name="uq_project_access_user_proj"),
        Index("ix_project_access_tenant_proj", "tenant_id", "project_key"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    project_key: Mapped[str] = mapped_column(String(32), nullable=False)
    can_read: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    can_approve: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    can_admin: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_project_lead: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


# ---------------------------------------------------------------------------
# Jira Connections, Sites & OAuth State
# ---------------------------------------------------------------------------


class JiraConnection(Base):
    __tablename__ = "jira_connections"
    __table_args__ = (Index("ix_jira_connections_tenant_owner", "tenant_id", "user_id"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    mode: Mapped[str] = mapped_column(String(32), nullable=False)  # mock | oauth_3lo | service_account
    scope: Mapped[str] = mapped_column(String(16), default="personal", nullable=False)  # personal | workspace
    state: Mapped[str] = mapped_column(String(40), default=JiraConnectionState.NOT_CONNECTED.value, nullable=False)
    account_display_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    account_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    jira_account_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    cloud_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    site_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    site_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    selected_project_keys: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    scopes: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    can_read_issues: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    can_create_comments: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # Tokens are Fernet-encrypted at rest and NEVER returned by any API schema.
    access_token_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    refresh_token_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    webhook_secret_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    token_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_validated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_error_message: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )




class JiraSite(Base):
    __tablename__ = "jira_sites"
    __table_args__ = (UniqueConstraint("connection_id", "cloud_id", name="uq_jira_sites_conn_cloud"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    connection_id: Mapped[str] = mapped_column(ForeignKey("jira_connections.id", ondelete="CASCADE"), nullable=False)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    cloud_id: Mapped[str] = mapped_column(String(128), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    url: Mapped[str] = mapped_column(String(500), nullable=False)
    scopes: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    is_selected: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)


class OAuthState(Base):
    __tablename__ = "oauth_states"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    state_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    session_nonce: Mapped[str] = mapped_column(String(128), nullable=False)
    code_verifier_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    redirect_after: Mapped[str] = mapped_column(String(500), default="/jira", nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


# ---------------------------------------------------------------------------
# Meetings, Files, Transcripts & Speaker Identity
# ---------------------------------------------------------------------------


class Meeting(Base):
    __tablename__ = "meetings"
    __table_args__ = (
        Index("ix_meetings_tenant_proj_created", "tenant_id", "project_key", "created_at"),
        Index("ix_meetings_content_fp", "tenant_id", "project_key", "content_fingerprint"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    project_key: Mapped[str] = mapped_column(String(32), nullable=False)
    connection_id: Mapped[str | None] = mapped_column(
        ForeignKey("jira_connections.id", ondelete="SET NULL"), nullable=True
    )
    created_by_user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    designated_reviewer_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    meeting_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    timezone: Mapped[str] = mapped_column(String(64), default="UTC", nullable=False)
    source_type: Mapped[str] = mapped_column(String(32), default="transcript_paste", nullable=False)
    external_provider: Mapped[str | None] = mapped_column(String(32), nullable=True)
    external_meeting_id: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    attendees_json: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    summary_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    content_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    duplicate_acknowledged: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    legal_hold: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    purged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )




class MeetingFile(Base):
    __tablename__ = "meeting_files"
    __table_args__ = (
        UniqueConstraint("meeting_id", "idempotency_key", name="uq_meeting_files_idem"),
        Index("ix_meeting_files_tenant_meeting", "tenant_id", "meeting_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    meeting_id: Mapped[str] = mapped_column(ForeignKey("meetings.id", ondelete="CASCADE"), nullable=False)
    file_kind: Mapped[str] = mapped_column(String(32), nullable=False)  # mom | transcript | audio
    source_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    original_filename: Mapped[str] = mapped_column(String(300), nullable=False)
    detected_mime: Mapped[str] = mapped_column(String(128), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    storage_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    parse_status: Mapped[str] = mapped_column(String(32), default="UPLOADED", nullable=False)
    parse_warnings: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    extracted_sections_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    page_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    duration_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    audio_retention_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    purged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class Transcript(Base):
    __tablename__ = "transcripts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True)
    meeting_id: Mapped[str] = mapped_column(ForeignKey("meetings.id", ondelete="CASCADE"), nullable=False, unique=True)
    source_kind: Mapped[str] = mapped_column(String(32), nullable=False)  # mom | paste | upload | audio_stt
    parser_version: Mapped[str] = mapped_column(String(32), default="1.0", nullable=False)
    normalized_text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    language: Mapped[str | None] = mapped_column(String(32), nullable=True)
    transcription_provider: Mapped[str | None] = mapped_column(String(64), nullable=True)
    transcription_job_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    diarization_confirmed: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    confidence_avg: Mapped[float | None] = mapped_column(Float, nullable=True)
    warnings: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    purged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )




class TranscriptTurn(Base):
    __tablename__ = "transcript_turns"
    __table_args__ = (Index("ix_transcript_turns_transcript_idx", "transcript_id", "turn_index"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    transcript_id: Mapped[str] = mapped_column(ForeignKey("transcripts.id", ondelete="CASCADE"), nullable=False)
    file_id: Mapped[str | None] = mapped_column(ForeignKey("meeting_files.id", ondelete="SET NULL"), nullable=True)
    turn_index: Mapped[int] = mapped_column(Integer, nullable=False)
    speaker_label: Mapped[str | None] = mapped_column(String(128), nullable=True)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    start_time_label: Mapped[str | None] = mapped_column(String(32), nullable=True)
    end_time_label: Mapped[str | None] = mapped_column(String(32), nullable=True)
    start_offset: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    end_offset: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    page_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    section_heading: Mapped[str | None] = mapped_column(String(300), nullable=True)
    table_ref: Mapped[str | None] = mapped_column(String(64), nullable=True)
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)


class SpeakerAlias(Base):
    """User-controlled alias mapping; collisions are intentionally allowed and flagged as ambiguous."""

    __tablename__ = "speaker_aliases"
    __table_args__ = (Index("ix_speaker_aliases_tenant_alias", "tenant_id", "alias_normalized"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    alias_text: Mapped[str] = mapped_column(String(128), nullable=False)
    alias_normalized: Mapped[str] = mapped_column(String(128), nullable=False)
    approved: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class MeetingSpeakerMap(Base):
    __tablename__ = "meeting_speaker_maps"
    __table_args__ = (UniqueConstraint("meeting_id", "speaker_label", name="uq_meeting_speaker_label"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    meeting_id: Mapped[str] = mapped_column(ForeignKey("meetings.id", ondelete="CASCADE"), nullable=False)
    speaker_label: Mapped[str] = mapped_column(String(128), nullable=False)
    resolved_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    confirmed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )




# ---------------------------------------------------------------------------
# Durable Jobs, Processing Runs, Extraction & Matching
# ---------------------------------------------------------------------------


class ProcessingRun(Base):
    __tablename__ = "processing_runs"
    __table_args__ = (
        UniqueConstraint("meeting_id", "run_fingerprint", name="uq_processing_runs_fp"),
        Index("ix_processing_runs_tenant_state", "tenant_id", "state"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    meeting_id: Mapped[str] = mapped_column(ForeignKey("meetings.id", ondelete="CASCADE"), nullable=False)
    run_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    pipeline_version: Mapped[str] = mapped_column(String(32), default="1.0", nullable=False)
    prompt_version: Mapped[str] = mapped_column(String(32), default="1.0", nullable=False)
    llm_provider: Mapped[str] = mapped_column(String(64), default="mock", nullable=False)
    state: Mapped[str] = mapped_column(String(32), default=RunState.QUEUED.value, nullable=False)
    current_step: Mapped[str] = mapped_column(String(32), default="SOURCE", nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(String(500), nullable=True)
    warnings: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class ProcessingJob(Base):
    """Durable DB-backed job queue supporting atomic lease claiming & crash recovery."""

    __tablename__ = "processing_jobs"
    __table_args__ = (Index("ix_processing_jobs_status_lease", "status", "lease_expires_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    job_type: Mapped[str] = mapped_column(String(64), nullable=False)  # pipeline_run | transcribe | post_draft | purge
    entity_id: Mapped[str] = mapped_column(String(36), nullable=False)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    # PENDING | LEASED | DONE | FAILED
    status: Mapped[str] = mapped_column(String(32), default="PENDING", nullable=False)
    lease_owner: Mapped[str | None] = mapped_column(String(128), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    last_error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )




class ExtractedItem(Base):
    __tablename__ = "extracted_items"
    __table_args__ = (Index("ix_extracted_items_meeting_run", "meeting_id", "run_id"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    meeting_id: Mapped[str] = mapped_column(ForeignKey("meetings.id", ondelete="CASCADE"), nullable=False)
    run_id: Mapped[str] = mapped_column(ForeignKey("processing_runs.id", ondelete="CASCADE"), nullable=False)
    turn_id: Mapped[str | None] = mapped_column(ForeignKey("transcript_turns.id", ondelete="SET NULL"), nullable=True)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    source_text: Mapped[str] = mapped_column(Text, nullable=False)
    speaker_label: Mapped[str | None] = mapped_column(String(128), nullable=True)
    speaker_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    source_ref_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    explicit_issue_keys: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    explicit_owner_mentions: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    explicit_due_date_text: Mapped[str | None] = mapped_column(String(128), nullable=True)
    commitment_type: Mapped[str] = mapped_column(String(32), default="none", nullable=False)
    uncertainty_flags: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    model_reasoning_summary: Mapped[str] = mapped_column(String(500), default="", nullable=False)
    evidence_valid: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    selected_issue_key: Mapped[str | None] = mapped_column(String(32), nullable=True)
    match_decision: Mapped[str] = mapped_column(String(32), default="none", nullable=False)  # match | ambiguous | none
    confidence_band: Mapped[str] = mapped_column(String(32), default="uncalibrated", nullable=False)
    resolved_owner_user_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    owner_resolution_reason: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    purged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class JiraIssueSnapshot(Base):
    __tablename__ = "jira_issue_snapshots"
    __table_args__ = (
        UniqueConstraint("tenant_id", "project_key", "issue_key", name="uq_issue_snap_tenant_key"),
        Index("ix_issue_snap_tenant_proj", "tenant_id", "project_key"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    project_key: Mapped[str] = mapped_column(String(32), nullable=False)
    issue_key: Mapped[str] = mapped_column(String(32), nullable=False)
    summary: Mapped[str] = mapped_column(String(500), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    status_name: Mapped[str] = mapped_column(String(100), default="Unknown", nullable=False)
    assignee_account_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    assignee_display_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    reporter_display_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    labels: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    components: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    linked_keys: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    browse_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    remote_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    is_deleted_remote: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class IssueCandidate(Base):
    __tablename__ = "issue_candidates"
    __table_args__ = (Index("ix_issue_candidates_item_rank", "item_id", "rank"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    item_id: Mapped[str] = mapped_column(ForeignKey("extracted_items.id", ondelete="CASCADE"), nullable=False)
    issue_key: Mapped[str] = mapped_column(String(32), nullable=False)
    project_key: Mapped[str] = mapped_column(String(32), nullable=False)
    summary: Mapped[str] = mapped_column(String(500), nullable=False)
    status_name: Mapped[str] = mapped_column(String(100), default="Unknown", nullable=False)
    assignee_display_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    score: Mapped[float] = mapped_column(Float, nullable=False)
    rank: Mapped[int] = mapped_column(Integer, nullable=False)
    signals: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    explanation: Mapped[str] = mapped_column(String(500), default="", nullable=False)


# ---------------------------------------------------------------------------
# Drafts, Immutable Revisions, Approvals, Posting & Audit
# ---------------------------------------------------------------------------


class Draft(Base):
    __tablename__ = "drafts"
    __table_args__ = (Index("ix_drafts_tenant_proj_status", "tenant_id", "project_key", "status"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    meeting_id: Mapped[str] = mapped_column(ForeignKey("meetings.id", ondelete="CASCADE"), nullable=False, index=True)
    item_id: Mapped[str | None] = mapped_column(ForeignKey("extracted_items.id", ondelete="SET NULL"), nullable=True)
    project_key: Mapped[str] = mapped_column(String(32), nullable=False)
    jira_issue_key: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    work_owner_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    work_owner_reason: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    jira_assignee_display_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    reviewer_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    reviewer_reason: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    status: Mapped[str] = mapped_column(String(32), default=DraftState.NEEDS_ISSUE.value, nullable=False)
    current_revision_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    blocking_flags: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    statement_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    posted_comment_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    posted_comment_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    posted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_reminded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reminder_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    purged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )




class DraftRevision(Base):
    """Immutable draft revision bound to a canonical SHA-256 content hash."""

    __tablename__ = "draft_revisions"
    __table_args__ = (UniqueConstraint("draft_id", "revision_number", name="uq_draft_rev_num"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    draft_id: Mapped[str] = mapped_column(ForeignKey("drafts.id", ondelete="CASCADE"), nullable=False, index=True)
    revision_number: Mapped[int] = mapped_column(Integer, nullable=False)
    jira_issue_key: Mapped[str | None] = mapped_column(String(32), nullable=True)
    body_text: Mapped[str] = mapped_column(Text, nullable=False)
    adf_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    author_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    edit_note: Mapped[str | None] = mapped_column(String(300), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class Approval(Base):
    __tablename__ = "approvals"
    __table_args__ = (Index("ix_approvals_draft_rev", "draft_id", "revision_id"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    draft_id: Mapped[str] = mapped_column(ForeignKey("drafts.id", ondelete="CASCADE"), nullable=False)
    revision_id: Mapped[str] = mapped_column(ForeignKey("draft_revisions.id", ondelete="CASCADE"), nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    approver_user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    decision: Mapped[str] = mapped_column(String(32), nullable=False)  # APPROVED | REJECTED | WITHDRAWN
    reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    active_review_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    policy_snapshot_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class PostAttempt(Base):
    __tablename__ = "post_attempts"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_post_attempts_idem"),
        Index("ix_post_attempts_draft", "draft_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    draft_id: Mapped[str] = mapped_column(ForeignKey("drafts.id", ondelete="CASCADE"), nullable=False)
    revision_id: Mapped[str] = mapped_column(ForeignKey("draft_revisions.id", ondelete="CASCADE"), nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(64), nullable=False)
    jira_issue_key: Mapped[str] = mapped_column(String(32), nullable=False)
    result_class: Mapped[str] = mapped_column(String(32), default="PENDING", nullable=False)
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    jira_comment_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_summary: Mapped[str | None] = mapped_column(String(500), nullable=True)
    correlation_id: Mapped[str] = mapped_column(String(64), default="-", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class DuplicateReservation(Base):
    """Atomic duplicate-comment reservation keyed by (tenant_id, issue_key, statement_fingerprint)."""

    __tablename__ = "duplicate_reservations"
    __table_args__ = (
        UniqueConstraint("tenant_id", "jira_issue_key", "statement_fingerprint", name="uq_dup_res_issue_fp"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    jira_issue_key: Mapped[str] = mapped_column(String(32), nullable=False)
    statement_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    draft_id: Mapped[str] = mapped_column(ForeignKey("drafts.id", ondelete="CASCADE"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class AuditEvent(Base):
    """Append-only content-minimal audit trail. No transcripts or secrets permitted in metadata_json."""

    __tablename__ = "audit_events"
    __table_args__ = (Index("ix_audit_events_tenant_created", "tenant_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    actor_user_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    actor_type: Mapped[str] = mapped_column(String(32), default="user", nullable=False)  # user | system_worker
    action: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    entity_type: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    project_key: Mapped[str | None] = mapped_column(String(32), nullable=True)
    revision_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    outcome: Mapped[str] = mapped_column(String(32), default="success", nullable=False)
    correlation_id: Mapped[str] = mapped_column(String(64), default="-", nullable=False)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class RetentionJob(Base):
    __tablename__ = "retention_jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True)
    requested_by_user_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # raw_audio | uploaded_files | meeting | tenant_sweep
    scope: Mapped[str] = mapped_column(String(64), nullable=False)
    target_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="PENDING", nullable=False)
    items_purged: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    items_skipped_legal_hold: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error_summary: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class WebhookEvent(Base):
    """Idempotent ledger of verified incoming Jira webhook deliveries."""

    __tablename__ = "webhook_events"
    __table_args__ = (
        UniqueConstraint("event_id", name="uq_webhook_events_event_id"),
        Index("ix_webhook_events_tenant_issue", "tenant_id", "issue_key"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    connection_id: Mapped[str] = mapped_column(ForeignKey("jira_connections.id", ondelete="CASCADE"), nullable=False)
    event_id: Mapped[str] = mapped_column(String(128), nullable=False)
    event_type: Mapped[str] = mapped_column(String(100), nullable=False)
    issue_key: Mapped[str | None] = mapped_column(String(32), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="PROCESSED", nullable=False)
    summary: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class UsageCounter(Base):
    """Shared DB-backed per-tenant daily provider request counters and 429 backoff state."""

    __tablename__ = "usage_counters"
    __table_args__ = (
        UniqueConstraint("tenant_id", "usage_date", "provider", name="uq_usage_counters_tenant_day_prov"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True)
    usage_date: Mapped[str] = mapped_column(String(10), nullable=False)  # YYYY-MM-DD (UTC)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)  # jira | llm | stt
    request_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    rate_limited_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    retry_after_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )


class RevokedSession(Base):
    """Server-side denylist of logged-out session nonces (prevents cookie replay after logout)."""

    __tablename__ = "revoked_sessions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    nonce_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    user_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    revoked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
