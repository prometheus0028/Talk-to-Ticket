"""Jira Cloud REST API v3 adapter supporting OAuth 2.0 (3LO) and admin service account."""

from __future__ import annotations

from typing import Any

import httpx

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
from app.services.jql_builder import (
    build_project_issue_search_jql,
    validate_issue_key,
    validate_project_key,
)


def _adf_to_text(node: Any) -> str:
    parts: list[str] = []

    def _walk(item: Any) -> None:
        if isinstance(item, dict):
            if item.get("type") == "text" and isinstance(item.get("text"), str):
                parts.append(item["text"])
            for child in item.get("content", []):
                _walk(child)
        elif isinstance(item, list):
            for el in item:
                _walk(el)

    _walk(node)
    return " ".join(parts).strip()


def _parse_retry_after(header_value: str | None) -> int | None:
    if not header_value:
        return None
    try:
        return max(1, int(header_value.strip()))
    except ValueError:
        return None


def _classify_http_error(response: httpx.Response, *, is_post_comment: bool = False) -> JiraAdapterError:
    status_code = response.status_code
    retry_after = _parse_retry_after(response.headers.get("Retry-After"))
    if status_code == 401:
        return JiraAdapterError(
            code="TOKEN_EXPIRED",
            message="Jira authentication failed or token expired. Reconnect Jira.",
            http_status=401,
        )
    if status_code == 403:
        return JiraAdapterError(
            code="INSUFFICIENT_PERMISSION",
            message="Jira denied access due to insufficient scopes or project permissions.",
            http_status=403,
        )
    if status_code == 404:
        return JiraAdapterError(
            code="RESOURCE_NOT_FOUND",
            message="Requested Jira resource or issue was not found.",
            http_status=404,
        )
    if status_code == 429:
        return JiraAdapterError(
            code="RATE_LIMITED",
            message="Jira rate limit reached. Wait before retrying.",
            http_status=429,
            retryable=not is_post_comment,
            uncertain_outcome=False,
            retry_after_seconds=retry_after,
        )
    if status_code >= 500:
        return JiraAdapterError(
            code="JIRA_UNAVAILABLE",
            message="Jira returned a server error.",
            http_status=status_code,
            retryable=not is_post_comment,
            uncertain_outcome=is_post_comment,
        )
    return JiraAdapterError(
        code="JIRA_REQUEST_FAILED",
        message=f"Jira rejected request with HTTP {status_code}.",
        http_status=status_code,
    )


class JiraCloudAdapter:
    """HTTP adapter for Jira Cloud REST API v3 (works on Free and paid Atlassian plans)."""

    def __init__(
        self,
        *,
        mode: str,
        api_base_url: str,
        browse_base_url: str,
        access_token: str | None = None,
        basic_auth: tuple[str, str] | None = None,
        timeout_seconds: float = 15.0,
        client: httpx.Client | None = None,
    ) -> None:
        self.mode = mode
        self._api_base = api_base_url.rstrip("/")
        self._browse_base = browse_base_url.rstrip("/")
        self._timeout = timeout_seconds
        headers: dict[str, str] = {"Accept": "application/json"}
        if access_token:
            headers["Authorization"] = f"Bearer {access_token}"
        self._client = client or httpx.Client(
            headers=headers,
            auth=basic_auth,
            timeout=timeout_seconds,
        )
        self._owns_client = client is None

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def _request(
        self,
        method: str,
        path_or_url: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        is_post_comment: bool = False,
    ) -> Any:
        url = path_or_url if path_or_url.startswith("http") else f"{self._api_base}{path_or_url}"
        try:
            response = self._client.request(method, url, params=params, json=json_body)
        except httpx.TimeoutException as exc:
            raise JiraAdapterError(
                code="POST_TIMEOUT" if is_post_comment else "JIRA_TIMEOUT",
                message="Timed out communicating with Jira.",
                retryable=not is_post_comment,
                uncertain_outcome=is_post_comment,
            ) from exc
        except httpx.HTTPError as exc:
            raise JiraAdapterError(
                code="JIRA_UNAVAILABLE",
                message="Network error communicating with Jira.",
                retryable=not is_post_comment,
                uncertain_outcome=is_post_comment,
            ) from exc

        if response.status_code >= 400:
            raise _classify_http_error(response, is_post_comment=is_post_comment)
        if not response.content:
            return {}
        return response.json()

    def list_sites(self) -> list[JiraSiteDTO]:
        if self.mode == "service_account":
            return [JiraSiteDTO(cloud_id="service-account", name=self._browse_base, url=self._browse_base)]
        data = self._request("GET", "https://api.atlassian.com/oauth/token/accessible-resources")
        sites: list[JiraSiteDTO] = []
        for item in data if isinstance(data, list) else []:
            sites.append(
                JiraSiteDTO(
                    cloud_id=str(item.get("id", "")),
                    name=str(item.get("name", "")),
                    url=str(item.get("url", "")),
                    scopes=[str(s) for s in item.get("scopes", [])],
                )
            )
        return sites

    def list_projects(self) -> list[JiraProjectDTO]:
        projects: list[JiraProjectDTO] = []
        start_at = 0
        while True:
            data = self._request(
                "GET",
                "/rest/api/3/project/search",
                params={"startAt": start_at, "maxResults": 50},
            )
            values = data.get("values", []) if isinstance(data, dict) else []
            for p in values:
                projects.append(
                    JiraProjectDTO(
                        id=str(p.get("id", "")),
                        key=str(p.get("key", "")).upper(),
                        name=str(p.get("name", "")),
                        project_type=str(p.get("projectTypeKey", "software")),
                    )
                )
            if not values or data.get("isLast", True):
                break
            start_at += len(values)
        return projects

    def check_permissions(self, project_keys: list[str]) -> JiraPermissionDTO:
        myself = self._request("GET", "/rest/api/3/myself")
        can_read = True
        can_comment = False
        if project_keys:
            first_key = validate_project_key(project_keys[0])
            perms_data = self._request(
                "GET",
                "/rest/api/3/mypermissions",
                params={"projectKey": first_key, "permissions": "BROWSE_PROJECTS,ADD_COMMENTS"},
            )
            perms = perms_data.get("permissions", {}) if isinstance(perms_data, dict) else {}
            can_read = bool(perms.get("BROWSE_PROJECTS", {}).get("havePermission", False))
            can_comment = bool(perms.get("ADD_COMMENTS", {}).get("havePermission", False))
        else:
            perms_data = self._request(
                "GET",
                "/rest/api/3/mypermissions",
                params={"permissions": "BROWSE_PROJECTS,ADD_COMMENTS"},
            )
            perms = perms_data.get("permissions", {}) if isinstance(perms_data, dict) else {}
            can_read = bool(perms.get("BROWSE_PROJECTS", {}).get("havePermission", False))
            can_comment = bool(perms.get("ADD_COMMENTS", {}).get("havePermission", False))
        return JiraPermissionDTO(
            can_read_issues=can_read,
            can_create_comments=can_comment,
            account_display_name=str(myself.get("displayName")) if myself.get("displayName") else None,
            account_email=str(myself.get("emailAddress")) if myself.get("emailAddress") else None,
            jira_account_id=str(myself.get("accountId")) if myself.get("accountId") else None,
            detail="Validated directly against Jira Cloud REST API v3 /mypermissions.",
        )

    def get_user_hierarchy(self, project_keys: list[str]) -> dict[str, dict[str, bool]]:
        """Query Jira /mypermissions globally and per project to mirror real role hierarchy."""
        result: dict[str, dict[str, bool]] = {"__global__": {"is_global_admin": False}}
        try:
            glob_data = self._request(
                "GET",
                "/rest/api/3/mypermissions",
                params={"permissions": "ADMINISTER"},
            )
            glob_perms = glob_data.get("permissions", {}) if isinstance(glob_data, dict) else {}
            result["__global__"]["is_global_admin"] = bool(
                glob_perms.get("ADMINISTER", {}).get("havePermission", False)
            )
        except JiraAdapterError:
            pass

        perm_list = "BROWSE_PROJECTS,ADD_COMMENTS,ASSIGN_ISSUES,EDIT_ISSUES,ADMINISTER_PROJECTS"
        for raw_key in project_keys:
            key = validate_project_key(raw_key)
            try:
                data = self._request(
                    "GET",
                    "/rest/api/3/mypermissions",
                    params={"projectKey": key, "permissions": perm_list},
                )
                perms = data.get("permissions", {}) if isinstance(data, dict) else {}
                can_read = bool(perms.get("BROWSE_PROJECTS", {}).get("havePermission", False))
                can_comment = bool(perms.get("ADD_COMMENTS", {}).get("havePermission", False))
                can_assign = bool(perms.get("ASSIGN_ISSUES", {}).get("havePermission", False))
                can_edit = bool(perms.get("EDIT_ISSUES", {}).get("havePermission", False))
                can_admin = bool(perms.get("ADMINISTER_PROJECTS", {}).get("havePermission", False))
                result[key] = {
                    "can_read": can_read,
                    "can_comment": can_comment,
                    "can_approve": can_admin or can_assign or can_edit,
                    "can_admin": can_admin,
                }
            except JiraAdapterError:
                # Fail closed to least privilege on transient permission check errors.
                result[key] = {
                    "can_read": True,
                    "can_comment": False,
                    "can_approve": False,
                    "can_admin": False,
                }
        return result

    def _to_issue_dto(self, raw: dict[str, Any]) -> JiraIssueDTO:
        key = str(raw.get("key", "")).upper()
        fields = raw.get("fields", {}) or {}
        proj = fields.get("project", {}) or {}
        assignee = fields.get("assignee") or {}
        reporter = fields.get("reporter") or {}
        status = fields.get("status") or {}
        desc_raw = fields.get("description")
        desc = _adf_to_text(desc_raw) if isinstance(desc_raw, dict) else str(desc_raw or "")
        linked: list[str] = []
        for link in fields.get("issuelinks", []) or []:
            for side in ("inwardIssue", "outwardIssue"):
                target = link.get(side)
                if isinstance(target, dict) and target.get("key"):
                    linked.append(str(target["key"]).upper())
        return JiraIssueDTO(
            issue_key=key,
            project_key=str(proj.get("key", key.split("-", 1)[0])).upper(),
            summary=str(fields.get("summary", "")),
            description=desc,
            status_name=str(status.get("name", "Unknown")),
            assignee_account_id=str(assignee.get("accountId")) if assignee.get("accountId") else None,
            assignee_display_name=str(assignee.get("displayName")) if assignee.get("displayName") else None,
            reporter_display_name=str(reporter.get("displayName")) if reporter.get("displayName") else None,
            labels=[str(lbl) for lbl in fields.get("labels", []) or []],
            components=[str(c.get("name", "")) for c in fields.get("components", []) or [] if c.get("name")],
            linked_keys=linked,
            browse_url=f"{self._browse_base}/browse/{key}",
        )

    def search_issues(
        self,
        project_keys: list[str],
        search_text: str | None = None,
        issue_keys: list[str] | None = None,
        max_results: int = 50,
    ) -> list[JiraIssueDTO]:
        jql = build_project_issue_search_jql(
            project_keys=project_keys,
            search_text=search_text,
            issue_keys=issue_keys,
        )
        # Use Jira Cloud enhanced JQL search endpoint (/rest/api/3/search/jql)
        collected: list[JiraIssueDTO] = []
        next_page_token: str | None = None
        fields = [
            "summary",
            "description",
            "status",
            "assignee",
            "reporter",
            "labels",
            "components",
            "issuelinks",
            "project",
        ]
        while len(collected) < max_results:
            body: dict[str, Any] = {
                "jql": jql,
                "maxResults": min(50, max_results - len(collected)),
                "fields": fields,
            }
            if next_page_token:
                body["nextPageToken"] = next_page_token
            data = self._request("POST", "/rest/api/3/search/jql", json_body=body)
            issues = data.get("issues", []) if isinstance(data, dict) else []
            for raw in issues:
                collected.append(self._to_issue_dto(raw))
            next_page_token = data.get("nextPageToken") if isinstance(data, dict) else None
            if not next_page_token or not issues:
                break
        return collected

    def get_issue(self, issue_key: str) -> JiraIssueDTO | None:
        normalized = validate_issue_key(issue_key)
        try:
            raw = self._request(
                "GET",
                f"/rest/api/3/issue/{normalized}",
                params={
                    "fields": "summary,description,status,assignee,reporter,labels,components,issuelinks,project"
                },
            )
        except JiraAdapterError as exc:
            if exc.http_status == 404:
                return None
            raise
        return self._to_issue_dto(raw)

    def create_comment(
        self,
        issue_key: str,
        adf_body: dict[str, Any],
        properties: list[dict[str, Any]] | None = None,
    ) -> JiraCommentDTO:
        normalized = validate_issue_key(issue_key)
        payload: dict[str, Any] = {"body": adf_body}
        if properties:
            payload["properties"] = properties
        # Single non-retried POST; timeouts raise uncertain_outcome=True.
        raw = self._request(
            "POST",
            f"/rest/api/3/issue/{normalized}/comment",
            json_body=payload,
            is_post_comment=True,
        )
        comment_id = str(raw.get("id", ""))
        if not comment_id:
            raise JiraAdapterError(
                code="AMBIGUOUS_COMMENT_RESPONSE",
                message="Jira returned HTTP 2xx without a comment ID.",
                uncertain_outcome=True,
            )
        author = raw.get("author") or {}
        return JiraCommentDTO(
            comment_id=comment_id,
            body_text=_adf_to_text(raw.get("body", {})),
            adf_json=raw.get("body", {}),
            author_display_name=str(author.get("displayName")) if author.get("displayName") else None,
            created_at=str(raw.get("created")) if raw.get("created") else None,
            self_url=f"{self._browse_base}/browse/{normalized}?focusedCommentId={comment_id}",
        )

    def list_comments_page(
        self,
        issue_key: str,
        start_at: int = 0,
        max_results: int = 50,
    ) -> JiraCommentPageDTO:
        normalized = validate_issue_key(issue_key)
        data = self._request(
            "GET",
            f"/rest/api/3/issue/{normalized}/comment",
            params={
                "startAt": start_at,
                "maxResults": max_results,
                "expand": "properties",
                "orderBy": "created",
            },
        )
        comments: list[JiraCommentDTO] = []
        for raw in data.get("comments", []) if isinstance(data, dict) else []:
            prop_map: dict[str, Any] = {}
            for prop in raw.get("properties", []) or []:
                key = prop.get("key")
                if isinstance(key, str):
                    prop_map[key] = prop.get("value")
            author = raw.get("author") or {}
            cid = str(raw.get("id", ""))
            comments.append(
                JiraCommentDTO(
                    comment_id=cid,
                    body_text=_adf_to_text(raw.get("body", {})),
                    adf_json=raw.get("body", {}),
                    properties=prop_map,
                    author_display_name=str(author.get("displayName")) if author.get("displayName") else None,
                    created_at=str(raw.get("created")) if raw.get("created") else None,
                    self_url=f"{self._browse_base}/browse/{normalized}?focusedCommentId={cid}",
                )
            )
        return JiraCommentPageDTO(
            comments=comments,
            start_at=int(data.get("startAt", start_at)),
            max_results=int(data.get("maxResults", max_results)),
            total=int(data.get("total", len(comments))),
        )

    def list_assignable_users(self, project_key: str) -> list[JiraUserDTO]:
        validated = validate_project_key(project_key)
        data = self._request(
            "GET",
            "/rest/api/3/user/assignable/search",
            params={"project": validated, "maxResults": 100},
        )
        users: list[JiraUserDTO] = []
        seen: set[str] = set()
        for raw in data if isinstance(data, list) else []:
            if not raw.get("active", True):
                continue
            account_type = raw.get("accountType")
            if account_type and account_type != "atlassian":
                continue
            account_id = str(raw.get("accountId", "")).strip()
            display_name = str(raw.get("displayName", "")).strip()
            if not account_id or not display_name or account_id in seen:
                continue
            seen.add(account_id)
            users.append(
                JiraUserDTO(
                    account_id=account_id,
                    display_name=display_name,
                    email=str(raw.get("emailAddress")) if raw.get("emailAddress") else None,
                    active=True,
                )
            )
        return users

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
        validated = validate_project_key(project_key)
        fields: dict[str, Any] = {
            "project": {"key": validated},
            "summary": summary.strip()[:255],
            "issuetype": {"name": issue_type.strip() or "Task"},
        }
        if description_adf:
            fields["description"] = description_adf
        if assignee_account_id:
            fields["assignee"] = {"accountId": assignee_account_id}
        if due_date_iso:
            fields["duedate"] = due_date_iso
        raw = self._request("POST", "/rest/api/3/issue", json_body={"fields": fields})
        new_key = str(raw.get("key", "")).strip().upper()
        if not new_key:
            raise JiraAdapterError(
                code="CREATE_ISSUE_INVALID_RESPONSE",
                message="Jira did not return an issue key after creating the ticket.",
            )
        try:
            fetched = self.get_issue(new_key)
            if fetched is not None:
                return fetched
        except JiraAdapterError:
            pass
        return JiraIssueDTO(
            issue_key=new_key,
            project_key=validated,
            summary=summary.strip()[:255],
            description=_adf_to_text(description_adf) if description_adf else "",
            status_name="To Do",
            assignee_account_id=assignee_account_id,
            browse_url=f"{self._browse_base}/browse/{new_key}",
        )

    def update_issue_fields(
        self,
        issue_key: str,
        *,
        assignee_account_id: str | None = None,
        due_date_iso: str | None = None,
    ) -> list[str]:
        normalized = validate_issue_key(issue_key)
        fields: dict[str, Any] = {}
        if assignee_account_id:
            fields["assignee"] = {"accountId": assignee_account_id}
        if due_date_iso:
            fields["duedate"] = due_date_iso
        if not fields:
            return []
        self._request("PUT", f"/rest/api/3/issue/{normalized}", json_body={"fields": fields})
        return list(fields.keys())
