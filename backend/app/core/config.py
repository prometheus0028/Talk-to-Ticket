"""Application settings and provider mode detection."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

AppEnv = Literal["development", "test", "staging", "production"]
JiraMode = Literal["mock", "oauth_3lo", "service_account"]
LlmProvider = Literal["mock", "openai_compatible", "openai", "azure_openai"]
TranscriptionProvider = Literal[
    "unavailable", "mock", "openai_compatible", "openai", "azure_openai"
]
WorkerMode = Literal["durable_db", "in_process_dev", "queue_worker"]
StorageBackendKind = Literal["local", "s3", "azure_blob"]
TtsProvider = Literal["browser", "azure_speech"]
EmbeddingsProvider = Literal["none", "openai", "azure_openai", "openai_compatible", "mock_local"]
MalwareScanProvider = Literal["none", "clamav"]

_PLACEHOLDER_PREFIXES = ("replace-with-", "change-me")


def _is_placeholder(value: str) -> bool:
    stripped = value.strip()
    return not stripped or any(stripped.startswith(p) for p in _PLACEHOLDER_PREFIXES)


class Settings(BaseSettings):
    """Typed environment-backed configuration."""

    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Application
    app_env: AppEnv = "development"
    app_base_url: str = "http://localhost:8000"
    frontend_base_url: str = "http://localhost:5173"
    cors_origins: str = "http://localhost:5173"
    session_secret_key: str = "replace-with-64-char-random-hex-secret"  # noqa: S105
    token_encryption_key: str = "replace-with-base64-url-safe-32-byte-fernet-key"  # noqa: S105
    cookie_secure: bool = False
    session_cookie_name: str = "ttt_session"
    csrf_cookie_name: str = "ttt_csrf"
    csrf_header_name: str = "X-CSRF-Token"
    session_max_age_seconds: int = 60 * 60 * 12

    # Database
    database_url: str = "sqlite:///./data/talk_to_ticket.db"

    # Worker & Storage
    worker_mode: WorkerMode = "durable_db"
    storage_backend: StorageBackendKind = "local"
    storage_local_dir: str = "./data/uploads"
    s3_bucket: str = ""
    s3_endpoint_url: str = ""
    s3_region: str = "auto"
    s3_access_key_id: str = ""
    s3_secret_access_key: str = ""
    s3_prefix: str = "talk-to-ticket"
    azure_storage_connection_string: str = ""
    azure_storage_account_url: str = ""
    azure_storage_container: str = "talk-to-ticket"
    azure_storage_prefix: str = "uploads"
    max_upload_mb: int = Field(default=25, ge=1, le=200)
    max_pdf_pages: int = Field(default=100, ge=1, le=1000)
    max_audio_seconds: int = Field(default=3600, ge=30, le=14400)

    # Reviewer Notifications & Reminders (content-minimal; no transcripts ever sent)
    slack_webhook_url: str = ""
    teams_webhook_url: str = ""
    notification_webhook_url: str = ""
    smtp_host: str = ""
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_use_tls: bool = True
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_from_email: str = ""

    # Optional Meeting Auto-Capture Adapters (disabled by default; HTTPS APIs only)
    teams_capture_tenant_id: str = ""
    teams_capture_client_id: str = ""
    teams_capture_client_secret: str = ""
    teams_capture_organizer_user_id: str = ""
    zoom_capture_account_id: str = ""
    zoom_capture_client_id: str = ""
    zoom_capture_client_secret: str = ""
    gmeet_capture_service_account_json: str = ""
    gmeet_capture_folder_id: str = ""

    # Jira integration
    jira_mode: JiraMode = "mock"
    atlassian_client_id: str = ""
    atlassian_client_secret: str = ""
    atlassian_redirect_uri: str = "http://localhost:8000/api/v1/jira/connections/oauth/callback"
    atlassian_sso_redirect_uri: str = ""
    atlassian_sso_auto_provision: bool = True
    atlassian_scopes: str = "read:jira-work write:jira-work read:jira-user offline_access"
    google_client_id: str = ""
    google_client_secret: str = ""
    google_redirect_uri: str = ""
    jira_allowed_project_keys: str = "DEMO,ENG"
    jira_service_account_base_url: str = ""
    jira_service_account_email: str = ""
    jira_service_account_token: str = ""
    jira_request_timeout_seconds: float = 15.0
    oauth_state_ttl_seconds: int = 600

    # AI / LLM provider (supports free-plan OpenAI-compatible endpoints!)
    llm_provider: LlmProvider = "mock"
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = ""
    azure_openai_endpoint: str = ""
    azure_openai_api_key: str = ""
    azure_openai_deployment: str = "gpt-4o-mini"
    azure_openai_transcription_deployment: str = ""
    azure_openai_api_version: str = "2024-10-21"
    openai_api_key: str = ""
    openai_model: str = "gpt-4o-mini"

    # Optional Semantic / Vector Embeddings for Jira Issue Matching (disabled by default)
    embeddings_provider: EmbeddingsProvider = "none"
    embeddings_base_url: str = ""
    embeddings_api_key: str = ""
    embeddings_model: str = "text-embedding-3-small"
    azure_openai_embeddings_deployment: str = ""

    # Speech-to-text, Text-to-Speech (TTS) & OCR
    transcription_provider: TranscriptionProvider = "mock"
    transcription_base_url: str = ""
    transcription_api_key: str = ""
    transcription_model: str = "whisper-1"
    tts_provider: TtsProvider = "browser"
    azure_speech_key: str = ""
    azure_speech_region: str = ""
    azure_speech_voice: str = "en-US-JennyNeural"
    ocr_enabled: bool = False

    # Optional Malware Scanning on Uploads (disabled by default)
    malware_scan_provider: MalwareScanProvider = "none"
    clamav_host: str = "localhost"
    clamav_port: int = Field(default=3310, ge=1, le=65535)
    clamav_timeout_seconds: float = Field(default=10.0, ge=1.0, le=120.0)
    malware_scan_fail_closed: bool = True

    # Governance & Retention
    allow_self_approval: bool = True
    allow_local_registration: bool = True
    rate_limit_enabled: bool = True
    retention_raw_audio_hours: int = Field(default=24, ge=1)
    retention_uploaded_files_days: int = Field(default=90, ge=1)
    retention_transcripts_days: int = Field(default=90, ge=1)
    retention_extracted_items_days: int = Field(default=180, ge=1)
    retention_drafts_days: int = Field(default=365, ge=1)
    retention_jira_snapshots_days: int = Field(default=30, ge=1)
    retention_audit_days: int = Field(default=730, ge=30)

    @field_validator("cors_origins")
    @classmethod
    def _strip_cors(cls, value: str) -> str:
        return value.strip()

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def allowed_project_key_list(self) -> list[str]:
        return [k.strip().upper() for k in self.jira_allowed_project_keys.split(",") if k.strip()]

    @property
    def is_production(self) -> bool:
        return self.app_env in ("staging", "production")

    @property
    def local_registration_enabled(self) -> bool:
        """Disable self-service local workspace creation in staging/production."""
        return (not self.is_production) and self.allow_local_registration

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    @property
    def uses_dev_session_secret(self) -> bool:
        return _is_placeholder(self.session_secret_key)

    @property
    def uses_dev_encryption_key(self) -> bool:
        return _is_placeholder(self.token_encryption_key)

    def validate_runtime_safety(self) -> None:
        """Fail closed in staging/production if required secrets, HTTPS, or policies are unsafe."""
        if self.is_production:
            if _is_placeholder(self.session_secret_key):
                raise ValueError("SESSION_SECRET_KEY must be set to a real secret in production.")
            if _is_placeholder(self.token_encryption_key):
                raise ValueError("TOKEN_ENCRYPTION_KEY must be set to a Fernet key in production.")
            if not self.cookie_secure:
                raise ValueError("COOKIE_SECURE must be true in staging/production.")
            if self.is_sqlite:
                raise ValueError("SQLite is not supported for multi-user staging/production.")
            if self.app_env == "production":
                if not self.app_base_url.lower().startswith("https://"):
                    raise ValueError("APP_BASE_URL must use https:// in production.")
                if not self.frontend_base_url.lower().startswith("https://"):
                    raise ValueError("FRONTEND_BASE_URL must use https:// in production.")
                if "*" in self.cors_origin_list:
                    raise ValueError("CORS_ORIGINS must not contain wildcard '*' in production.")
        if self.storage_backend == "s3" and not self.s3_bucket.strip():
            raise ValueError("S3_BUCKET must be set when STORAGE_BACKEND=s3.")
        if self.storage_backend == "azure_blob":
            if not self.azure_storage_container.strip():
                raise ValueError("AZURE_STORAGE_CONTAINER must be set when STORAGE_BACKEND=azure_blob.")
            if not (self.azure_storage_connection_string.strip() or self.azure_storage_account_url.strip()):
                raise ValueError(
                    "Set AZURE_STORAGE_CONNECTION_STRING or AZURE_STORAGE_ACCOUNT_URL "
                    "when STORAGE_BACKEND=azure_blob."
                )
        if self.tts_provider == "azure_speech":
            if _is_placeholder(self.azure_speech_key) or not self.azure_speech_region.strip():
                raise ValueError(
                    "AZURE_SPEECH_KEY and AZURE_SPEECH_REGION must be set when TTS_PROVIDER=azure_speech."
                )

    @property
    def is_azure_tts(self) -> bool:
        return (
            self.tts_provider == "azure_speech"
            and not _is_placeholder(self.azure_speech_key)
            and bool(self.azure_speech_region.strip())
        )

    @property
    def effective_sso_redirect_uri(self) -> str:
        if self.atlassian_sso_redirect_uri.strip():
            return self.atlassian_sso_redirect_uri.strip()
        return f"{self.app_base_url.rstrip('/')}/api/v1/auth/atlassian/callback"

    @property
    def is_mock_jira(self) -> bool:
        return self.jira_mode == "mock"

    @property
    def is_mock_llm(self) -> bool:
        return self.llm_provider == "mock"

    @property
    def is_mock_stt(self) -> bool:
        return self.transcription_provider in ("mock", "unavailable")

    @property
    def has_oauth_credentials(self) -> bool:
        return (
            not _is_placeholder(self.atlassian_client_id)
            and not _is_placeholder(self.atlassian_client_secret)
        )

    @property
    def has_google_oauth_credentials(self) -> bool:
        return (
            not _is_placeholder(self.google_client_id)
            and not _is_placeholder(self.google_client_secret)
        )

    @property
    def effective_google_redirect_uri(self) -> str:
        if self.google_redirect_uri.strip():
            return self.google_redirect_uri.strip()
        return f"{self.app_base_url.rstrip('/')}/api/v1/auth/google/callback"

    @property
    def has_service_account_credentials(self) -> bool:
        return (
            bool(self.jira_service_account_base_url.strip())
            and bool(self.jira_service_account_email.strip())
            and not _is_placeholder(self.jira_service_account_token)
        )

    @property
    def has_smtp_email(self) -> bool:
        return bool(self.smtp_host.strip() and self.smtp_from_email.strip())

    @property
    def has_teams_capture(self) -> bool:
        return (
            not _is_placeholder(self.teams_capture_tenant_id)
            and not _is_placeholder(self.teams_capture_client_id)
            and not _is_placeholder(self.teams_capture_client_secret)
        )

    @property
    def has_zoom_capture(self) -> bool:
        return (
            not _is_placeholder(self.zoom_capture_account_id)
            and not _is_placeholder(self.zoom_capture_client_id)
            and not _is_placeholder(self.zoom_capture_client_secret)
        )

    @property
    def has_gmeet_capture(self) -> bool:
        return (
            not _is_placeholder(self.gmeet_capture_service_account_json)
            and not _is_placeholder(self.gmeet_capture_folder_id)
        )

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    def effective_llm_endpoint_info(self) -> dict[str, str | bool]:
        """Return safe non-secret metadata about the active LLM provider."""
        if self.llm_provider == "openai_compatible":
            return {
                "provider": "openai_compatible",
                "base_url": self.llm_base_url,
                "model": self.llm_model,
                "configured": bool(self.llm_base_url and self.llm_model and not _is_placeholder(self.llm_api_key)),
                "is_mock": False,
            }
        if self.llm_provider == "openai":
            return {
                "provider": "openai",
                "model": self.openai_model,
                "configured": not _is_placeholder(self.openai_api_key),
                "is_mock": False,
            }
        if self.llm_provider == "azure_openai":
            return {
                "provider": "azure_openai",
                "model": self.azure_openai_deployment,
                "configured": bool(
                    self.azure_openai_endpoint
                    and not _is_placeholder(self.azure_openai_api_key)
                ),
                "is_mock": False,
            }
        return {"provider": "mock", "model": "deterministic-mock", "configured": True, "is_mock": True}


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached settings instance."""
    settings = Settings()
    settings.validate_runtime_safety()
    return settings
