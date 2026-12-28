"""Structured logging with correlation ID propagation and strict secret redaction."""

from __future__ import annotations

import logging
import re
from contextvars import ContextVar
from typing import Any

import structlog

correlation_id_ctx: ContextVar[str] = ContextVar("correlation_id", default="-")

_REDACTED = "[REDACTED]"

_SENSITIVE_KEY_TOKENS = (
    "authorization",
    "cookie",
    "password",
    "secret",
    "token",
    "api_key",
    "apikey",
    "credential",
    "fernet",
    "access_token",
    "refresh_token",
    "client_secret",
    "transcript",
    "normalized_text",
    "source_text",
    "raw_text",
    "body_text",
    "adf_json",
    "csrf",
)

_BEARER_PATTERN = re.compile(r"(?i)(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}")
_EMAIL_TOKEN_PATTERN = re.compile(r"(?i)(api[_-]?key|token|secret)=([^&\s]+)")


def _is_sensitive_key(key: str) -> bool:
    lower = key.lower()
    return any(tok in lower for tok in _SENSITIVE_KEY_TOKENS)


def redact_string(value: str) -> str:
    """Scrub bearer/basic headers and query-string credentials from log strings."""
    cleaned = _BEARER_PATTERN.sub(r"\1 [REDACTED]", value)
    cleaned = _EMAIL_TOKEN_PATTERN.sub(r"\1=[REDACTED]", cleaned)
    return cleaned


def redact_value(value: Any, key: str = "") -> Any:
    """Recursively redact sensitive fields from mappings, lists, and strings."""
    if key and _is_sensitive_key(key):
        return _REDACTED
    if isinstance(value, dict):
        return {str(k): redact_value(v, str(k)) for k, v in value.items()}
    if isinstance(value, list):
        return [redact_value(item) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_value(item) for item in value)
    if isinstance(value, str):
        return redact_string(value)
    return value


def _redact_processor(
    logger: Any, method_name: str, event_dict: structlog.types.EventDict
) -> structlog.types.EventDict:
    event_dict.setdefault("correlation_id", correlation_id_ctx.get())
    redacted: dict[str, Any] = {}
    for k, v in event_dict.items():
        if k == "event" and isinstance(v, str):
            redacted[k] = redact_string(v)
        else:
            redacted[k] = redact_value(v, k)
    return redacted


def configure_logging(level: str = "INFO") -> None:
    """Configure structlog JSON output with redaction enabled."""
    logging.basicConfig(level=getattr(logging, level.upper(), logging.INFO), format="%(message)s")
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.stdlib.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            _redact_processor,
            structlog.processors.JSONRenderer(),
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )


def get_logger(name: str) -> structlog.stdlib.BoundLogger:
    """Return a structured logger bound to module name."""
    logger: structlog.stdlib.BoundLogger = structlog.get_logger(name)
    return logger
