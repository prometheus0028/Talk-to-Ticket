"""Tests for one-click Demo Mode login (dev/test only; strictly blocked in staging/production)."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.core.config import Settings, get_settings


def test_demo_login_enters_isolated_demo_workspace_and_blocks_in_production(client: TestClient) -> None:
    cfg_resp = client.get("/api/v1/config/public")
    assert cfg_resp.status_code == 200
    assert cfg_resp.json()["demo_login_enabled"] is True

    demo_resp = client.post("/api/v1/auth/demo")
    assert demo_resp.status_code == 200
    data = demo_resp.json()
    csrf = data["csrf_token"]
    assert data["user"]["email"] == "admin@demo.local"
    assert data["user"]["is_demo"] is True
    assert "DEMO" in data["user"]["authorized_project_keys"]

    # Calling protected API with minted cookie succeeds and sees the mock sandbox connection.
    conns_resp = client.get("/api/v1/jira/connections")
    assert conns_resp.status_code == 200
    conns = conns_resp.json()
    assert len(conns) >= 1
    mock_conn = next(c for c in conns if c["mode"] == "mock" and c["state"] == "CONNECTED")

    # Syncing Jira members inside Demo Mode must NOT create duplicate names.
    before_dir = client.get("/api/v1/users/directory").json()
    sync_resp = client.post("/api/v1/users/sync-jira", headers={"X-CSRF-Token": csrf})
    assert sync_resp.status_code == 200
    assert sync_resp.json()["added"] == 0
    after_dir = client.get("/api/v1/users/directory").json()
    assert len(after_dir) == len(before_dir)
    names = [u["display_name"] for u in after_dir]
    assert len(names) == len(set(names))

    # OAuth connect inside Demo Mode is strictly rejected (must leave demo & use login page).
    oauth_in_demo = client.post(
        "/api/v1/jira/connections/oauth/start",
        json={},
        headers={"X-CSRF-Token": csrf},
    )
    assert oauth_in_demo.status_code == 403
    assert oauth_in_demo.json()["code"] == "DEMO_OAUTH_DISABLED"

    # Disconnecting removes the connection completely from GET /api/v1/jira/connections.
    disc_resp = client.delete(
        f"/api/v1/jira/connections/{mock_conn['id']}",
        headers={"X-CSRF-Token": csrf},
    )
    assert disc_resp.status_code == 200
    remaining = client.get("/api/v1/jira/connections").json()
    assert all(c["id"] != mock_conn["id"] for c in remaining)

    # Demo mode AND local self-registration must be disabled and return 403 in production.
    override_settings = client.app.dependency_overrides[get_settings]  # type: ignore[attr-defined]
    base_cfg: Settings = override_settings()
    orig_env = base_cfg.app_env
    try:
        base_cfg.app_env = "production"
        prod_cfg = client.get("/api/v1/config/public")
        assert prod_cfg.status_code == 200
        assert prod_cfg.json()["demo_login_enabled"] is False
        assert prod_cfg.json()["local_registration_enabled"] is False

        prod_demo = client.post("/api/v1/auth/demo")
        assert prod_demo.status_code == 403
        assert prod_demo.json()["code"] == "DEMO_MODE_DISABLED"

        prod_reg = client.post(
            "/api/v1/auth/register",
            json={
                "email": "attacker@fake.local",
                "display_name": "Fake User",
                "password": "Password123!",
                "workspace_name": "Fake WS",
            },
        )
        assert prod_reg.status_code == 403
        assert prod_reg.json()["code"] == "REGISTRATION_DISABLED"
    finally:
        base_cfg.app_env = orig_env
