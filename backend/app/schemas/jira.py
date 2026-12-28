"""Jira connection, site, project, and issue schemas (ZERO secret/token fields)."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field


class JiraSiteResponse(BaseModel):
    cloud_id: str
    name: str
    url: str
    scopes: list[str] = Field(default_factory=list)
    is_selected: bool = False


class JiraProjectResponse(BaseModel):
    key: str
    name: str
    project_type: str = "software"
    authorized_in_app: bool = False
    selected_in_connection: bool = False


class JiraConnectionResponse(BaseModel):
    id: str
    mode: str
    scope: str = "personal"
    is_mock: bool
    state: str
    account_display_name: str | None = None
    account_email: str | None = None
    cloud_id: str | None = None
    site_name: str | None = None
    site_url: str | None = None
    selected_project_keys: list[str] = Field(default_factory=list)
    scopes: list[str] = Field(default_factory=list)
    can_read_issues: bool = False
    can_create_comments: bool = False
    has_webhook_secret: bool = False
    last_validated_at: datetime | None = None
    last_error_code: str | None = None
    last_error_message: str | None = None
    updated_at: datetime


class OAuthStartRequest(BaseModel):
    redirect_after: str = Field(default="/jira", max_length=200)


class OAuthStartResponse(BaseModel):
    authorization_url: str


class MockConnectionRequest(BaseModel):
    can_read: bool = True
    can_comment: bool = True


class ServiceAccountConnectionRequest(BaseModel):
    selected_project_keys: list[str] = Field(default_factory=list)


class ProjectSelectionRequest(BaseModel):
    cloud_id: str | None = None
    project_keys: list[str] = Field(min_length=1, max_length=50)
    grant_admin_access: bool = False


class SiteSwitchRequest(BaseModel):
    cloud_id: str = Field(min_length=1, max_length=128)


class ConnectionScopeRequest(BaseModel):
    scope: str = Field(pattern="^(personal|workspace)$")


class WebhookSecretResponse(BaseModel):
    connection_id: str
    webhook_url: str
    secret_once: str


class JiraValidationResponse(BaseModel):
    connection: JiraConnectionResponse
    detail: str


class JiraIssueSummaryResponse(BaseModel):
    issue_key: str
    project_key: str
    summary: str
    description: str
    status_name: str
    assignee_display_name: str | None = None
    reporter_display_name: str | None = None
    labels: list[str] = Field(default_factory=list)
    components: list[str] = Field(default_factory=list)
    linked_keys: list[str] = Field(default_factory=list)
    browse_url: str | None = None
    is_mock: bool = False


class JiraAssigneeOptionResponse(BaseModel):
    account_id: str
    display_name: str
    email: str | None = None
    source: str  # jira | mock_jira | workspace
