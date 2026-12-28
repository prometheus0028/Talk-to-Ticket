"""Microsoft Teams auto-capture adapter using Microsoft Graph OnlineMeetings transcripts API.

Requires an Azure AD (Entra ID) App Registration with Application permissions:
    OnlineMeetings.Read.All, OnlineMeetingTranscript.Read.All
plus a Teams Application Access Policy granting access to target meeting organizers.
"""

from __future__ import annotations

from datetime import UTC, datetime
from urllib.parse import quote

import httpx

from app.core.config import Settings
from app.integrations.meetings.base import CapturedMeetingDTO, MeetingCaptureError

_GRAPH_BASE = "https://graph.microsoft.com/v1.0"
_LOGIN_BASE = "https://login.microsoftonline.com"


class TeamsCaptureAdapter:
    provider_name = "teams"

    def __init__(self, settings: Settings, *, client: httpx.Client | None = None) -> None:
        self._settings = settings
        self._client = client

    def is_configured(self) -> bool:
        return self._settings.has_teams_capture

    def _get_access_token(self, http: httpx.Client) -> str:
        tenant_id = quote(self._settings.teams_capture_tenant_id.strip(), safe="")
        token_url = f"{_LOGIN_BASE}/{tenant_id}/oauth2/v2.0/token"
        resp = http.post(
            token_url,
            data={
                "grant_type": "client_credentials",
                "client_id": self._settings.teams_capture_client_id.strip(),
                "client_secret": self._settings.teams_capture_client_secret.strip(),
                "scope": "https://graph.microsoft.com/.default",
            },
        )
        if resp.status_code == 429:
            raise MeetingCaptureError(
                "TEAMS_RATE_LIMITED",
                "Microsoft Graph rate limit reached. Retry after backoff.",
                http_status=429,
                retryable=True,
            )
        if resp.status_code >= 400:
            raise MeetingCaptureError(
                "TEAMS_AUTH_FAILED",
                "Could not authenticate with Microsoft Graph.",
                http_status=resp.status_code,
            )
        token = str(resp.json().get("access_token") or "")
        if not token:
            raise MeetingCaptureError("TEAMS_AUTH_FAILED", "Microsoft Graph returned an empty token.")
        return token

    def fetch_recent_transcripts(
        self,
        *,
        since: datetime,
        limit: int = 10,
    ) -> list[CapturedMeetingDTO]:
        if not self.is_configured():
            raise MeetingCaptureError(
                "PROVIDER_NOT_CONFIGURED",
                "Microsoft Teams auto-capture is not configured on this server.",
                http_status=400,
            )
        organizer = self._settings.teams_capture_organizer_user_id.strip()
        if not organizer:
            raise MeetingCaptureError(
                "TEAMS_ORGANIZER_REQUIRED",
                "Set TEAMS_CAPTURE_ORGANIZER_USER_ID to fetch organizer meeting transcripts.",
                http_status=400,
            )

        since_iso = since.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        owns = self._client is None
        http = self._client or httpx.Client(timeout=15.0)
        try:
            token = self._get_access_token(http)
            headers = {"Authorization": f"Bearer {token}"}
            org_seg = quote(organizer, safe="")
            list_url = (
                f"{_GRAPH_BASE}/users/{org_seg}/onlineMeetings/getAllTranscripts"
                f"(meetingOrganizerUserId='{org_seg}',startDateTime={since_iso})"
            )
            resp = http.get(list_url, headers=headers)
            if resp.status_code == 429:
                raise MeetingCaptureError(
                    "TEAMS_RATE_LIMITED",
                    "Microsoft Graph rate limit reached while listing transcripts.",
                    http_status=429,
                    retryable=True,
                )
            if resp.status_code >= 400:
                raise MeetingCaptureError(
                    "TEAMS_FETCH_FAILED",
                    "Failed to list Microsoft Teams transcripts.",
                    http_status=resp.status_code,
                    retryable=resp.status_code >= 500,
                )
            items = list(resp.json().get("value") or [])[: max(1, min(limit, 50))]
            results: list[CapturedMeetingDTO] = []
            for entry in items:
                content_url = str(entry.get("transcriptContentUrl") or "")
                meeting_id = str(entry.get("meetingId") or entry.get("id") or "").strip()
                if not content_url.startswith("https://graph.microsoft.com/") or not meeting_id:
                    continue
                c_resp = http.get(
                    content_url,
                    headers={**headers, "Accept": "text/vtt"},
                )
                if c_resp.status_code == 429:
                    raise MeetingCaptureError(
                        "TEAMS_RATE_LIMITED",
                        "Microsoft Graph rate limit reached while downloading transcript.",
                        http_status=429,
                        retryable=True,
                    )
                if c_resp.status_code >= 400 or not c_resp.text.strip():
                    continue
                created_raw = entry.get("createdDateTime")
                m_date = None
                if isinstance(created_raw, str):
                    try:
                        m_date = datetime.fromisoformat(created_raw.replace("Z", "+00:00"))
                    except ValueError:
                        m_date = None
                title = str(entry.get("meetingSubject") or f"Teams Meeting {meeting_id[:8]}")[:280]
                results.append(
                    CapturedMeetingDTO(
                        provider="teams",
                        external_meeting_id=f"{meeting_id}:{entry.get('id', '')}".strip(":"),
                        title=title,
                        transcript_text=c_resp.text,
                        transcript_format="vtt",
                        meeting_date=m_date,
                    )
                )
            return results
        except httpx.HTTPError as exc:
            raise MeetingCaptureError(
                "TEAMS_NETWORK_ERROR",
                "Network error communicating with Microsoft Graph.",
                retryable=True,
            ) from exc
        finally:
            if owns:
                http.close()
