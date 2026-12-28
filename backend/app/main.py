"""FastAPI application factory for Talk to Ticket."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware

from app.api import auth, events, governance, health, integrations, jira, meetings, speech, webhooks, workflow
from app.core.config import Settings, get_settings
from app.core.errors import register_exception_handlers
from app.core.logging import configure_logging, correlation_id_ctx, get_logger
from app.db.base import init_db_runtime

logger = get_logger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    """Construct and configure the Talk to Ticket FastAPI application."""
    cfg = settings or get_settings()
    configure_logging("INFO")

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        init_db_runtime(cfg)
        if cfg.uses_dev_session_secret or cfg.uses_dev_encryption_key:
            logger.warning(
                "using_dev_placeholder_keys",
                app_env=cfg.app_env,
                hint="Generate real secrets in .env before any shared deployment.",
            )
        logger.info(
            "app_started",
            app_env=cfg.app_env,
            jira_mode=cfg.jira_mode,
            llm_provider=cfg.llm_provider,
            transcription_provider=cfg.transcription_provider,
        )
        yield

    app = FastAPI(
        title="Talk to Ticket API",
        version="0.1.0",
        description="Evidence-backed meeting-to-Jira draft and approval workspace.",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origin_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "X-CSRF-Token", "X-Correlation-ID", "Idempotency-Key"],
    )

    @app.middleware("http")
    async def add_correlation_and_security_headers(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        incoming_cid = request.headers.get("X-Correlation-ID")
        cid = incoming_cid[:64] if incoming_cid else uuid.uuid4().hex
        token = correlation_id_ctx.set(cid)
        try:
            response = await call_next(request)
        finally:
            correlation_id_ctx.reset(token)
        response.headers["X-Correlation-ID"] = cid
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"] = "camera=(), geolocation=(), microphone=(self)"
        response.headers["Content-Security-Policy"] = (
            "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
        )
        if cfg.cookie_secure or cfg.is_production:
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        if request.url.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
            response.headers.setdefault("Pragma", "no-cache")
        return response

    register_exception_handlers(app)

    api_prefix = "/api/v1"
    app.include_router(health.router, prefix=api_prefix)
    app.include_router(auth.router, prefix=api_prefix)
    app.include_router(jira.router, prefix=api_prefix)
    app.include_router(meetings.router, prefix=api_prefix)
    app.include_router(speech.router, prefix=api_prefix)
    app.include_router(workflow.router, prefix=api_prefix)
    app.include_router(governance.router, prefix=api_prefix)
    app.include_router(integrations.router, prefix=api_prefix)
    app.include_router(events.router, prefix=api_prefix)
    app.include_router(webhooks.router, prefix=api_prefix)

    return app


app = create_app()
