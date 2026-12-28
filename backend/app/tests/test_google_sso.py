"""Tests for Google OAuth 2.0 (PKCE + signed state + verified email enforcement)."""

from __future__ import annotations

from urllib.parse import parse_qs, urlparse

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from app.api.auth import GOOGLE_TOKEN_URL, GOOGLE_USERINFO_URL
from app.core.config import Settings, get_settings


def test_google_sso_unconfigured_and_verified_callback(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _ = monkeypatch
    override_settings = client.app.dependency_overrides[get_settings]  # type: ignore[attr-defined]
    cfg: Settings = override_settings()
    orig_id, orig_secret = cfg.google_client_id, cfg.google_client_secret

    try:
        # Unconfigured state
        cfg.google_client_id = ""
        cfg.google_client_secret = ""
        pub = client.get("/api/v1/config/public").json()
        assert pub["google_oauth_configured"] is False
        unconf = client.post("/api/v1/auth/google/start")
        assert unconf.status_code == 400
        assert unconf.json()["code"] == "GOOGLE_OAUTH_NOT_CONFIGURED"

        # Configured state with PKCE S256 + state cookie
        cfg.google_client_id = "test-google-client-id"
        cfg.google_client_secret = "test-google-client-secret"
        pub2 = client.get("/api/v1/config/public").json()
        assert pub2["google_oauth_configured"] is True

        start = client.post("/api/v1/auth/google/start")
        assert start.status_code == 200
        parsed = urlparse(start.json()["authorization_url"])
        qs = parse_qs(parsed.query)
        assert parsed.netloc == "accounts.google.com"
        assert qs["code_challenge_method"] == ["S256"]
        assert qs["scope"] == ["openid email profile"]
        state = qs["state"][0]

        # Mismatched state is rejected
        bad_state = client.get(
            "/api/v1/auth/google/callback?code=abc&state=wrong-state",
            follow_redirects=False,
        )
        assert bad_state.status_code == 400
        assert bad_state.json()["code"] == "SSO_STATE_MISMATCH"

        # Unverified Google email is rejected
        with respx.mock:
            respx.post(GOOGLE_TOKEN_URL).mock(
                return_value=httpx.Response(200, json={"access_token": "tok-unverified"})
            )
            respx.get(GOOGLE_USERINFO_URL).mock(
                return_value=httpx.Response(
                    200,
                    json={"email": "unv@example.com", "email_verified": False, "name": "Unverified"},
                )
            )
            unv = client.get(
                f"/api/v1/auth/google/callback?code=abc&state={state}",
                follow_redirects=False,
            )
            assert unv.status_code == 403
            assert unv.json()["code"] == "GOOGLE_EMAIL_UNVERIFIED"

        # Verified Google email provisions user and sets session cookie
        start2 = client.post("/api/v1/auth/google/start")
        state2 = parse_qs(urlparse(start2.json()["authorization_url"]).query)["state"][0]
        with respx.mock:
            respx.post(GOOGLE_TOKEN_URL).mock(
                return_value=httpx.Response(200, json={"access_token": "tok-verified"})
            )
            respx.get(GOOGLE_USERINFO_URL).mock(
                return_value=httpx.Response(
                    200,
                    json={"email": "alice@company.com", "email_verified": True, "name": "Alice Smith"},
                )
            )
            ok = client.get(
                f"/api/v1/auth/google/callback?code=xyz&state={state2}",
                follow_redirects=False,
            )
            assert ok.status_code == 302
            assert ok.headers["location"].endswith("/")

        me = client.get("/api/v1/auth/me")
        assert me.status_code == 200
        assert me.json()["user"]["email"] == "alice@company.com"
        assert me.json()["user"]["display_name"] == "Alice Smith"
    finally:
        cfg.google_client_id = orig_id
        cfg.google_client_secret = orig_secret
