"""Shared pytest fixtures with real Alembic migrations on isolated temp SQLite DB."""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings
from app.core.security import hash_password
from app.db.base import create_db_engine, get_db
from app.db.models import ProjectAccess, Tenant, User, UserRole
from app.main import create_app


@pytest.fixture()
def test_settings(tmp_path: Path) -> Settings:
    db_file = tmp_path / "test_ttt.db"
    return Settings(
        app_env="test",
        database_url=f"sqlite:///{db_file.as_posix()}",
        session_secret_key="test-only-session-secret-key-at-least-32-chars-long",
        token_encryption_key="replace-with-base64-url-safe-32-byte-fernet-key",
        atlassian_client_id="test-atlassian-client-id",
        atlassian_client_secret="test-atlassian-client-secret",
        atlassian_redirect_uri="http://testserver/api/v1/jira/connections/oauth/callback",
        frontend_base_url="http://localhost:5173",
        jira_mode="mock",
        llm_provider="mock",
        transcription_provider="mock",
        storage_local_dir=str(tmp_path / "uploads"),
    )


@pytest.fixture()
def db_session_factory(test_settings: Settings) -> Generator[sessionmaker[Session], None, None]:
    alembic_cfg = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
    alembic_cfg.set_main_option("sqlalchemy.url", test_settings.database_url)
    alembic_cfg.set_main_option("script_location", str(Path(__file__).resolve().parents[2] / "migrations"))
    command.upgrade(alembic_cfg, "head")
    engine = create_db_engine(test_settings)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
    try:
        yield factory
    finally:
        engine.dispose()


@pytest.fixture()
def db(db_session_factory: sessionmaker[Session]) -> Generator[Session, None, None]:
    session = db_session_factory()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture()
def client(
    test_settings: Settings, db_session_factory: sessionmaker[Session]
) -> Generator[TestClient, None, None]:
    app = create_app(test_settings)

    def _override_settings() -> Settings:
        return test_settings

    def _override_db() -> Generator[Session, None, None]:
        session = db_session_factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_settings] = _override_settings
    app.dependency_overrides[get_db] = _override_db
    with TestClient(app) as tc:
        yield tc


def create_user(
    db: Session,
    *,
    tenant_slug: str,
    email: str,
    display_name: str,
    role: str = UserRole.MEMBER.value,
    password: str = "StrongTestPass123!",
    projects: list[str] | None = None,
    can_approve: bool = False,
    can_admin: bool = False,
) -> User:
    from sqlalchemy import select

    tenant = db.scalar(select(Tenant).where(Tenant.slug == tenant_slug))
    if tenant is None:
        tenant = Tenant(slug=tenant_slug, name=f"Tenant {tenant_slug}")
        db.add(tenant)
        db.flush()
    user = User(
        tenant_id=tenant.id,
        email=email,
        display_name=display_name,
        password_hash=hash_password(password),
        role=role,
        is_active=True,
    )
    db.add(user)
    db.flush()
    for key in projects or []:
        db.add(
            ProjectAccess(
                tenant_id=tenant.id,
                user_id=user.id,
                project_key=key.upper(),
                can_read=True,
                can_approve=can_approve,
                can_admin=can_admin,
            )
        )
    db.commit()
    db.refresh(user)
    return user


def login_client(client: TestClient, email: str, password: str = "StrongTestPass123!") -> str:
    resp = client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert resp.status_code == 200, resp.text
    csrf: str = resp.json()["csrf_token"]
    return csrf
