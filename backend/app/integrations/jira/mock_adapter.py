"""In-memory synthetic Jira adapter for zero-credential local development and tests.

Always reports mode='mock' so callers and UI never confuse mock data with live Jira.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from app.integrations.jira.base import (
    JiraAdapterError,
    JiraCommentDTO,
    JiraCommentPageDTO,
    JiraIssueDTO,
    JiraPermissionDTO,
    JiraProjectDTO,
    JiraSiteDTO,
    JiraUserDTO,
)
from app.services.jql_builder import validate_issue_key, validate_project_key


def _extract_plain_text_from_adf(adf: dict[str, Any]) -> str:
    chunks: list[str] = []

    def _walk(node: Any) -> None:
        if isinstance(node, dict):
            if node.get("type") == "text" and isinstance(node.get("text"), str):
                chunks.append(node["text"])
            for child in node.get("content", []):
                _walk(child)
        elif isinstance(node, list):
            for item in node:
                _walk(item)

    _walk(adf)
    return " ".join(chunks).strip()


class MockJiraAdapter:
    """Thread-safe-enough deterministic synthetic Jira Cloud simulator."""

    mode = "mock"

    def __init__(
        self,
        *,
        can_read: bool = True,
        can_comment: bool = True,
        simulate_post_behavior: str = "success",
    ) -> None:
        self.can_read = can_read
        self.can_comment = can_comment
        self.simulate_post_behavior = simulate_post_behavior
        self.sites: list[JiraSiteDTO] = [
            JiraSiteDTO(
                cloud_id="mock-cloud-001",
                name="Talk to Ticket Demo Sandbox (MOCK)",
                url="https://mock-sandbox.atlassian.net",
                scopes=["read:jira-work", "write:jira-work", "read:jira-user"],
            )
        ]
        self.projects: list[JiraProjectDTO] = [
            JiraProjectDTO(id="10001", key="DEMO", name="Demo Product Launch (MOCK)"),
            JiraProjectDTO(id="10002", key="ENG", name="Platform Engineering (MOCK)"),
            JiraProjectDTO(id="10003", key="SECRET", name="Restricted Leadership (MOCK)"),
        ]
        self.issues: dict[str, JiraIssueDTO] = {
            "DEMO-101": JiraIssueDTO(
                issue_key="DEMO-101",
                project_key="DEMO",
                summary="Fix API timeout during bulk invoice export",
                description="Customers experience HTTP 504 timeouts exporting more than 5,000 invoices.",
                status_name="In Progress",
                assignee_account_id="jira-acct-rahul",
                assignee_display_name="Rahul Sharma",
                reporter_display_name="Maya Patel",
                labels=["backend", "performance", "invoice"],
                components=["billing-api"],
                linked_keys=["ENG-204"],
                browse_url="https://mock-sandbox.atlassian.net/browse/DEMO-101",
            ),
            "DEMO-102": JiraIssueDTO(
                issue_key="DEMO-102",
                project_key="DEMO",
                summary="Complete OAuth 2.0 callback CSRF review",
                description="Validate state nonce binding, expiry, and replay prevention on callback route.",
                status_name="In Review",
                assignee_account_id="jira-acct-priya",
                assignee_display_name="Priya Nair",
                reporter_display_name="Ankit Verma",
                labels=["security", "oauth"],
                components=["auth"],
                browse_url="https://mock-sandbox.atlassian.net/browse/DEMO-102",
            ),
            "DEMO-103": JiraIssueDTO(
                issue_key="DEMO-103",
                project_key="DEMO",
                summary="Update onboarding email template copy",
                description="Align welcome email copy with updated workspace security notice.",
                status_name="To Do",
                assignee_account_id="jira-acct-maya",
                assignee_display_name="Maya Patel",
                reporter_display_name="Priya Nair",
                labels=["email", "copy"],
                components=["growth"],
                browse_url="https://mock-sandbox.atlassian.net/browse/DEMO-103",
            ),
            "ENG-204": JiraIssueDTO(
                issue_key="ENG-204",
                project_key="ENG",
                summary="Migrate invoice export query to PostgreSQL read replica",
                description="Reduce primary database CPU spikes caused by large reporting queries.",
                status_name="In Progress",
                assignee_account_id="jira-acct-ankit",
                assignee_display_name="Ankit Verma",
                reporter_display_name="Rahul Sharma",
                labels=["database", "postgres", "invoice"],
                components=["infra"],
                linked_keys=["DEMO-101"],
                browse_url="https://mock-sandbox.atlassian.net/browse/ENG-204",
            ),
            "ENG-205": JiraIssueDTO(
                issue_key="ENG-205",
                project_key="ENG",
                summary="Rotate staging webhook signing secrets",
                description="Quarterly secret rotation across CI and staging webhook endpoints.",
                status_name="To Do",
                assignee_account_id="jira-acct-rahul",
                assignee_display_name="Rahul Sharma",
                reporter_display_name="Ankit Verma",
                labels=["security", "ops"],
                components=["infra"],
                browse_url="https://mock-sandbox.atlassian.net/browse/ENG-205",
            ),
            "SECRET-99": JiraIssueDTO(
                issue_key="SECRET-99",
                project_key="SECRET",
                summary="Confidential board budget planning",
                description="Restricted ticket used to verify cross-project access denial.",
                status_name="Open",
                assignee_display_name="Executive Admin",
                browse_url="https://mock-sandbox.atlassian.net/browse/SECRET-99",
            ),
        }
        self.comments_by_issue: dict[str, list[JiraCommentDTO]] = {}

    def list_sites(self) -> list[JiraSiteDTO]:
        return list(self.sites)

    def list_projects(self) -> list[JiraProjectDTO]:
        return list(self.projects)

    def check_permissions(self, project_keys: list[str]) -> JiraPermissionDTO:
        for key in project_keys:
            validate_project_key(key)
        return JiraPermissionDTO(
            can_read_issues=self.can_read,
            can_create_comments=self.can_comment,
            account_display_name="Mock Sandbox User (DEMO)",
            account_email="mock-jira@example.local",
            jira_account_id="mock-jira-account-001",
            detail="Simulated permissions from MockJiraAdapter (not connected to live Jira).",
        )

    def search_issues(
        self,
        project_keys: list[str],
        search_text: str | None = None,
        issue_keys: list[str] | None = None,
        max_results: int = 50,
    ) -> list[JiraIssueDTO]:
        if not self.can_read:
            raise JiraAdapterError(
                code="INSUFFICIENT_PERMISSION",
                message="Mock Jira connection lacks issue read permission.",
                http_status=403,
            )
        allowed = {validate_project_key(k) for k in project_keys}
        key_filter = {validate_issue_key(k) for k in issue_keys} if issue_keys else None
        q = (search_text or "").strip().lower()
        results: list[JiraIssueDTO] = []
        for issue in self.issues.values():
            if issue.project_key not in allowed:
                continue
            if key_filter and issue.issue_key not in key_filter:
                continue
            if q:
                haystack = f"{issue.issue_key} {issue.summary} {issue.description}".lower()
                if q not in haystack:
                    continue
            results.append(issue)
            if len(results) >= max_results:
                break
        return results

    def get_issue(self, issue_key: str) -> JiraIssueDTO | None:
        if not self.can_read:
            raise JiraAdapterError(
                code="INSUFFICIENT_PERMISSION",
                message="Mock Jira connection lacks issue read permission.",
                http_status=403,
            )
        normalized = validate_issue_key(issue_key)
        return self.issues.get(normalized)

    def _store_comment(
        self,
        issue_key: str,
        adf_body: dict[str, Any],
        properties: list[dict[str, Any]] | None,
    ) -> JiraCommentDTO:
        comment_id = f"mock-c-{uuid.uuid4().hex[:10]}"
        prop_map: dict[str, Any] = {}
        for prop in properties or []:
            key = prop.get("key")
            if isinstance(key, str):
                prop_map[key] = prop.get("value")
        dto = JiraCommentDTO(
            comment_id=comment_id,
            body_text=_extract_plain_text_from_adf(adf_body),
            adf_json=adf_body,
            properties=prop_map,
            author_display_name="Mock Sandbox User (DEMO)",
            created_at=datetime.now(UTC).isoformat(),
            self_url=f"https://mock-sandbox.atlassian.net/browse/{issue_key}?focusedCommentId={comment_id}",
        )
        self.comments_by_issue.setdefault(issue_key, []).append(dto)
        return dto

    def create_comment(
        self,
        issue_key: str,
        adf_body: dict[str, Any],
        properties: list[dict[str, Any]] | None = None,
    ) -> JiraCommentDTO:
        normalized = validate_issue_key(issue_key)
        if not self.can_comment:
            raise JiraAdapterError(
                code="COMMENT_PERMISSION_DENIED",
                message="Mock Jira connection lacks permission to add comments.",
                http_status=403,
            )
        if normalized not in self.issues:
            raise JiraAdapterError(
                code="ISSUE_NOT_FOUND",
                message=f"Issue {normalized} was not found.",
                http_status=404,
            )
        behavior = self.simulate_post_behavior
        if behavior == "rate_limit":
            raise JiraAdapterError(
                code="RATE_LIMITED",
                message="Mock Jira rate limit reached.",
                http_status=429,
                retryable=True,
                retry_after_seconds=30,
            )
        if behavior == "timeout_before_accept":
            raise JiraAdapterError(
                code="POST_TIMEOUT",
                message="Timed out before Jira confirmed receipt.",
                retryable=False,
                uncertain_outcome=True,
            )
        if behavior == "timeout_after_accept":
            self._store_comment(normalized, adf_body, properties)
            raise JiraAdapterError(
                code="POST_TIMEOUT",
                message="Timed out waiting for Jira response after submission.",
                retryable=False,
                uncertain_outcome=True,
            )
        if behavior == "forbidden":
            raise JiraAdapterError(
                code="COMMENT_PERMISSION_DENIED",
                message="Jira rejected comment creation due to permissions.",
                http_status=403,
            )
        return self._store_comment(normalized, adf_body, properties)

    def list_comments_page(
        self,
        issue_key: str,
        start_at: int = 0,
        max_results: int = 50,
    ) -> JiraCommentPageDTO:
        normalized = validate_issue_key(issue_key)
        if not self.can_read:
            raise JiraAdapterError(
                code="INSUFFICIENT_PERMISSION",
                message="Mock Jira connection lacks issue read permission.",
                http_status=403,
            )
        all_comments = self.comments_by_issue.get(normalized, [])
        page = all_comments[start_at : start_at + max_results]
        return JiraCommentPageDTO(
            comments=page,
            start_at=start_at,
            max_results=max_results,
            total=len(all_comments),
        )

    def list_assignable_users(self, project_key: str) -> list[JiraUserDTO]:
        validate_project_key(project_key)
        return [
            JiraUserDTO(account_id="jira-acct-rahul", display_name="Rahul Sharma", email="owner@demo.local"),
            JiraUserDTO(account_id="jira-acct-priya", display_name="Priya Nair", email="admin@demo.local"),
            JiraUserDTO(account_id="jira-acct-ankit", display_name="Ankit Verma", email="lead@demo.local"),
            JiraUserDTO(account_id="jira-acct-maya", display_name="Maya Patel", email="member@demo.local"),
        ]

    def create_issue(
        self,
        project_key: str,
        *,
        summary: str,
        description_adf: dict[str, Any] | None = None,
        issue_type: str = "Task",
        assignee_account_id: str | None = None,
        due_date_iso: str | None = None,
    ) -> JiraIssueDTO:
        if not self.can_comment:
            raise JiraAdapterError(
                code="CREATE_ISSUE_PERMISSION_DENIED",
                message="Mock Jira connection lacks permission to create issues.",
                http_status=403,
            )
        proj = validate_project_key(project_key)
        existing_nums = [
            int(k.split("-", 1)[1])
            for k in self.issues
            if k.startswith(f"{proj}-") and k.split("-", 1)[1].isdigit()
        ]
        next_num = (max(existing_nums) + 1) if existing_nums else 101
        new_key = f"{proj}-{next_num}"
        assignee_name: str | None = None
        if assignee_account_id:
            match_u = next(
                (u for u in self.list_assignable_users(proj) if u.account_id == assignee_account_id),
                None,
            )
            assignee_name = match_u.display_name if match_u else assignee_account_id
        desc_text = _extract_plain_text_from_adf(description_adf) if description_adf else ""
        dto = JiraIssueDTO(
            issue_key=new_key,
            project_key=proj,
            summary=summary.strip(),
            description=desc_text,
            status_name="To Do",
            assignee_account_id=assignee_account_id,
            assignee_display_name=assignee_name,
            labels=[issue_type.lower()],
            browse_url=f"https://mock-sandbox.atlassian.net/browse/{new_key}",
        )
        self.issues[new_key] = dto
        return dto

    def update_issue_fields(
        self,
        issue_key: str,
        *,
        assignee_account_id: str | None = None,
        due_date_iso: str | None = None,
    ) -> list[str]:
        normalized = validate_issue_key(issue_key)
        if not self.can_comment:
            raise JiraAdapterError(
                code="UPDATE_ISSUE_PERMISSION_DENIED",
                message="Mock Jira connection lacks permission to edit issue fields.",
                http_status=403,
            )
        existing = self.issues.get(normalized)
        if existing is None:
            raise JiraAdapterError(
                code="ISSUE_NOT_FOUND",
                message=f"Issue {normalized} was not found.",
                http_status=404,
            )
        updated_fields: list[str] = []
        new_acct = existing.assignee_account_id
        new_name = existing.assignee_display_name
        if assignee_account_id:
            match_u = next(
                (u for u in self.list_assignable_users(existing.project_key) if u.account_id == assignee_account_id),
                None,
            )
            new_acct = assignee_account_id
            new_name = match_u.display_name if match_u else existing.assignee_display_name
            updated_fields.append("assignee")
        if due_date_iso:
            updated_fields.append("duedate")
        if updated_fields:
            self.issues[normalized] = JiraIssueDTO(
                issue_key=existing.issue_key,
                project_key=existing.project_key,
                summary=existing.summary,
                description=existing.description,
                status_name=existing.status_name,
                assignee_account_id=new_acct,
                assignee_display_name=new_name,
                reporter_display_name=existing.reporter_display_name,
                labels=list(existing.labels),
                components=list(existing.components),
                linked_keys=list(existing.linked_keys),
                browse_url=existing.browse_url,
            )
        return updated_fields


_GLOBAL_MOCK_ADAPTER = MockJiraAdapter()


def get_shared_mock_adapter() -> MockJiraAdapter:
    """Return process-wide shared mock adapter so posted comments remain visible across requests."""
    return _GLOBAL_MOCK_ADAPTER
