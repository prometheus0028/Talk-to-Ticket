"""Session authentication endpoints (register, login, logout, current user)."""

from __future__ import annotations

import re
import secrets
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Cookie, Depends, Query, Response, status
from fastapi.responses import RedirectResponse
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, get_auth_context, get_session_manager, require_csrf
from app.core.config import Settings, get_settings
from app.core.crypto import TokenCipher, sha256_hex
from app.core.errors import AppError
from app.core.policy import ensure_interactive_user, get_authorized_project_keys
from app.core.rate_limit import rate_limit_dependency
from app.core.security import SessionManager, _effective_session_secret, hash_password, verify_password
from app.db.base import get_db
from app.db.models import (
    JiraConnection,
    JiraConnectionState,
    JiraSite,
    ProjectAccess,
    RevokedSession,
    Tenant,
    User,
    UserRole,
)
from app.integrations.jira.base import JiraAdapterError, JiraProjectDTO, JiraSiteDTO
from app.integrations.jira.cloud_adapter import JiraCloudAdapter
from app.integrations.jira.oauth import ATLASSIAN_AUTHORIZE_URL, ATLASSIAN_TOKEN_URL, generate_pkce_pair
from app.schemas.auth import LoginRequest, RegisterRequest, SessionResponse, UserResponse
from app.services.audit_service import record_audit_event

_SSO_COOKIE_NAME = "ttt_sso_state"
_GOOGLE_SSO_COOKIE_NAME = "ttt_google_sso_state"
GOOGLE_AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105
GOOGLE_USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"

router = APIRouter(prefix="/auth", tags=["auth"])


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")
    return slug[:48] or "workspace"


def _set_session_cookies(
    response: Response, settings: Settings, session_token: str, csrf_token: str
) -> None:
    response.set_cookie(
        key=settings.session_cookie_name,
        value=session_token,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
        max_age=settings.session_max_age_seconds,
        path="/",
    )
    response.set_cookie(
        key=settings.csrf_cookie_name,
        value=csrf_token,
        httponly=False,
        samesite="lax",
        secure=settings.cookie_secure,
        max_age=settings.session_max_age_seconds,
        path="/",
    )


def _to_user_response(db: Session, user: User) -> UserResponse:
    return UserResponse(
        id=user.id,
        tenant_id=user.tenant_id,
        email=user.email,
        display_name=user.display_name,
        role=user.role,
        is_demo=user.is_demo,
        authorized_project_keys=sorted(get_authorized_project_keys(db, user)),
    )


_COMMON_WEAK_PASSWORDS = frozenset(
    {
        "password",
        "password1",
        "password123",
        "12345678",
        "123456789",
        "1234567890",
        "qwerty123",
        "admin123",
        "letmein1",
    }
)


def _validate_password_strength(password: str) -> None:
    if len(password) < 8 or password.lower() in _COMMON_WEAK_PASSWORDS:
        raise AppError(
            code="WEAK_PASSWORD",
            message="Choose a stronger password (at least 8 characters with letters and numbers).",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    if not (re.search(r"[A-Za-z]", password) and re.search(r"\d", password)):
        raise AppError(
            code="WEAK_PASSWORD",
            message="Password must include at least one letter and one number.",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )


@router.post("/register", response_model=SessionResponse, status_code=status.HTTP_201_CREATED)
def register(
    payload: RegisterRequest,
    response: Response,
    _rl: None = Depends(rate_limit_dependency("auth_register", limit=10, window_seconds=60)),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    session_manager: SessionManager = Depends(get_session_manager),
) -> SessionResponse:
    if not settings.local_registration_enabled:
        raise AppError(
            code="REGISTRATION_DISABLED",
            message="Self-registration is disabled in this environment. Use Sign in with Atlassian.",
            status_code=status.HTTP_403_FORBIDDEN,
        )
    email = payload.email.strip().lower()
    if "@" not in email or "." not in email.split("@", 1)[-1]:
        raise AppError(
            code="INVALID_EMAIL",
            message="Please enter a valid email address.",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    _validate_password_strength(payload.password)
    existing = db.scalar(select(User).where(User.email == email))
    if existing is not None:
        raise AppError(
            code="EMAIL_ALREADY_EXISTS",
            message="An account with this email already exists.",
            status_code=status.HTTP_409_CONFLICT,
            next_action="Sign in instead or use a different email address.",
        )

    base_slug = _slugify(payload.workspace_name)
    slug = base_slug
    counter = 1
    while db.scalar(select(Tenant).where(Tenant.slug == slug)) is not None:
        counter += 1
        slug = f"{base_slug}-{counter}"

    tenant = Tenant(
        slug=slug,
        name=payload.workspace_name.strip(),
        allow_self_approval=settings.allow_self_approval,
    )
    db.add(tenant)
    db.flush()

    user = User(
        tenant_id=tenant.id,
        email=email,
        display_name=payload.display_name.strip(),
        password_hash=hash_password(payload.password),
        role=UserRole.PROJECT_ADMIN.value,
        is_active=True,
        is_demo=False,
    )
    db.add(user)
    db.flush()

    for key in settings.allowed_project_key_list:
        db.add(
            ProjectAccess(
                tenant_id=tenant.id,
                user_id=user.id,
                project_key=key,
                can_read=True,
                can_approve=True,
                can_admin=True,
                is_project_lead=True,
            )
        )

    record_audit_event(
        db,
        tenant_id=tenant.id,
        actor_user_id=user.id,
        action="USER_REGISTERED",
        entity_type="user",
        entity_id=user.id,
        metadata={"role": user.role},
    )
    db.commit()

    session_token, csrf_token = session_manager.create_session_token(
        user_id=user.id, tenant_id=tenant.id
    )
    _set_session_cookies(response, settings, session_token, csrf_token)
    return SessionResponse(user=_to_user_response(db, user), csrf_token=csrf_token)


@router.post("/login", response_model=SessionResponse)
def login(
    payload: LoginRequest,
    response: Response,
    _rl: None = Depends(rate_limit_dependency("auth_login", limit=15, window_seconds=60)),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    session_manager: SessionManager = Depends(get_session_manager),
) -> SessionResponse:
    email = payload.email.strip().lower()
    user = db.scalar(select(User).where(User.email == email))
    if user is None or not verify_password(payload.password, user.password_hash):
        raise AppError(
            code="INVALID_CREDENTIALS",
            message="Incorrect email or password.",
            status_code=status.HTTP_401_UNAUTHORIZED,
            next_action="Check your credentials and try again.",
        )
    ensure_interactive_user(user)
    session_token, csrf_token = session_manager.create_session_token(
        user_id=user.id, tenant_id=user.tenant_id
    )
    _set_session_cookies(response, settings, session_token, csrf_token)
    return SessionResponse(user=_to_user_response(db, user), csrf_token=csrf_token)


@router.post("/demo", response_model=SessionResponse)
def enter_demo_mode(
    response: Response,
    _rl: None = Depends(rate_limit_dependency("auth_demo", limit=20, window_seconds=60)),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    session_manager: SessionManager = Depends(get_session_manager),
) -> SessionResponse:
    """Start an isolated synthetic demo session (disabled in staging and production)."""
    if settings.is_production:
        raise AppError(
            code="DEMO_MODE_DISABLED",
            message="Demo mode is disabled in staging and production.",
            status_code=status.HTTP_403_FORBIDDEN,
        )
    from app.db.seed import seed_demo_workspace

    # Always seed demo workspace using mock adapters so entering demo never calls live Jira/LLM APIs.
    demo_settings = settings.model_copy(update={"jira_mode": "mock", "llm_provider": "mock"})
    seeded = seed_demo_workspace(db, settings=demo_settings)
    user = db.get(User, seeded["admin@demo.local"])
    if user is None or not user.is_demo or not user.is_active:
        raise AppError(
            code="DEMO_ACCOUNT_UNAVAILABLE",
            message="Demo workspace account could not be initialized.",
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )
    record_audit_event(
        db,
        tenant_id=user.tenant_id,
        actor_user_id=user.id,
        action="DEMO_SESSION_STARTED",
        entity_type="user",
        entity_id=user.id,
    )
    db.commit()
    session_token, csrf_token = session_manager.create_session_token(
        user_id=user.id, tenant_id=user.tenant_id
    )
    _set_session_cookies(response, settings, session_token, csrf_token)
    return SessionResponse(user=_to_user_response(db, user), csrf_token=csrf_token)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(
    response: Response,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> None:
    nonce_hash = sha256_hex(auth.session_nonce)
    if db.scalar(select(RevokedSession.id).where(RevokedSession.nonce_hash == nonce_hash)) is None:
        db.add(
            RevokedSession(
                nonce_hash=nonce_hash,
                user_id=auth.user.id,
                expires_at=datetime.now(UTC) + timedelta(seconds=settings.session_max_age_seconds),
            )
        )
        record_audit_event(
            db,
            tenant_id=auth.user.tenant_id,
            actor_user_id=auth.user.id,
            action="USER_LOGOUT",
            entity_type="user",
            entity_id=auth.user.id,
        )
        db.commit()
    response.delete_cookie(settings.session_cookie_name, path="/")
    response.delete_cookie(settings.csrf_cookie_name, path="/")


@router.get("/me", response_model=SessionResponse)
def me(
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> SessionResponse:
    return SessionResponse(user=_to_user_response(db, auth.user), csrf_token=auth.session_csrf)


def _sso_serializer(settings: Settings) -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(secret_key=_effective_session_secret(settings), salt="ttt-atlassian-sso-v1")


def _exchange_sso_code_and_fetch_context(
    settings: Settings,
    code: str,
    code_verifier: str | None = None,
) -> dict[str, object]:
    """Exchange SSO OAuth code, fetch verified profile, accessible Jira sites, and project list."""
    token_payload: dict[str, str] = {
        "grant_type": "authorization_code",
        "client_id": settings.atlassian_client_id,
        "client_secret": settings.atlassian_client_secret,
        "code": code,
        "redirect_uri": settings.effective_sso_redirect_uri,
    }
    if code_verifier:
        token_payload["code_verifier"] = code_verifier
    with httpx.Client(timeout=settings.jira_request_timeout_seconds) as http:
        token_resp = http.post(ATLASSIAN_TOKEN_URL, json=token_payload)
        if token_resp.status_code >= 400:
            raise AppError(
                code="SSO_TOKEN_EXCHANGE_FAILED",
                message="Atlassian rejected SSO authorization code exchange.",
                status_code=status.HTTP_502_BAD_GATEWAY,
            )
        token_data = token_resp.json()
        access_token = str(token_data.get("access_token", ""))
        if not access_token:
            raise AppError(
                code="SSO_TOKEN_MISSING",
                message="Atlassian did not return an access token.",
                status_code=status.HTTP_502_BAD_GATEWAY,
            )
        me_resp = http.get(
            "https://api.atlassian.com/me",
            headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
        )
        if me_resp.status_code >= 400:
            raise AppError(
                code="SSO_PROFILE_FAILED",
                message="Could not fetch Atlassian profile for SSO sign-in.",
                status_code=status.HTTP_502_BAD_GATEWAY,
            )
        profile = me_resp.json()
        if not isinstance(profile, dict):
            raise AppError(
                code="SSO_PROFILE_INVALID",
                message="Invalid profile response from Atlassian.",
                status_code=status.HTTP_502_BAD_GATEWAY,
            )

    sites: list[JiraSiteDTO] = []
    projects: list[JiraProjectDTO] = []
    hierarchy: dict[str, dict[str, bool]] = {}
    adapter = JiraCloudAdapter(
        mode="oauth_3lo",
        api_base_url="https://api.atlassian.com",
        browse_base_url="https://api.atlassian.com",
        access_token=access_token,
        timeout_seconds=settings.jira_request_timeout_seconds,
    )
    try:
        sites = adapter.list_sites()
        if sites:
            site_adapter = JiraCloudAdapter(
                mode="oauth_3lo",
                api_base_url=f"https://api.atlassian.com/ex/jira/{sites[0].cloud_id}",
                browse_base_url=sites[0].url,
                access_token=access_token,
                timeout_seconds=settings.jira_request_timeout_seconds,
            )
            try:
                projects = site_adapter.list_projects()
                hierarchy = site_adapter.get_user_hierarchy([p.key for p in projects if p.key])
            except JiraAdapterError:
                projects = []
                hierarchy = {}
            finally:
                site_adapter.close()
    except JiraAdapterError:
        sites = []
    finally:
        adapter.close()

    return {
        "profile": profile,
        "access_token": access_token,
        "refresh_token": str(token_data.get("refresh_token", "")),
        "expires_in": int(token_data.get("expires_in", 3600)),
        "scope": str(token_data.get("scope", settings.atlassian_scopes)),
        "sites": sites,
        "projects": projects,
        "hierarchy": hierarchy,
    }


def _upsert_sso_jira_connection(
    db: Session,
    *,
    settings: Settings,
    user: User,
    account_id: str,
    display_name: str,
    email: str,
    access_token: str,
    refresh_token: str,
    expires_in: int,
    scope_str: str,
    sites: list[JiraSiteDTO],
    projects: list[JiraProjectDTO],
) -> None:
    if not sites or not access_token:
        return
    cipher = TokenCipher(settings)
    primary = sites[0]
    project_keys = sorted({p.key.upper() for p in projects if p.key})
    conn = db.scalar(
        select(JiraConnection).where(
            JiraConnection.tenant_id == user.tenant_id,
            JiraConnection.cloud_id == primary.cloud_id,
            JiraConnection.scope == "workspace",
        )
    )
    if conn is None:
        conn = JiraConnection(
            tenant_id=user.tenant_id,
            user_id=user.id,
            mode="oauth_3lo",
            scope="workspace",
            state=JiraConnectionState.CONNECTED.value,
            account_display_name=display_name or None,
            account_email=email or None,
            jira_account_id=account_id,
            cloud_id=primary.cloud_id,
            site_name=primary.name,
            site_url=primary.url,
            selected_project_keys=project_keys,
            scopes=scope_str.split(),
            can_read_issues=True,
            can_create_comments=True,
            access_token_encrypted=cipher.encrypt(access_token),
            refresh_token_encrypted=cipher.encrypt(refresh_token) if refresh_token else None,
            token_expires_at=datetime.now(UTC) + timedelta(seconds=expires_in),
            last_validated_at=datetime.now(UTC),
        )
        db.add(conn)
        db.flush()
    else:
        conn.state = JiraConnectionState.CONNECTED.value
        conn.access_token_encrypted = cipher.encrypt(access_token)
        if refresh_token:
            conn.refresh_token_encrypted = cipher.encrypt(refresh_token)
        conn.token_expires_at = datetime.now(UTC) + timedelta(seconds=expires_in)
        merged_keys = sorted(set(conn.selected_project_keys or []) | set(project_keys))
        conn.selected_project_keys = merged_keys
        conn.can_read_issues = True
        conn.can_create_comments = True
        conn.last_validated_at = datetime.now(UTC)

    existing_cloud_ids = {
        s.cloud_id for s in db.scalars(select(JiraSite).where(JiraSite.connection_id == conn.id)).all()
    }
    for idx, site in enumerate(sites):
        if site.cloud_id not in existing_cloud_ids:
            db.add(
                JiraSite(
                    connection_id=conn.id,
                    tenant_id=user.tenant_id,
                    cloud_id=site.cloud_id,
                    name=site.name,
                    url=site.url,
                    scopes=site.scopes,
                    is_selected=(idx == 0),
                )
            )


@router.post("/atlassian/start")
def start_atlassian_sso(
    response: Response,
    _rl: None = Depends(rate_limit_dependency("auth_sso_start", limit=20, window_seconds=60)),
    settings: Settings = Depends(get_settings),
) -> dict[str, str]:
    """Start one-click 'Sign in with Atlassian' OAuth 2.0 flow with signed HttpOnly CSRF state and PKCE."""
    if not settings.has_oauth_credentials:
        raise AppError(
            code="OAUTH_NOT_CONFIGURED",
            message="Atlassian OAuth credentials are not configured on the server.",
            status_code=status.HTTP_400_BAD_REQUEST,
        )
    nonce = secrets.token_urlsafe(24)
    code_verifier, code_challenge = generate_pkce_pair()
    signed_state = _sso_serializer(settings).dumps({"nonce": nonce, "cv": code_verifier})
    response.set_cookie(
        key=_SSO_COOKIE_NAME,
        value=signed_state,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
        max_age=600,
        path="/",
    )
    params = {
        "audience": "api.atlassian.com",
        "client_id": settings.atlassian_client_id,
        "scope": "read:me read:jira-user read:jira-work write:jira-work offline_access",
        "redirect_uri": settings.effective_sso_redirect_uri,
        "state": nonce,
        "response_type": "code",
        "prompt": "consent",
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    return {"authorization_url": f"{ATLASSIAN_AUTHORIZE_URL}?{urlencode(params)}"}


@router.get("/atlassian/callback")
def atlassian_sso_callback(
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    error: str | None = Query(default=None),
    sso_cookie: str | None = Cookie(default=None, alias=_SSO_COOKIE_NAME),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    session_manager: SessionManager = Depends(get_session_manager),
) -> RedirectResponse:
    """Verify state, auto-provision workspace & all accessible Jira sites/projects, and issue session."""
    frontend = settings.frontend_base_url.rstrip("/")
    if error or not code or not state or not sso_cookie:
        err_resp = RedirectResponse(
            url=f"{frontend}/login?{urlencode({'sso_error': error or 'missing_parameters'})}",
            status_code=status.HTTP_302_FOUND,
        )
        err_resp.delete_cookie(_SSO_COOKIE_NAME, path="/")
        return err_resp
    try:
        data = _sso_serializer(settings).loads(sso_cookie, max_age=600)
        expected_nonce = str(data.get("nonce", ""))
        code_verifier = str(data.get("cv", "")) or None
    except (BadSignature, SignatureExpired) as exc:
        raise AppError(
            code="SSO_STATE_INVALID",
            message="Invalid or expired SSO state. Please try signing in again.",
            status_code=status.HTTP_400_BAD_REQUEST,
        ) from exc
    if not expected_nonce or not secrets.compare_digest(expected_nonce, state):
        raise AppError(
            code="SSO_STATE_MISMATCH",
            message="SSO state mismatch detected.",
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    ctx = (
        _exchange_sso_code_and_fetch_context(settings, code, code_verifier)
        if code_verifier
        else _exchange_sso_code_and_fetch_context(settings, code)
    )
    profile_raw = ctx.get("profile")
    profile: dict[str, object] = profile_raw if isinstance(profile_raw, dict) else {}
    sites_raw = ctx.get("sites")
    sites: list[JiraSiteDTO] = sites_raw if isinstance(sites_raw, list) else []
    projects_raw = ctx.get("projects")
    projects: list[JiraProjectDTO] = projects_raw if isinstance(projects_raw, list) else []
    hierarchy_raw = ctx.get("hierarchy")
    hierarchy: dict[str, dict[str, bool]] = hierarchy_raw if isinstance(hierarchy_raw, dict) else {}

    # Derive the user's true role strictly from Jira permissions (never blindly making first user admin).
    is_global_admin = bool(hierarchy.get("__global__", {}).get("is_global_admin", False))
    has_any_proj_admin = any(
        bool(hierarchy.get(p.key.upper(), {}).get("can_admin", False)) for p in projects if p.key
    )
    has_any_proj_approve = any(
        bool(hierarchy.get(p.key.upper(), {}).get("can_approve", False)) for p in projects if p.key
    )
    if is_global_admin or has_any_proj_admin:
        derived_role = UserRole.PROJECT_ADMIN.value
    elif has_any_proj_approve:
        derived_role = UserRole.TEAM_LEAD.value
    else:
        derived_role = UserRole.MEMBER.value

    account_id = str(profile.get("account_id") or profile.get("accountId") or "").strip()
    display_name = str(profile.get("name") or profile.get("displayName") or "").strip() or "Jira User"
    email = str(profile.get("email") or "").strip().lower()
    if not account_id:
        raise AppError(
            code="SSO_ACCOUNT_ID_MISSING",
            message="Atlassian profile did not include a verified account ID.",
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    user = db.scalar(select(User).where(User.jira_account_id == account_id))
    email_verified = profile.get("email_verified")
    if user is None and email and email_verified is not False:
        email_candidate = db.scalar(select(User).where(User.email == email))
        if email_candidate is not None:
            # Never hijack an existing account already bound to a DIFFERENT verified Atlassian account ID.
            if email_candidate.jira_account_id and email_candidate.jira_account_id != account_id:
                raise AppError(
                    code="SSO_ACCOUNT_CONFLICT",
                    message="This email is already linked to a different Atlassian account.",
                    status_code=status.HTTP_409_CONFLICT,
                )
            user = email_candidate

    provisioned = False
    if user is None:
        if not settings.atlassian_sso_auto_provision:
            return RedirectResponse(
                url=f"{frontend}/login?{urlencode({'sso_error': 'account_not_in_workspace'})}",
                status_code=status.HTTP_302_FOUND,
            )
        # Join existing tenant ONLY via an active workspace-scoped connection for the same Jira Cloud site.
        tenant: Tenant | None = None
        if sites:
            existing_conn = db.scalar(
                select(JiraConnection).where(
                    JiraConnection.cloud_id == sites[0].cloud_id,
                    JiraConnection.scope == "workspace",
                    JiraConnection.state != JiraConnectionState.DISCONNECTED.value,
                )
            )
            if existing_conn is not None:
                tenant = db.get(Tenant, existing_conn.tenant_id)
        if tenant is None:
            site_label = sites[0].name if sites else f"{display_name} Workspace"
            base_slug = _slugify(site_label)
            slug = base_slug
            counter = 1
            while db.scalar(select(Tenant).where(Tenant.slug == slug)) is not None:
                counter += 1
                slug = f"{base_slug}-{counter}"
            tenant = Tenant(
                slug=slug,
                name=site_label,
                allow_self_approval=settings.allow_self_approval,
            )
            db.add(tenant)
            db.flush()

        user_email = email or f"jira-{_slugify(account_id)}@jira-sso.local"
        user = User(
            tenant_id=tenant.id,
            email=user_email,
            display_name=display_name,
            password_hash=hash_password(secrets.token_urlsafe(32)),
            role=derived_role,
            jira_account_id=account_id,
            is_active=True,
            is_demo=False,
        )
        db.add(user)
        db.flush()
        provisioned = True

    ensure_interactive_user(user)
    if not user.jira_account_id:
        user.jira_account_id = account_id
    if display_name and user.display_name != display_name:
        user.display_name = display_name
    if hierarchy and user.role != derived_role:
        user.role = derived_role
    if email and user.email.endswith(("@jira-synced.local", "@jira-sso.local")):
        conflict = db.scalar(select(User).where(User.tenant_id == user.tenant_id, User.email == email))
        if conflict is None:
            user.email = email

    # Mirror exact per-project Jira permissions on every SSO sign-in.
    existing_access_by_key = {
        acc.project_key.upper(): acc
        for acc in db.scalars(
            select(ProjectAccess).where(
                ProjectAccess.tenant_id == user.tenant_id,
                ProjectAccess.user_id == user.id,
            )
        ).all()
    }
    for proj in projects:
        pk = proj.key.upper()
        if not pk:
            continue
        p_perms = hierarchy.get(pk)
        if p_perms is not None:
            can_read = bool(p_perms.get("can_read", False))
            can_admin = is_global_admin or bool(p_perms.get("can_admin", False))
            can_approve = can_admin or bool(p_perms.get("can_approve", False))
        else:
            # Fail closed to least privilege when per-project permissions weren't returned.
            can_read = True
            can_admin = is_global_admin
            can_approve = is_global_admin

        if not can_read:
            continue
        existing_acc = existing_access_by_key.get(pk)
        if existing_acc is None:
            db.add(
                ProjectAccess(
                    tenant_id=user.tenant_id,
                    user_id=user.id,
                    project_key=pk,
                    can_read=True,
                    can_approve=can_approve,
                    can_admin=can_admin,
                    is_project_lead=can_admin,
                )
            )
        else:
            existing_acc.can_read = True
            existing_acc.can_approve = can_approve
            existing_acc.can_admin = can_admin
            existing_acc.is_project_lead = can_admin

    _upsert_sso_jira_connection(
        db,
        settings=settings,
        user=user,
        account_id=account_id,
        display_name=display_name,
        email=email,
        access_token=str(ctx.get("access_token", "")),
        refresh_token=str(ctx.get("refresh_token", "")),
        expires_in=int(str(ctx.get("expires_in", 3600))),
        scope_str=str(ctx.get("scope", settings.atlassian_scopes)),
        sites=sites,
        projects=projects,
    )

    record_audit_event(
        db,
        tenant_id=user.tenant_id,
        actor_user_id=user.id,
        action="USER_SSO_PROVISIONED" if provisioned else "USER_SSO_LOGIN",
        entity_type="user",
        entity_id=user.id,
        metadata={
            "provider": "atlassian",
            "site_count": len(sites),
            "project_count": len(projects),
        },
    )
    db.commit()

    session_token, csrf_token = session_manager.create_session_token(
        user_id=user.id, tenant_id=user.tenant_id
    )
    redirect_resp = RedirectResponse(url=f"{frontend}/", status_code=status.HTTP_302_FOUND)
    redirect_resp.delete_cookie(_SSO_COOKIE_NAME, path="/")
    _set_session_cookies(redirect_resp, settings, session_token, csrf_token)
    return redirect_resp


@router.post("/google/start")
def start_google_sso(
    response: Response,
    _rl: None = Depends(rate_limit_dependency("auth_google_start", limit=20, window_seconds=60)),
    settings: Settings = Depends(get_settings),
) -> dict[str, str]:
    """Start 'Sign in with Google' OAuth 2.0 flow with signed HttpOnly CSRF state and PKCE."""
    if not settings.has_google_oauth_credentials:
        raise AppError(
            code="GOOGLE_OAUTH_NOT_CONFIGURED",
            message="Google OAuth credentials are not configured on the server.",
            status_code=status.HTTP_400_BAD_REQUEST,
        )
    nonce = secrets.token_urlsafe(24)
    code_verifier, code_challenge = generate_pkce_pair()
    signed_state = _sso_serializer(settings).dumps({"nonce": nonce, "cv": code_verifier})
    response.set_cookie(
        key=_GOOGLE_SSO_COOKIE_NAME,
        value=signed_state,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
        max_age=600,
        path="/",
    )
    params = {
        "client_id": settings.google_client_id,
        "redirect_uri": settings.effective_google_redirect_uri,
        "response_type": "code",
        "scope": "openid email profile",
        "state": nonce,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        "prompt": "select_account",
    }
    return {"authorization_url": f"{GOOGLE_AUTHORIZE_URL}?{urlencode(params)}"}


@router.get("/google/callback")
def google_sso_callback(
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    error: str | None = Query(default=None),
    sso_cookie: str | None = Cookie(default=None, alias=_GOOGLE_SSO_COOKIE_NAME),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    session_manager: SessionManager = Depends(get_session_manager),
) -> RedirectResponse:
    """Verify Google OAuth state + verified email, provision/load user, and issue session."""
    frontend = settings.frontend_base_url.rstrip("/")
    if error or not code or not state or not sso_cookie:
        err_resp = RedirectResponse(
            url=f"{frontend}/login?{urlencode({'sso_error': error or 'missing_parameters'})}",
            status_code=status.HTTP_302_FOUND,
        )
        err_resp.delete_cookie(_GOOGLE_SSO_COOKIE_NAME, path="/")
        return err_resp
    try:
        data = _sso_serializer(settings).loads(sso_cookie, max_age=600)
        expected_nonce = str(data.get("nonce", ""))
        code_verifier = str(data.get("cv", "")) or None
    except (BadSignature, SignatureExpired) as exc:
        raise AppError(
            code="SSO_STATE_INVALID",
            message="Invalid or expired Google SSO state. Please try signing in again.",
            status_code=status.HTTP_400_BAD_REQUEST,
        ) from exc
    if not expected_nonce or not secrets.compare_digest(expected_nonce, state):
        raise AppError(
            code="SSO_STATE_MISMATCH",
            message="Google SSO state mismatch detected.",
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    token_payload: dict[str, str] = {
        "grant_type": "authorization_code",
        "client_id": settings.google_client_id,
        "client_secret": settings.google_client_secret,
        "code": code,
        "redirect_uri": settings.effective_google_redirect_uri,
    }
    if code_verifier:
        token_payload["code_verifier"] = code_verifier

    with httpx.Client(timeout=settings.jira_request_timeout_seconds) as client:
        tok_resp = client.post(GOOGLE_TOKEN_URL, data=token_payload)
        if tok_resp.status_code >= 400:
            raise AppError(
                code="GOOGLE_TOKEN_EXCHANGE_FAILED",
                message="Could not complete Google sign-in token exchange.",
                status_code=status.HTTP_502_BAD_GATEWAY,
            )
        access_token = str(tok_resp.json().get("access_token", ""))
        if not access_token:
            raise AppError(
                code="GOOGLE_TOKEN_MISSING",
                message="Google did not return an access token.",
                status_code=status.HTTP_502_BAD_GATEWAY,
            )
        me_resp = client.get(
            GOOGLE_USERINFO_URL,
            headers={"Authorization": f"Bearer {access_token}"},
        )
        if me_resp.status_code >= 400:
            raise AppError(
                code="GOOGLE_PROFILE_FAILED",
                message="Could not fetch your Google profile.",
                status_code=status.HTTP_502_BAD_GATEWAY,
            )
        profile = me_resp.json()

    email = str(profile.get("email", "")).strip().lower()
    email_verified = bool(profile.get("email_verified", False))
    display_name = str(profile.get("name", "")).strip() or email.split("@", 1)[0]
    if not email or not email_verified:
        raise AppError(
            code="GOOGLE_EMAIL_UNVERIFIED",
            message="Your Google account must have a verified email address to sign in.",
            status_code=status.HTTP_403_FORBIDDEN,
        )

    user = db.scalar(select(User).where(User.email == email))
    provisioned = False
    if user is None:
        base_slug = _slugify(display_name or email.split("@", 1)[0])
        slug = base_slug
        counter = 1
        while db.scalar(select(Tenant).where(Tenant.slug == slug)) is not None:
            counter += 1
            slug = f"{base_slug}-{counter}"
        tenant = Tenant(
            slug=slug,
            name=f"{display_name}'s Workspace",
            allow_self_approval=settings.allow_self_approval,
        )
        db.add(tenant)
        db.flush()
        user = User(
            tenant_id=tenant.id,
            email=email,
            display_name=display_name,
            password_hash=hash_password(secrets.token_urlsafe(32)),
            role=UserRole.PROJECT_ADMIN.value,
            is_active=True,
            is_demo=False,
        )
        db.add(user)
        db.flush()
        provisioned = True
    else:
        if user.is_demo:
            raise AppError(
                code="GOOGLE_DEMO_CONFLICT",
                message="This email belongs to a synthetic demo account and cannot be used with Google SSO.",
                status_code=status.HTTP_403_FORBIDDEN,
            )
        ensure_interactive_user(user)
        if not user.display_name and display_name:
            user.display_name = display_name

    record_audit_event(
        db,
        tenant_id=user.tenant_id,
        actor_user_id=user.id,
        action="USER_SSO_PROVISIONED" if provisioned else "USER_SSO_LOGIN",
        entity_type="user",
        entity_id=user.id,
        metadata={"provider": "google"},
    )
    db.commit()

    session_token, csrf_token = session_manager.create_session_token(
        user_id=user.id, tenant_id=user.tenant_id
    )
    redirect_resp = RedirectResponse(url=f"{frontend}/", status_code=status.HTTP_302_FOUND)
    redirect_resp.delete_cookie(_GOOGLE_SSO_COOKIE_NAME, path="/")
    _set_session_cookies(redirect_resp, settings, session_token, csrf_token)
    return redirect_resp
