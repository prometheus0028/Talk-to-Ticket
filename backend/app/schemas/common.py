"""Common typed API schemas."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class ErrorResponse(BaseModel):
    code: str
    message: str
    correlation_id: str
    retryable: bool = False
    field_errors: dict[str, list[str]] = Field(default_factory=dict)
    next_action: str | None = None


class ModeStatus(BaseModel):
    jira_mode: str
    jira_is_mock: bool
    llm_provider: str
    llm_is_mock: bool
    transcription_provider: str
    transcription_is_mock: bool
    tts_provider: str = "browser"
    storage_backend: str = "local"
    worker_mode: str
    database_dialect: str
    ocr_enabled: bool
    oauth_configured: bool
    google_oauth_configured: bool = False
    service_account_configured: bool
    max_upload_mb: int
    max_pdf_pages: int
    max_audio_seconds: int
    allow_self_approval: bool
    demo_login_enabled: bool = False
    local_registration_enabled: bool = True
    free_plan_notes: list[str] = Field(default_factory=list)


class HealthResponse(BaseModel):
    status: str
    app_env: str
    version: str = "0.1.0"
    modes: dict[str, Any]
