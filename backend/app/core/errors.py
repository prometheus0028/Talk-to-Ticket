"""Typed API error envelope and safe FastAPI exception handlers."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.logging import correlation_id_ctx, get_logger

logger = get_logger(__name__)


class AppError(Exception):
    """Domain/HTTP error rendered in the canonical typed error contract."""

    def __init__(
        self,
        *,
        code: str,
        message: str,
        status_code: int = status.HTTP_400_BAD_REQUEST,
        retryable: bool = False,
        field_errors: dict[str, list[str]] | None = None,
        next_action: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.retryable = retryable
        self.field_errors = field_errors or {}
        self.next_action = next_action


def error_payload(
    *,
    code: str,
    message: str,
    retryable: bool = False,
    field_errors: dict[str, list[str]] | None = None,
    next_action: str | None = None,
) -> dict[str, Any]:
    """Build standard API error body without secrets or stack traces."""
    return {
        "code": code,
        "message": message,
        "correlation_id": correlation_id_ctx.get(),
        "retryable": retryable,
        "field_errors": field_errors or {},
        "next_action": next_action,
    }


def register_exception_handlers(app: FastAPI) -> None:
    """Attach safe, structured JSON exception handlers."""

    @app.exception_handler(AppError)
    async def handle_app_error(_request: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content=error_payload(
                code=exc.code,
                message=exc.message,
                retryable=exc.retryable,
                field_errors=exc.field_errors,
                next_action=exc.next_action,
            ),
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        fields: dict[str, list[str]] = {}
        for err in exc.errors():
            loc = ".".join(str(part) for part in err.get("loc", []) if part != "body")
            key = loc or "_request"
            fields.setdefault(key, []).append(str(err.get("msg", "Invalid value")))
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content=error_payload(
                code="VALIDATION_ERROR",
                message="Request validation failed.",
                field_errors=fields,
                next_action="Fix the highlighted input fields and try again.",
            ),
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_error(_request: Request, exc: StarletteHTTPException) -> JSONResponse:
        detail = exc.detail if isinstance(exc.detail, str) else "Request failed."
        return JSONResponse(
            status_code=exc.status_code,
            content=error_payload(
                code=f"HTTP_{exc.status_code}",
                message=detail,
            ),
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(_request: Request, exc: Exception) -> JSONResponse:
        logger.error("unhandled_exception", error_type=type(exc).__name__)
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=error_payload(
                code="INTERNAL_ERROR",
                message="An unexpected server error occurred.",
                retryable=True,
                next_action="Retry the action or share the correlation ID with an administrator.",
            ),
        )
