"""SQLAlchemy 2.0 database engine, declarative base, and session factory."""

from __future__ import annotations

from collections.abc import Generator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import Settings, get_settings


def utcnow() -> datetime:
    """Return current timezone-aware UTC datetime."""
    return datetime.now(UTC)


class Base(DeclarativeBase):
    """Canonical SQLAlchemy declarative base."""


def _ensure_sqlite_parent_dir(database_url: str) -> None:
    if database_url.startswith("sqlite:///") and ":memory:" not in database_url:
        raw_path = database_url.removeprefix("sqlite:///")
        if raw_path:
            Path(raw_path).resolve().parent.mkdir(parents=True, exist_ok=True)


def create_db_engine(settings: Settings | None = None) -> Engine:
    """Build SQLAlchemy engine configured for SQLite (local) or PostgreSQL (production)."""
    cfg = settings or get_settings()
    _ensure_sqlite_parent_dir(cfg.database_url)
    connect_args: dict[str, Any] = {}
    if cfg.is_sqlite:
        connect_args["check_same_thread"] = False
        connect_args["timeout"] = 30.0
    engine = create_engine(
        cfg.database_url,
        connect_args=connect_args,
        future=True,
        pool_pre_ping=True,
    )
    if cfg.is_sqlite:

        @event.listens_for(engine, "connect")
        def _set_sqlite_pragmas(dbapi_connection: Any, _connection_record: Any) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA busy_timeout=5000")
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.close()

    return engine


_engine: Engine | None = None
_session_factory: sessionmaker[Session] | None = None


def init_db_runtime(settings: Settings | None = None) -> tuple[Engine, sessionmaker[Session]]:
    """Initialize global engine and session factory (used by FastAPI app startup)."""
    global _engine, _session_factory
    _engine = create_db_engine(settings)
    _session_factory = sessionmaker(bind=_engine, autoflush=False, autocommit=False, future=True)
    return _engine, _session_factory


def get_session_factory() -> sessionmaker[Session]:
    """Return active sessionmaker, initializing from default settings if needed."""
    global _session_factory
    if _session_factory is None:
        init_db_runtime()
    if _session_factory is None:
        raise RuntimeError("Database session factory failed to initialize.")
    return _session_factory


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency yielding a scoped SQLAlchemy session."""
    factory = get_session_factory()
    session = factory()
    try:
        yield session
    finally:
        session.close()
