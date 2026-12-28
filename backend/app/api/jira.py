"""Jira connection, OAuth 2.0 (3LO), project selection, validation, and authorized issue read API."""

from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Query, status
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, get_auth_context, get_current_user, require_csrf
from app.core.config import Settings, get_settings
from app.core.crypto import TokenCipher, TokenEncryptionError
from app.core.errors import AppError
from app.core.policy import (
    ADMIN_ROLES,
    ensure_project_access,
    ensure_role,
    ensure_same_tenant,
    get_authorized_project_keys,
)
from app.core.rate_limit import rate_limit_dependency
from app.db.base import get_db
from app.db.models import JiraConnection, JiraConnectionState, JiraSite, ProjectAccess, User
from app.integrations.jira.base import JiraAdapter, JiraAdapterError
from app.integrations.jira.cloud_adapter import JiraCloudAdapter
from app.integrations.jira.mock_adapter import get_shared_mock_adapter
from app.integrations.jira.oauth import (
    OAuthError,
    consume_oauth_state,
    create_oauth_authorization_request,
    exchange_authorization_code,
    refresh_access_token,
)
from app.schemas.jira import (
    ConnectionScopeRequest,
    JiraAssigneeOptionResponse,
    JiraConnectionResponse,
    JiraIssueSummaryResponse,
    JiraProjectResponse,
    JiraSiteResponse,
    JiraValidationResponse,
    MockConnectionRequest,
    OAuthStartRequest,
    OAuthStartResponse,
    ProjectSelectionRequest,
    ServiceAccountConnectionRequest,
    SiteSwitchRequest,
    WebhookSecretResponse,
)
from app.services.audit_service import record_audit_event
from app.services.jql_builder import validate_project_key
from app.services.personal_data_reporting import (
    PersonalDataReportError,
    report_and_reconcile_personal_data,
)

router = APIRouter(prefix="/jira", tags=["jira"])


def _to_connection_response(conn: JiraConnection) -> JiraConnectionResponse:
    return JiraConnectionResponse(
        id=conn.id,
        mode=conn.mode,
        scope=getattr(conn, "scope", "personal") or "personal",
        is_mock=conn.mode == "mock",
        state=conn.state,
        account_display_name=conn.account_display_name,
        account_email=conn.account_email,
        cloud_id=conn.cloud_id,
        site_name=conn.site_name,
        site_url=conn.site_url,
        selected_project_keys=list(conn.selected_project_keys or []),
        scopes=list(conn.scopes or []),
        can_read_issues=conn.can_read_issues,
        can_create_comments=conn.can_create_comments,
        has_webhook_secret=bool(conn.webhook_secret_encrypted),
        last_validated_at=conn.last_validated_at,
        last_error_code=conn.last_error_code,
        last_error_message=conn.last_error_message,
        updated_at=conn.updated_at,
    )


def _get_accessible_connection(db: Session, user: User, connection_id: str) -> JiraConnection:
    conn = db.get(JiraConnection, connection_id)
    if conn is None:
        raise AppError(
            code="CONNECTION_NOT_FOUND",
            message="Jira connection was not found.",
            status_code=status.HTTP_404_NOT_FOUND,
        )
    ensure_same_tenant(user, conn.tenant_id)
    # Prevent cross-user access to personal OAuth connections; workspace-scoped connections are shared in-tenant.
    if conn.mode == "oauth_3lo" and conn.scope != "workspace" and conn.user_id != user.id:
        raise AppError(
            code="CONNECTION_ACCESS_DENIED",
            message="You cannot access another user's Jira connection.",
            status_code=status.HTTP_403_FORBIDDEN,
        )
    return conn


def build_adapter_for_connection(
    db: Session,
    conn: JiraConnection,
    settings: Settings,
) -> JiraAdapter:
    """Instantiate the appropriate Jira adapter without ever exposing tokens."""
    if conn.mode == "mock":
        return get_shared_mock_adapter()
    if conn.mode == "service_account":
        if not settings.has_service_account_credentials:
            raise AppError(
                code="SERVICE_ACCOUNT_NOT_CONFIGURED",
                message="Jira service account credentials are not configured on the server.",
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        base_url = settings.jira_service_account_base_url.rstrip("/")
        return JiraCloudAdapter(
            mode="service_account",
            api_base_url=base_url,
            browse_base_url=base_url,
            basic_auth=(settings.jira_service_account_email, settings.jira_service_account_token),
            timeout_seconds=settings.jira_request_timeout_seconds,
        )
    if not conn.access_token_encrypted:
        raise AppError(
            code="REAUTH_REQUIRED",
            message="Jira connection requires re-authentication.",
            status_code=status.HTTP_401_UNAUTHORIZED,
            next_action="Reconnect your Jira account in Settings -> Jira Connections.",
        )
    cipher = TokenCipher(settings)
    now = datetime.now(UTC)
    expires = conn.token_expires_at
    if expires is not None and expires.tzinfo is None:
        expires = expires.replace(tzinfo=UTC)
    try:
        access_token = cipher.decrypt(conn.access_token_encrypted)
        if expires is not None and expires <= now + timedelta(seconds=60):
            if not conn.refresh_token_encrypted:
                conn.state = JiraConnectionState.TOKEN_EXPIRED.value
                db.commit()
                raise AppError(
                    code="TOKEN_EXPIRED",
                    message="Jira access token expired and cannot be refreshed.",
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    next_action="Reconnect Jira to grant a fresh session.",
                )
            refresh_token = cipher.decrypt(conn.refresh_token_encrypted)
            refreshed = refresh_access_token(settings=settings, refresh_token=refresh_token)
            access_token = str(refreshed["access_token"])
            conn.access_token_encrypted = cipher.encrypt(access_token)
            if refreshed.get("refresh_token"):
                conn.refresh_token_encrypted = cipher.encrypt(str(refreshed["refresh_token"]))
            expires_in = int(refreshed.get("expires_in", 3600))
            conn.token_expires_at = now + timedelta(seconds=expires_in)
            db.commit()
    except (TokenEncryptionError, OAuthError) as exc:
        conn.state = JiraConnectionState.REAUTH_REQUIRED.value
        conn.last_error_code = "REAUTH_REQUIRED"
        conn.last_error_message = "Stored token expired or could not be refreshed."
        db.commit()
        raise AppError(
            code="REAUTH_REQUIRED",
            message="Jira authorization needs to be renewed.",
            status_code=status.HTTP_401_UNAUTHORIZED,
            next_action="Reconnect Jira from the Jira Connections page.",
        ) from exc

    if not conn.cloud_id:
        raise AppError(
            code="SITE_NOT_SELECTED",
            message="Select a Jira Cloud site before accessing projects or issues.",
            status_code=status.HTTP_400_BAD_REQUEST,
        )
    api_base = f"https://api.atlassian.com/ex/jira/{conn.cloud_id}"
    return JiraCloudAdapter(
        mode="oauth_3lo",
        api_base_url=api_base,
        browse_base_url=conn.site_url or api_base,
        access_token=access_token,
        timeout_seconds=settings.jira_request_timeout_seconds,
    )


def _translate_adapter_error(exc: JiraAdapterError) -> AppError:
    http_status = exc.http_status or status.HTTP_502_BAD_GATEWAY
    if http_status == 429:
        next_action = (
            f"Wait {exc.retry_after_seconds or 30}s before retrying."
        )
    elif http_status == 401:
        next_action = "Reconnect your Jira account."
    elif http_status == 403:
        next_action = "Verify project browse and comment permissions in Jira."
    else:
        next_action = "Check Jira availability and retry."
    return AppError(
        code=exc.code,
        message=exc.message,
        status_code=http_status,
        retryable=exc.retryable,
        next_action=next_action,
    )


@router.get("/connections", response_model=list[JiraConnectionResponse])
def list_connections(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[JiraConnectionResponse]:
    rows = db.scalars(
        select(JiraConnection)
        .where(
            JiraConnection.tenant_id == user.tenant_id,
            JiraConnection.state != JiraConnectionState.DISCONNECTED.value,
        )
        .order_by(JiraConnection.created_at.desc())
    ).all()
    visible = [
        conn
        for conn in rows
        if conn.mode != "oauth_3lo" or conn.scope == "workspace" or conn.user_id == user.id
    ]
    return [_to_connection_response(c) for c in visible]


@router.post("/connections/mock", response_model=JiraConnectionResponse, status_code=status.HTTP_201_CREATED)
def connect_mock(
    payload: MockConnectionRequest,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> JiraConnectionResponse:
    """Create a clearly labeled zero-credential mock Jira sandbox connection (dev/test only)."""
    if settings.is_production:
        raise AppError(
            code="MOCK_MODE_DISABLED",
            message="Mock Jira sandbox connections are disabled in production.",
            status_code=status.HTTP_403_FORBIDDEN,
        )
    if not settings.is_mock_jira:
        ensure_role(auth.user, ADMIN_ROLES)
    mock = get_shared_mock_adapter()
    site = mock.list_sites()[0]
    authorized = sorted(get_authorized_project_keys(db, auth.user))
    selected = [p for p in authorized if p in {"DEMO", "ENG"}] or authorized[:2]
    state = (
        JiraConnectionState.CONNECTED.value
        if payload.can_read and payload.can_comment
        else JiraConnectionState.INSUFFICIENT_PERMISSION.value
    )
    conn = JiraConnection(
        tenant_id=auth.user.tenant_id,
        user_id=auth.user.id,
        mode="mock",
        state=state,
        account_display_name="Mock Sandbox User (DEMO)",
        account_email="mock-jira@example.local",
        jira_account_id="mock-jira-account-001",
        cloud_id=site.cloud_id,
        site_name=site.name,
        site_url=site.url,
        selected_project_keys=selected,
        scopes=list(site.scopes),
        can_read_issues=payload.can_read,
        can_create_comments=payload.can_comment,
        last_validated_at=datetime.now(UTC),
    )
    db.add(conn)
    db.flush()
    db.add(
        JiraSite(
            connection_id=conn.id,
            tenant_id=auth.user.tenant_id,
            cloud_id=site.cloud_id,
            name=site.name,
            url=site.url,
            scopes=list(site.scopes),
            is_selected=True,
        )
    )
    record_audit_event(
        db,
        tenant_id=auth.user.tenant_id,
        actor_user_id=auth.user.id,
        action="CONNECTION_CREATED",
        entity_type="jira_connection",
        entity_id=conn.id,
        metadata={"mode": "mock", "state": conn.state},
    )
    db.commit()
    db.refresh(conn)
    return _to_connection_response(conn)


@router.post(
    "/connections/service-account",
    response_model=JiraConnectionResponse,
    status_code=status.HTTP_201_CREATED,
)
def connect_service_account(
    payload: ServiceAccountConnectionRequest,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> JiraConnectionResponse:
    """Connect using backend-configured Jira API token (admin only; never sent from browser)."""
    ensure_role(auth.user, ADMIN_ROLES)
    if not settings.has_service_account_credentials:
        raise AppError(
            code="SERVICE_ACCOUNT_NOT_CONFIGURED",
            message="Jira service account credentials are not configured on the server.",
            status_code=status.HTTP_400_BAD_REQUEST,
            next_action="Ask your administrator to configure Jira service account credentials.",
        )
    valid_keys = [validate_project_key(k) for k in payload.selected_project_keys]
    base_url = settings.jira_service_account_base_url.rstrip("/")
    adapter = JiraCloudAdapter(
        mode="service_account",
        api_base_url=base_url,
        browse_base_url=base_url,
        basic_auth=(settings.jira_service_account_email, settings.jira_service_account_token),
        timeout_seconds=settings.jira_request_timeout_seconds,
    )
    try:
        perms = adapter.check_permissions(valid_keys)
    except JiraAdapterError as exc:
        raise _translate_adapter_error(exc) from exc
    finally:
        adapter.close()

    conn = JiraConnection(
        tenant_id=auth.user.tenant_id,
        user_id=auth.user.id,
        mode="service_account",
        state=(
            JiraConnectionState.CONNECTED.value
            if perms.can_read_issues and perms.can_create_comments
            else JiraConnectionState.INSUFFICIENT_PERMISSION.value
        ),
        account_display_name=perms.account_display_name,
        account_email=perms.account_email,
        jira_account_id=perms.jira_account_id,
        cloud_id="service-account",
        site_name=base_url,
        site_url=base_url,
        selected_project_keys=valid_keys,
        scopes=["service_account_server_managed"],
        can_read_issues=perms.can_read_issues,
        can_create_comments=perms.can_create_comments,
        last_validated_at=datetime.now(UTC),
    )
    db.add(conn)
    db.flush()
    record_audit_event(
        db,
        tenant_id=auth.user.tenant_id,
        actor_user_id=auth.user.id,
        action="CONNECTION_CREATED",
        entity_type="jira_connection",
        entity_id=conn.id,
        metadata={"mode": "service_account", "state": conn.state},
    )
    db.commit()
    db.refresh(conn)
    return _to_connection_response(conn)


@router.post("/connections/oauth/start", response_model=OAuthStartResponse)
def oauth_start(
    payload: OAuthStartRequest,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> OAuthStartResponse:
    if auth.user.is_demo:
        raise AppError(
            code="DEMO_OAUTH_DISABLED",
            message="Cannot connect a real Atlassian Jira site while inside Demo Mode.",
            status_code=status.HTTP_403_FORBIDDEN,
            next_action="Sign out of Demo Mode and use Sign in with Atlassian on the login page.",
        )
    if not settings.has_oauth_credentials:
        raise AppError(
            code="OAUTH_NOT_CONFIGURED",
            message="Atlassian OAuth 2.0 (3LO) client credentials are not configured on the backend.",
            status_code=status.HTTP_400_BAD_REQUEST,
            next_action="Ask your administrator to configure Atlassian OAuth credentials on the server.",
        )
    url = create_oauth_authorization_request(
        db,
        settings=settings,
        tenant_id=auth.user.tenant_id,
        user_id=auth.user.id,
        session_nonce=auth.session_nonce,
        redirect_after=payload.redirect_after,
    )
    return OAuthStartResponse(authorization_url=url)


@router.get("/connections/oauth/callback")
def oauth_callback(
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    error: str | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> RedirectResponse:
    frontend = settings.frontend_base_url.rstrip("/")
    if error:
        return RedirectResponse(
            url=f"{frontend}/jira?{urlencode({'oauth_error': error})}",
            status_code=status.HTTP_302_FOUND,
        )
    try:
        oauth_record = consume_oauth_state(
            db,
            raw_state=state or "",
            user_id=auth.user.id,
            tenant_id=auth.user.tenant_id,
            session_nonce=auth.session_nonce,
        )
    except OAuthError as exc:
        raise AppError(
            code=exc.code,
            message=exc.message,
            status_code=status.HTTP_400_BAD_REQUEST,
            next_action="Restart Jira connection from Settings -> Jira Connections.",
        ) from exc

    if not code:
        raise AppError(
            code="OAUTH_CODE_MISSING",
            message="Missing authorization code from Atlassian callback.",
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    cipher = TokenCipher(settings)
    pkce_verifier: str | None = None
    if oauth_record.code_verifier_encrypted:
        try:
            pkce_verifier = cipher.decrypt(oauth_record.code_verifier_encrypted)
        except TokenEncryptionError:
            pkce_verifier = None
    try:
        token_data = exchange_authorization_code(
            settings=settings,
            code=code,
            code_verifier=pkce_verifier,
        )
    except OAuthError as exc:
        raise AppError(
            code=exc.code,
            message=exc.message,
            status_code=status.HTTP_502_BAD_GATEWAY,
            next_action="Retry connecting Jira or verify your Atlassian callback URL configuration.",
        ) from exc
    access_token = str(token_data["access_token"])
    refresh_raw = str(token_data["refresh_token"]) if token_data.get("refresh_token") else ""
    expires_in = int(token_data.get("expires_in", 3600))
    granted_scopes = str(token_data.get("scope", settings.atlassian_scopes)).split()

    adapter = JiraCloudAdapter(
        mode="oauth_3lo",
        api_base_url="https://api.atlassian.com",
        browse_base_url="https://api.atlassian.com",
        access_token=access_token,
        timeout_seconds=settings.jira_request_timeout_seconds,
    )
    try:
        sites = adapter.list_sites()
    except JiraAdapterError as exc:
        raise _translate_adapter_error(exc) from exc
    finally:
        adapter.close()

    selected_site = sites[0] if sites else None
    conn = JiraConnection(
        tenant_id=auth.user.tenant_id,
        user_id=auth.user.id,
        mode="oauth_3lo",
        state=(
            JiraConnectionState.CONNECTED.value
            if selected_site is not None
            else JiraConnectionState.INSUFFICIENT_PERMISSION.value
        ),
        cloud_id=selected_site.cloud_id if selected_site else None,
        site_name=selected_site.name if selected_site else None,
        site_url=selected_site.url if selected_site else None,
        scopes=granted_scopes,
        access_token_encrypted=cipher.encrypt(access_token),
        refresh_token_encrypted=cipher.encrypt(refresh_raw) if refresh_raw else None,
        token_expires_at=datetime.now(UTC) + timedelta(seconds=expires_in),
        last_error_code=None if selected_site else "NO_ACCESSIBLE_SITE",
        last_error_message=None if selected_site else "No accessible Jira Cloud sites found for this account.",
    )
    db.add(conn)
    db.flush()
    for idx, site in enumerate(sites):
        db.add(
            JiraSite(
                connection_id=conn.id,
                tenant_id=auth.user.tenant_id,
                cloud_id=site.cloud_id,
                name=site.name,
                url=site.url,
                scopes=site.scopes,
                is_selected=(idx == 0),
            )
        )
    record_audit_event(
        db,
        tenant_id=auth.user.tenant_id,
        actor_user_id=auth.user.id,
        action="CONNECTION_CREATED",
        entity_type="jira_connection",
        entity_id=conn.id,
        metadata={"mode": "oauth_3lo", "site_count": len(sites)},
    )
    db.commit()
    return RedirectResponse(
        url=f"{frontend}{oauth_record.redirect_after}?connected={conn.id}",
        status_code=status.HTTP_302_FOUND,
    )


@router.get("/connections/{connection_id}/sites", response_model=list[JiraSiteResponse])
def list_sites(
    connection_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[JiraSiteResponse]:
    conn = _get_accessible_connection(db, user, connection_id)
    rows = db.scalars(select(JiraSite).where(JiraSite.connection_id == conn.id)).all()
    return [
        JiraSiteResponse(
            cloud_id=s.cloud_id,
            name=s.name,
            url=s.url,
            scopes=list(s.scopes or []),
            is_selected=s.is_selected,
        )
        for s in rows
    ]


@router.get("/connections/{connection_id}/projects", response_model=list[JiraProjectResponse])
def list_projects(
    connection_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> list[JiraProjectResponse]:
    conn = _get_accessible_connection(db, user, connection_id)
    authorized = get_authorized_project_keys(db, user)
    selected = {k.upper() for k in (conn.selected_project_keys or [])}
    adapter = build_adapter_for_connection(db, conn, settings)
    try:
        projects = adapter.list_projects()
    except JiraAdapterError as exc:
        raise _translate_adapter_error(exc) from exc
    return [
        JiraProjectResponse(
            key=p.key,
            name=p.name,
            project_type=p.project_type,
            authorized_in_app=(p.key.upper() in authorized),
            selected_in_connection=(p.key.upper() in selected),
        )
        for p in projects
    ]


@router.post("/connections/{connection_id}/projects/discover", response_model=list[JiraProjectResponse])
def discover_projects(
    connection_id: str,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> list[JiraProjectResponse]:
    """Explicitly discover all accessible Jira projects on this connection."""
    return list_projects(connection_id=connection_id, user=auth.user, db=db, settings=settings)


@router.put("/connections/{connection_id}/projects", response_model=JiraConnectionResponse)
def select_projects(
    connection_id: str,
    payload: ProjectSelectionRequest,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> JiraConnectionResponse:
    conn = _get_accessible_connection(db, auth.user, connection_id)
    if conn.scope == "workspace":
        ensure_role(auth.user, ADMIN_ROLES)
    authorized = get_authorized_project_keys(db, auth.user)
    normalized = [validate_project_key(k) for k in payload.project_keys]
    if payload.grant_admin_access:
        ensure_role(auth.user, ADMIN_ROLES)
        for key in normalized:
            if key not in authorized:
                db.add(
                    ProjectAccess(
                        tenant_id=auth.user.tenant_id,
                        user_id=auth.user.id,
                        project_key=key,
                        can_read=True,
                        can_approve=True,
                        can_admin=True,
                        is_project_lead=True,
                    )
                )
                authorized.add(key)
        db.flush()
    unauthorized = [k for k in normalized if k not in authorized]
    if unauthorized:
        raise AppError(
            code="PROJECT_ACCESS_DENIED",
            message=f"You are not authorized for project(s): {', '.join(unauthorized)}.",
            status_code=status.HTTP_403_FORBIDDEN,
        )
    if payload.cloud_id:
        sites = db.scalars(select(JiraSite).where(JiraSite.connection_id == conn.id)).all()
        matched = next((s for s in sites if s.cloud_id == payload.cloud_id), None)
        if matched is None:
            raise AppError(
                code="SITE_NOT_FOUND",
                message="Selected Jira Cloud site is not available on this connection.",
                status_code=status.HTTP_404_NOT_FOUND,
            )
        for s in sites:
            s.is_selected = s.cloud_id == matched.cloud_id
        conn.cloud_id = matched.cloud_id
        conn.site_name = matched.name
        conn.site_url = matched.url

    conn.selected_project_keys = normalized
    adapter = build_adapter_for_connection(db, conn, settings)
    try:
        perms = adapter.check_permissions(normalized)
        conn.can_read_issues = perms.can_read_issues
        conn.can_create_comments = perms.can_create_comments
        conn.state = (
            JiraConnectionState.CONNECTED.value
            if perms.can_read_issues and perms.can_create_comments
            else JiraConnectionState.INSUFFICIENT_PERMISSION.value
        )
        conn.last_validated_at = datetime.now(UTC)
        conn.last_error_code = None
        conn.last_error_message = None
    except JiraAdapterError as exc:
        conn.last_error_code = exc.code
        conn.last_error_message = exc.message
        if exc.http_status == 401:
            conn.state = JiraConnectionState.TOKEN_EXPIRED.value
        elif exc.http_status == 403:
            conn.state = JiraConnectionState.INSUFFICIENT_PERMISSION.value
        elif exc.http_status == 429:
            conn.state = JiraConnectionState.RATE_LIMITED.value
        else:
            conn.state = JiraConnectionState.JIRA_UNAVAILABLE.value
        db.commit()
        raise _translate_adapter_error(exc) from exc

    record_audit_event(
        db,
        tenant_id=auth.user.tenant_id,
        actor_user_id=auth.user.id,
        action="PROJECTS_UPDATED",
        entity_type="jira_connection",
        entity_id=conn.id,
        metadata={"project_keys": normalized, "grant_admin_access": payload.grant_admin_access},
    )
    db.commit()
    db.refresh(conn)
    return _to_connection_response(conn)


@router.put("/connections/{connection_id}/site", response_model=JiraConnectionResponse)
def switch_connection_site(
    connection_id: str,
    payload: SiteSwitchRequest,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> JiraConnectionResponse:
    """Switch the active Jira Cloud site among accessible OAuth sites for this connection."""
    conn = _get_accessible_connection(db, auth.user, connection_id)
    if conn.scope == "workspace":
        ensure_role(auth.user, ADMIN_ROLES)
    sites = db.scalars(select(JiraSite).where(JiraSite.connection_id == conn.id)).all()
    matched = next((s for s in sites if s.cloud_id == payload.cloud_id.strip()), None)
    if matched is None:
        raise AppError(
            code="SITE_NOT_FOUND",
            message="Selected Jira Cloud site is not available on this connection.",
            status_code=status.HTTP_404_NOT_FOUND,
        )
    for s in sites:
        s.is_selected = s.cloud_id == matched.cloud_id
    conn.cloud_id = matched.cloud_id
    conn.site_name = matched.name
    conn.site_url = matched.url
    record_audit_event(
        db,
        tenant_id=auth.user.tenant_id,
        actor_user_id=auth.user.id,
        action="SITE_SWITCHED",
        entity_type="jira_connection",
        entity_id=conn.id,
        metadata={"cloud_id": matched.cloud_id, "site_name": matched.name},
    )
    db.commit()
    db.refresh(conn)
    return _to_connection_response(conn)


@router.put("/connections/{connection_id}/scope", response_model=JiraConnectionResponse)
def update_connection_scope(
    connection_id: str,
    payload: ConnectionScopeRequest,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> JiraConnectionResponse:
    """Allow an admin/owner to share a connection across the workspace or keep it personal."""
    ensure_role(auth.user, ADMIN_ROLES)
    conn = _get_accessible_connection(db, auth.user, connection_id)
    conn.scope = payload.scope
    record_audit_event(
        db,
        tenant_id=auth.user.tenant_id,
        actor_user_id=auth.user.id,
        action="CONNECTION_SCOPE_UPDATED",
        entity_type="jira_connection",
        entity_id=conn.id,
        metadata={"scope": payload.scope},
    )
    db.commit()
    db.refresh(conn)
    return _to_connection_response(conn)


@router.post("/connections/{connection_id}/webhook-secret", response_model=WebhookSecretResponse)
def rotate_webhook_secret(
    connection_id: str,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> WebhookSecretResponse:
    """Generate and store an encrypted HMAC-SHA256 webhook secret (returned ONCE to the admin)."""
    ensure_role(auth.user, ADMIN_ROLES)
    conn = _get_accessible_connection(db, auth.user, connection_id)
    raw_secret = secrets.token_hex(32)
    cipher = TokenCipher(settings)
    conn.webhook_secret_encrypted = cipher.encrypt(raw_secret)
    record_audit_event(
        db,
        tenant_id=auth.user.tenant_id,
        actor_user_id=auth.user.id,
        action="WEBHOOK_SECRET_ROTATED",
        entity_type="jira_connection",
        entity_id=conn.id,
    )
    db.commit()
    webhook_url = f"{settings.app_base_url.rstrip('/')}/api/v1/webhooks/jira/{conn.id}"
    return WebhookSecretResponse(connection_id=conn.id, webhook_url=webhook_url, secret_once=raw_secret)


@router.post("/connections/{connection_id}/validate", response_model=JiraValidationResponse)
def validate_connection(
    connection_id: str,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> JiraValidationResponse:
    conn = _get_accessible_connection(db, auth.user, connection_id)
    if conn.state == JiraConnectionState.DISCONNECTED.value:
        raise AppError(
            code="CONNECTION_DISCONNECTED",
            message="This Jira connection has been disconnected.",
            status_code=status.HTTP_400_BAD_REQUEST,
            next_action="Create a new connection to Jira.",
        )
    adapter = build_adapter_for_connection(db, conn, settings)
    try:
        perms = adapter.check_permissions(list(conn.selected_project_keys or []))
    except JiraAdapterError as exc:
        conn.last_error_code = exc.code
        conn.last_error_message = exc.message
        if exc.http_status == 401:
            conn.state = JiraConnectionState.TOKEN_EXPIRED.value
        elif exc.http_status == 403:
            conn.state = JiraConnectionState.INSUFFICIENT_PERMISSION.value
        elif exc.http_status == 429:
            conn.state = JiraConnectionState.RATE_LIMITED.value
        else:
            conn.state = JiraConnectionState.JIRA_UNAVAILABLE.value
        db.commit()
        raise _translate_adapter_error(exc) from exc

    conn.can_read_issues = perms.can_read_issues
    conn.can_create_comments = perms.can_create_comments
    conn.account_display_name = perms.account_display_name or conn.account_display_name
    conn.account_email = perms.account_email or conn.account_email
    conn.jira_account_id = perms.jira_account_id or conn.jira_account_id
    conn.last_validated_at = datetime.now(UTC)
    conn.last_error_code = None
    conn.last_error_message = None
    conn.state = (
        JiraConnectionState.CONNECTED.value
        if perms.can_read_issues and perms.can_create_comments
        else JiraConnectionState.INSUFFICIENT_PERMISSION.value
    )
    db.commit()
    db.refresh(conn)
    return JiraValidationResponse(connection=_to_connection_response(conn), detail=perms.detail)


@router.delete("/connections/{connection_id}", response_model=JiraConnectionResponse)
def disconnect(
    connection_id: str,
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> JiraConnectionResponse:
    conn = _get_accessible_connection(db, auth.user, connection_id)
    if conn.scope == "workspace":
        ensure_role(auth.user, ADMIN_ROLES)
    conn.access_token_encrypted = None
    conn.refresh_token_encrypted = None
    conn.webhook_secret_encrypted = None
    conn.token_expires_at = None
    conn.can_read_issues = False
    conn.can_create_comments = False
    conn.state = JiraConnectionState.DISCONNECTED.value
    record_audit_event(
        db,
        tenant_id=auth.user.tenant_id,
        actor_user_id=auth.user.id,
        action="CONNECTION_REVOKED",
        entity_type="jira_connection",
        entity_id=conn.id,
        metadata={"mode": conn.mode},
    )
    db.commit()
    db.refresh(conn)
    return _to_connection_response(conn)


@router.get("/issues", response_model=list[JiraIssueSummaryResponse])
def search_authorized_issues(
    connection_id: str = Query(...),
    q: str | None = Query(default=None, max_length=120),
    project_key: str | None = Query(default=None, max_length=32),
    max_results: int = Query(default=50, ge=1, le=100),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> list[JiraIssueSummaryResponse]:
    conn = _get_accessible_connection(db, user, connection_id)
    authorized = get_authorized_project_keys(db, user)
    if project_key:
        try:
            validated_proj = validate_project_key(project_key)
        except ValueError as exc:
            raise AppError(
                code="INVALID_PROJECT_KEY",
                message=str(exc),
                status_code=status.HTTP_400_BAD_REQUEST,
            ) from exc
        if validated_proj not in authorized:
            raise AppError(
                code="PROJECT_ACCESS_DENIED",
                message=f"You do not have access to project {validated_proj}.",
                status_code=status.HTTP_403_FORBIDDEN,
            )
        scoped_projects = [validated_proj]
    else:
        selected = {k.upper() for k in (conn.selected_project_keys or [])}
        scoped_projects = sorted(authorized & selected) if selected else sorted(authorized)

    if not scoped_projects:
        return []

    adapter = build_adapter_for_connection(db, conn, settings)
    try:
        issues = adapter.search_issues(scoped_projects, search_text=q, max_results=max_results)
    except JiraAdapterError as exc:
        raise _translate_adapter_error(exc) from exc
    return [
        JiraIssueSummaryResponse(
            issue_key=i.issue_key,
            project_key=i.project_key,
            summary=i.summary,
            description=i.description,
            status_name=i.status_name,
            assignee_display_name=i.assignee_display_name,
            reporter_display_name=i.reporter_display_name,
            labels=list(i.labels),
            components=list(i.components),
            linked_keys=list(i.linked_keys),
            browse_url=i.browse_url,
            is_mock=(adapter.mode == "mock"),
        )
        for i in issues
    ]


def resolve_assignable_users(
    db: Session,
    *,
    user: User,
    project_key: str,
    settings: Settings,
) -> list[JiraAssigneeOptionResponse]:
    """Return verified assignable Jira users for a project (falling back to workspace directory)."""
    validated_proj = validate_project_key(project_key)
    candidates = db.scalars(
        select(JiraConnection)
        .where(
            JiraConnection.tenant_id == user.tenant_id,
            JiraConnection.state == JiraConnectionState.CONNECTED.value,
        )
        .order_by(JiraConnection.created_at.desc())
    ).all()
    conn = next(
        (c for c in candidates if c.mode != "oauth_3lo" or c.scope == "workspace" or c.user_id == user.id),
        None,
    )

    options: list[JiraAssigneeOptionResponse] = []
    seen_keys: set[str] = set()

    adapter: JiraAdapter | None = None
    if conn is not None:
        try:
            adapter = build_adapter_for_connection(db, conn, settings)
        except AppError:
            adapter = None
    elif settings.is_mock_jira:
        adapter = get_shared_mock_adapter()

    if adapter is not None:
        try:
            source_label = "mock_jira" if adapter.mode == "mock" else "jira"
            for u in adapter.list_assignable_users(validated_proj):
                acct_key = u.account_id.strip().lower()
                if acct_key and acct_key not in seen_keys and u.display_name.strip():
                    seen_keys.add(acct_key)
                    options.append(
                        JiraAssigneeOptionResponse(
                            account_id=u.account_id,
                            display_name=u.display_name.strip(),
                            email=u.email,
                            source=source_label,
                        )
                    )
        except JiraAdapterError:
            pass

    if not options:
        # Fallback to active workspace directory users so dropdown still prevents arbitrary typos.
        ws_users = db.scalars(
            select(User)
            .where(User.tenant_id == user.tenant_id, User.is_active.is_(True))
            .order_by(User.display_name.asc())
        ).all()
        for ws in ws_users:
            ws_key = ws.id.strip().lower()
            if ws_key and ws_key not in seen_keys and ws.display_name.strip():
                seen_keys.add(ws_key)
                options.append(
                    JiraAssigneeOptionResponse(
                        account_id=ws.id,
                        display_name=ws.display_name.strip(),
                        email=ws.email,
                        source="workspace",
                    )
                )

    options.sort(key=lambda item: item.display_name.lower())
    return options


@router.get("/assignable-users", response_model=list[JiraAssigneeOptionResponse])
def list_assignable_users(
    project_key: str = Query(..., max_length=32),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> list[JiraAssigneeOptionResponse]:
    """Return verified assignable Jira users for the authorized project (falls back to workspace directory)."""
    try:
        validated_proj = validate_project_key(project_key)
    except ValueError as exc:
        raise AppError(
            code="INVALID_PROJECT_KEY",
            message=str(exc),
            status_code=status.HTTP_400_BAD_REQUEST,
        ) from exc
    ensure_project_access(db, user, validated_proj)
    return resolve_assignable_users(db, user=user, project_key=validated_proj, settings=settings)


@router.post("/personal-data/report")
def run_personal_data_report(
    connection_id: str | None = Query(default=None),
    _rl: None = Depends(rate_limit_dependency("jira_pdr_report", limit=10, window_seconds=60)),
    auth: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict[str, object]:
    """Admin-only trigger for Atlassian Personal Data Reporting API (GDPR erasure & updates)."""
    ensure_role(auth.user, ADMIN_ROLES)
    conn: JiraConnection | None = None
    if connection_id:
        conn = _get_accessible_connection(db, auth.user, connection_id)
    try:
        summary = report_and_reconcile_personal_data(
            db,
            settings=settings,
            tenant_id=auth.user.tenant_id,
            connection=conn,
            actor_user_id=auth.user.id,
        )
    except PersonalDataReportError as exc:
        raise AppError(
            code=exc.code,
            message=exc.message,
            status_code=exc.http_status or status.HTTP_502_BAD_GATEWAY,
            retryable=(exc.http_status in (429, 502, 503)),
        ) from exc
    return summary.to_dict()
