"""Schemas for processing runs, extracted items, candidates, drafts, approvals, audit, and dashboard."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class ProcessingRunResponse(BaseModel):
    id: str
    meeting_id: str
    state: str
    current_step: str
    llm_provider: str
    warnings: list[str] = Field(default_factory=list)
    error_code: str | None = None
    error_message: str | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    created_at: datetime


class IssueCandidateResponse(BaseModel):
    id: str
    issue_key: str
    project_key: str
    summary: str
    status_name: str
    assignee_display_name: str | None = None
    score: float
    rank: int
    signals: list[str] = Field(default_factory=list)
    explanation: str


class ExtractedItemResponse(BaseModel):
    id: str
    meeting_id: str
    run_id: str
    kind: str
    source_text: str
    speaker_label: str | None = None
    source_ref: dict[str, Any] = Field(default_factory=dict)
    explicit_issue_keys: list[str] = Field(default_factory=list)
    explicit_owner_mentions: list[str] = Field(default_factory=list)
    explicit_due_date_text: str | None = None
    commitment_type: str
    uncertainty_flags: list[str] = Field(default_factory=list)
    model_reasoning_summary: str
    evidence_valid: bool
    selected_issue_key: str | None = None
    match_decision: str
    confidence_band: str
    resolved_owner_user_id: str | None = None
    owner_resolution_reason: str
    candidates: list[IssueCandidateResponse] = Field(default_factory=list)


class SelectIssueRequest(BaseModel):
    issue_key: str = Field(min_length=3, max_length=32)


class AssignReviewerRequest(BaseModel):
    reviewer_user_id: str


class DraftRevisionResponse(BaseModel):
    id: str
    draft_id: str
    revision_number: int
    jira_issue_key: str | None = None
    body_text: str
    adf_json: dict[str, Any] = Field(default_factory=dict)
    content_hash: str
    author_user_id: str | None = None
    edit_note: str | None = None
    created_at: datetime


class DraftEditRequest(BaseModel):
    expected_revision_id: str
    body_text: str = Field(min_length=1, max_length=30_000)
    edit_note: str | None = Field(default=None, max_length=300)


class DraftApproveRequest(BaseModel):
    revision_id: str
    content_hash: str = Field(min_length=64, max_length=64)
    active_review_seconds: int | None = Field(default=None, ge=0, le=86400)


class DraftRejectRequest(BaseModel):
    reason: str = Field(default="", max_length=500)


class DraftPostRequest(BaseModel):
    connection_id: str | None = None
    dry_run: bool = False
    sync_issue_fields: bool = False


class DraftCreateIssueRequest(BaseModel):
    project_key: str = Field(min_length=2, max_length=32)
    summary: str = Field(min_length=3, max_length=255)
    description: str = Field(default="", max_length=10_000)
    issue_type: str = Field(default="Task", max_length=40)
    assignee_display_name: str | None = Field(default=None, max_length=200)
    due_date_iso: str | None = Field(default=None, max_length=32)
    connection_id: str | None = None


class CreateIssueResponse(BaseModel):
    issue_key: str
    project_key: str
    summary: str
    browse_url: str | None = None
    is_mock: bool = False
    draft: DraftResponse


class DraftDetailsUpdateRequest(BaseModel):
    kind: str | None = Field(default=None, max_length=32)
    work_owner_user_id: str | None = None
    clear_work_owner: bool = False
    jira_assignee_display_name: str | None = Field(default=None, max_length=200)
    due_date_iso: str | None = Field(default=None, max_length=32)
    clear_flags: list[str] = Field(default_factory=list)


class DraftResponse(BaseModel):
    id: str
    meeting_id: str
    meeting_title: str | None = None
    item_id: str | None = None
    project_key: str
    jira_issue_key: str | None = None
    work_owner_user_id: str | None = None
    work_owner_name: str | None = None
    work_owner_reason: str
    jira_assignee_display_name: str | None = None
    resolved_due_date: str | None = None
    reviewer_user_id: str | None = None
    reviewer_name: str | None = None
    reviewer_reason: str
    status: str
    current_revision_id: str | None = None
    blocking_flags: list[str] = Field(default_factory=list)
    posted_comment_id: str | None = None
    posted_comment_url: str | None = None
    posted_at: datetime | None = None
    purged_at: datetime | None = None
    remote_issue_deleted: bool = False
    remote_updated_after_draft: bool = False
    remote_issue_status: str | None = None
    remote_issue_assignee: str | None = None
    current_revision: DraftRevisionResponse | None = None
    evidence_item: ExtractedItemResponse | None = None
    updated_at: datetime


class PostAttemptResponse(BaseModel):
    id: str
    draft_id: str
    revision_id: str
    content_hash: str
    idempotency_key: str
    jira_issue_key: str
    result_class: str
    http_status: int | None = None
    jira_comment_id: str | None = None
    error_code: str | None = None
    error_summary: str | None = None
    fields_synced: list[str] = Field(default_factory=list)
    field_sync_warning: str | None = None
    created_at: datetime
    completed_at: datetime | None = None


class AuditEventResponse(BaseModel):
    id: str
    actor_user_id: str | None = None
    actor_type: str
    action: str
    entity_type: str
    entity_id: str
    project_key: str | None = None
    revision_id: str | None = None
    outcome: str
    correlation_id: str
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class DirectoryUserResponse(BaseModel):
    id: str
    display_name: str
    email: str
    role: str
    is_active: bool = True
    project_keys: list[str] = Field(default_factory=list)


class JiraMemberSyncResponse(BaseModel):
    added: int
    existing: int
    project_keys: list[str] = Field(default_factory=list)
    source: str
    members: list[DirectoryUserResponse] = Field(default_factory=list)


class AliasCreateRequest(BaseModel):
    user_id: str
    alias_text: str = Field(min_length=1, max_length=128)


class AliasResponse(BaseModel):
    id: str
    user_id: str
    user_display_name: str | None = None
    alias_text: str
    approved: bool


class RetentionJobResponse(BaseModel):
    id: str
    scope: str
    target_id: str | None = None
    status: str
    items_purged: int
    items_skipped_legal_hold: int
    created_at: datetime
    completed_at: datetime | None = None


class DashboardSummaryResponse(BaseModel):
    meetings_processed: int
    drafts_awaiting_review: int
    needs_issue_triage: int
    blockers_awaiting_triage: int
    updates_posted: int
    failed_or_uncertain_posts: int
    jira_connected: bool
    jira_is_mock: bool
    llm_is_mock: bool
    recent_meetings: list[dict[str, Any]] = Field(default_factory=list)
    recent_posts: list[dict[str, Any]] = Field(default_factory=list)
