"""Slice 1 tests: authentication, CSRF, RBAC + project isolation, audit triggers, and log redaction."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.errors import AppError
from app.core.logging import redact_value
from app.core.policy import ensure_project_access, ensure_same_tenant
from app.db.models import UserRole
from app.services.audit_service import record_audit_event
from app.tests.conftest import create_user, login_client


def test_health_and_public_config_label_mock_mode(client: TestClient) -> None:
    resp = client.get("/api/v1/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["modes"]["jira_is_mock"] is True
    assert body["modes"]["llm_is_mock"] is True

    cfg = client.get("/api/v1/config/public")
    assert cfg.status_code == 200
    assert cfg.json()["jira_mode"] == "mock"
    assert len(cfg.json()["free_plan_notes"]) >= 1


def test_register_login_me_and_csrf_enforced(client: TestClient) -> None:
    reg = client.post(
        "/api/v1/auth/register",
        json={
            "email": "alice@example.com",
            "display_name": "Alice Test",
            "password": "SafePassword123!",
            "workspace_name": "Alice Workspace",
        },
    )
    assert reg.status_code == 201
    csrf = reg.json()["csrf_token"]
    assert "password_hash" not in reg.json()["user"]

    me = client.get("/api/v1/auth/me")
    assert me.status_code == 200
    assert me.json()["user"]["email"] == "alice@example.com"

    # State-changing request without CSRF header fails closed.
    bad_logout = client.post("/api/v1/auth/logout")
    assert bad_logout.status_code == 403
    assert bad_logout.json()["code"] == "CSRF_VALIDATION_FAILED"

    # Valid CSRF header succeeds.
    good_logout = client.post("/api/v1/auth/logout", headers={"X-CSRF-Token": csrf})
    assert good_logout.status_code == 204

    assert client.get("/api/v1/auth/me").status_code == 401


def test_tampered_session_cookie_rejected(client: TestClient) -> None:
    client.cookies.set("ttt_session", "tampered.invalid.cookie")
    resp = client.get("/api/v1/auth/me")
    assert resp.status_code == 401
    assert resp.json()["code"] == "SESSION_EXPIRED"


def test_system_worker_cannot_login_interactively(client: TestClient, db: Session) -> None:
    create_user(
        db,
        tenant_slug="t1",
        email="worker@t1.local",
        display_name="Background Worker",
        role=UserRole.SYSTEM_WORKER.value,
    )
    resp = client.post(
        "/api/v1/auth/login",
        json={"email": "worker@t1.local", "password": "StrongTestPass123!"},
    )
    assert resp.status_code == 403
    assert resp.json()["code"] == "FORBIDDEN_ACCOUNT"


def test_global_admin_role_cannot_bypass_project_access(db: Session) -> None:
    admin = create_user(
        db,
        tenant_slug="acme",
        email="admin@acme.local",
        display_name="Admin User",
        role=UserRole.PROJECT_ADMIN.value,
        projects=["DEMO"],
        can_approve=True,
        can_admin=True,
    )
    # Allowed project succeeds.
    ensure_project_access(db, admin, "DEMO", require_admin=True)
    # Unassigned restricted project must fail even for project_admin.
    with pytest.raises(AppError) as exc:
        ensure_project_access(db, admin, "SECRET")
    assert exc.value.status_code == 403
    assert exc.value.code == "PROJECT_ACCESS_DENIED"


def test_cross_tenant_isolation_returns_404(db: Session) -> None:
    user_a = create_user(db, tenant_slug="tenant-a", email="a@a.local", display_name="A")
    user_b = create_user(db, tenant_slug="tenant-b", email="b@b.local", display_name="B")
    with pytest.raises(AppError) as exc:
        ensure_same_tenant(user_a, user_b.tenant_id)
    assert exc.value.status_code == 404


def test_secret_and_transcript_redaction() -> None:
    sample = {
        "authorization": "Bearer super-secret-oauth-token-12345",
        "access_token": "eyJhbGciOiJIUzI1NiJ9.secret",
        "transcript": "Private meeting discussion text",
        "nested": {"note": "call with Basic dXNlcjpwYXNzMTIzNDU= failed"},
        "safe_key": "DEMO-101",
    }
    redacted = redact_value(sample)
    assert redacted["authorization"] == "[REDACTED]"
    assert redacted["access_token"] == "[REDACTED]"
    assert redacted["transcript"] == "[REDACTED]"
    assert "[REDACTED]" in redacted["nested"]["note"]
    assert "dXNlcjpwYXNzMTIzNDU=" not in redacted["nested"]["note"]
    assert redacted["safe_key"] == "DEMO-101"


def test_audit_events_are_append_only_via_trigger(db: Session) -> None:
    user = create_user(db, tenant_slug="audit-t", email="aud@t.local", display_name="Auditor")
    ev = record_audit_event(
        db,
        tenant_id=user.tenant_id,
        actor_user_id=user.id,
        action="CONNECTION_CREATED",
        entity_type="jira_connection",
        entity_id="conn-1",
        metadata={"access_token": "never-persist-me", "mode": "mock"},
    )
    db.commit()
    assert ev.metadata_json["access_token"] == "[REDACTED]"
    assert ev.metadata_json["mode"] == "mock"

    with pytest.raises(IntegrityError):
        db.execute(text("UPDATE audit_events SET action = 'TAMPERED' WHERE id = :id"), {"id": ev.id})
        db.commit()
    db.rollback()

    with pytest.raises(IntegrityError):
        db.execute(text("DELETE FROM audit_events WHERE id = :id"), {"id": ev.id})
        db.commit()
    db.rollback()


def test_production_settings_fail_closed_on_placeholders() -> None:
    with pytest.raises(ValueError, match="SESSION_SECRET_KEY"):
        Settings(_env_file=None, app_env="production").validate_runtime_safety()


def test_auth_login_wrong_password(client: TestClient, db: Session) -> None:
    create_user(db, tenant_slug="t-pw", email="u@pw.local", display_name="User")
    resp = client.post("/api/v1/auth/login", json={"email": "u@pw.local", "password": "wrong"})
    assert resp.status_code == 401
    assert resp.json()["code"] == "INVALID_CREDENTIALS"


def test_mock_connection_requires_auth(client: TestClient) -> None:
    resp = client.post("/api/v1/jira/connections/mock", json={})
    assert resp.status_code == 401


def test_logout_invalidates_csrf_flow(client: TestClient, db: Session) -> None:
    create_user(db, tenant_slug="t-out", email="o@out.local", display_name="Out", projects=["DEMO"])
    csrf = login_client(client, "o@out.local")
    assert client.post("/api/v1/auth/logout", headers={"X-CSRF-Token": "wrong"}).status_code == 403
    assert client.post("/api/v1/auth/logout", headers={"X-CSRF-Token": csrf}).status_code == 204
