"""Health check and non-secret public configuration endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app.core.config import Settings, get_settings
from app.schemas.common import HealthResponse, ModeStatus

router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthResponse)
def health(settings: Settings = Depends(get_settings)) -> HealthResponse:
    return HealthResponse(
        status="ok",
        app_env=settings.app_env,
        modes={
            "jira_mode": settings.jira_mode,
            "jira_is_mock": settings.is_mock_jira,
            "llm_provider": settings.llm_provider,
            "llm_is_mock": settings.is_mock_llm,
            "transcription_provider": settings.transcription_provider,
            "transcription_is_mock": settings.is_mock_stt,
            "tts_provider": settings.tts_provider,
            "storage_backend": settings.storage_backend,
        },
    )


@router.get("/config/public", response_model=ModeStatus)
def public_config(settings: Settings = Depends(get_settings)) -> ModeStatus:
    notes = [
        "Jira Cloud Free plan supports full REST API v3 and OAuth 2.0 (3LO) apps (up to 10 users).",
        "Free LLM options work via LLM_PROVIDER=openai_compatible "
        "(Google Gemini free tier, Groq, OpenRouter, or local Ollama).",
        "Speech-to-text supports Azure OpenAI Whisper, Groq Whisper free tier, or upload/paste.",
        "Text-to-speech supports Azure AI Speech Neural TTS or built-in browser SpeechSynthesis (playback-only).",
    ]
    return ModeStatus(
        jira_mode=settings.jira_mode,
        jira_is_mock=settings.is_mock_jira,
        llm_provider=settings.llm_provider,
        llm_is_mock=settings.is_mock_llm,
        transcription_provider=settings.transcription_provider,
        transcription_is_mock=settings.is_mock_stt,
        tts_provider=settings.tts_provider if settings.is_azure_tts else "browser",
        storage_backend=settings.storage_backend,
        worker_mode=settings.worker_mode,
        database_dialect="sqlite" if settings.is_sqlite else "postgresql",
        ocr_enabled=settings.ocr_enabled,
        oauth_configured=settings.has_oauth_credentials,
        google_oauth_configured=settings.has_google_oauth_credentials,
        service_account_configured=settings.has_service_account_credentials,
        max_upload_mb=settings.max_upload_mb,
        max_pdf_pages=settings.max_pdf_pages,
        max_audio_seconds=settings.max_audio_seconds,
        allow_self_approval=settings.allow_self_approval,
        demo_login_enabled=(not settings.is_production),
        local_registration_enabled=settings.local_registration_enabled,
        free_plan_notes=notes,
    )
