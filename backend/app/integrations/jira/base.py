"""Jira adapter interfaces, DTOs, and typed error classification."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


class JiraAdapterError(RuntimeError):
    """Typed Jira integration failure preserving retryability & HTTP classification."""

    def __init__(
        self,
        *,
        code: str,
        message: str,
        http_status: int | None = None,
        retryable: bool = False,
        uncertain_outcome: bool = False,
        retry_after_seconds: int | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status
        self.retryable = retryable
        self.uncertain_outcome = uncertain_outcome
        self.retry_after_seconds = retry_after_seconds


@dataclass(frozen=True)
class JiraSiteDTO:
    cloud_id: str
    name: str
    url: str
    scopes: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class JiraProjectDTO:
    key: str
    name: str
    project_type: str = "software"
    id: str = ""


@dataclass(frozen=True)
class JiraIssueDTO:
    issue_key: str
    project_key: str
    summary: str
    description: str = ""
    status_name: str = "To Do"
    assignee_account_id: str | None = None
    assignee_display_name: str | None = None
    reporter_display_name: str | None = None
    labels: list[str] = field(default_factory=list)
    components: list[str] = field(default_factory=list)
    linked_keys: list[str] = field(default_factory=list)
    browse_url: str | None = None


@dataclass(frozen=True)
class JiraCommentDTO:
    comment_id: str
    body_text: str
    adf_json: dict[str, Any] = field(default_factory=dict)
    properties: dict[str, Any] = field(default_factory=dict)
    author_display_name: str | None = None
    created_at: str | None = None
    self_url: str | None = None


@dataclass(frozen=True)
class JiraPermissionDTO:
    can_read_issues: bool
    can_create_comments: bool
    account_display_name: str | None = None
    account_email: str | None = None
    jira_account_id: str | None = None
    detail: str = ""


@dataclass(frozen=True)
class JiraUserDTO:
    account_id: str
    display_name: str
    email: str | None = None
    active: bool = True


@dataclass(frozen=True)
class JiraCommentPageDTO:
    comments: list[JiraCommentDTO]
    start_at: int
    max_results: int
    total: int


class JiraAdapter(Protocol):
    """Protocol implemented by Mock, OAuth 3LO, and Service Account Jira adapters."""

    mode: str

    def list_sites(self) -> list[JiraSiteDTO]: ...

    def list_projects(self) -> list[JiraProjectDTO]: ...

    def check_permissions(self, project_keys: list[str]) -> JiraPermissionDTO: ...

    def search_issues(
        self,
        project_keys: list[str],
        search_text: str | None = None,
        issue_keys: list[str] | None = None,
        max_results: int = 50,
    ) -> list[JiraIssueDTO]: ...

    def get_issue(self, issue_key: str) -> JiraIssueDTO | None: ...

    def create_comment(
        self,
        issue_key: str,
        adf_body: dict[str, Any],
        properties: list[dict[str, Any]] | None = None,
    ) -> JiraCommentDTO: ...

    def list_comments_page(
        self,
        issue_key: str,
        start_at: int = 0,
        max_results: int = 50,
    ) -> JiraCommentPageDTO: ...

    def list_assignable_users(self, project_key: str) -> list[JiraUserDTO]: ...

    def create_issue(
        self,
        project_key: str,
        *,
        summary: str,
        description_adf: dict[str, Any] | None = None,
        issue_type: str = "Task",
        assignee_account_id: str | None = None,
        due_date_iso: str | None = None,
    ) -> JiraIssueDTO: ...

    def update_issue_fields(
        self,
        issue_key: str,
        *,
        assignee_account_id: str | None = None,
        due_date_iso: str | None = None,
    ) -> list[str]: ...
