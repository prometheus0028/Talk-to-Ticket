"""Zoom auto-capture adapter using Server-to-Server OAuth + Cloud Recording Transcripts API.

Requires a Zoom Server-to-Server OAuth app with scope:
    cloud_recording:read:list_user_recordings:admin (or user-level equivalent)
"""

from __future__ import annotations

from datetime import UTC, datetime
from urllib.parse import urlparse

import httpx

from app.core.config import Settings
from app.integrations.meetings.base import CapturedMeetingDTO, MeetingCaptureError

_ZOOM_OAUTH_URL = "https://zoom.us/oauth/token"
_ZOOM_API_BASE = "https://api.zoom.us/v2"


class ZoomCaptureAdapter:
    provider_name = "zoom"

    def __init__(self, settings: Settings, *, client: httpx.Client | None = None) -> None:
        self._settings = settings
        self._client = client

    def is_configured(self) -> bool:
        return self._settings.has_zoom_capture

    def _get_access_token(self, http: httpx.Client) -> str:
        resp = http.post(
            _ZOOM_OAUTH_URL,
            params={
                "grant_type": "account_credentials",
                "account_id": self._settings.zoom_capture_account_id.strip(),
            },
            auth=(
                self._settings.zoom_capture_client_id.strip(),
                self._settings.zoom_capture_client_secret.strip(),
            ),
        )
        if resp.status_code == 429:
            raise MeetingCaptureError(
                "ZOOM_RATE_LIMITED",
                "Zoom API rate limit reached. Retry after backoff.",
                http_status=429,
                retryable=True,
            )
        if resp.status_code >= 400:
            raise MeetingCaptureError(
                "ZOOM_AUTH_FAILED",
                "Could not authenticate with Zoom Server-to-Server OAuth.",
                http_status=resp.status_code,
            )
        token = str(resp.json().get("access_token") or "")
        if not token:
            raise MeetingCaptureError("ZOOM_AUTH_FAILED", "Zoom returned an empty access token.")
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
                "Zoom auto-capture is not configured on this server.",
                http_status=400,
            )
        since_date = since.astimezone(UTC).strftime("%Y-%m-%d")
        owns = self._client is None
        http = self._client or httpx.Client(timeout=15.0)
        try:
            token = self._get_access_token(http)
            headers = {"Authorization": f"Bearer {token}"}
            resp = http.get(
                f"{_ZOOM_API_BASE}/users/me/recordings",
                params={"from": since_date, "page_size": max(1, min(limit, 30))},
                headers=headers,
            )
            if resp.status_code == 429:
                raise MeetingCaptureError(
                    "ZOOM_RATE_LIMITED",
                    "Zoom API rate limit reached while listing recordings.",
                    http_status=429,
                    retryable=True,
                )
            if resp.status_code >= 400:
                raise MeetingCaptureError(
                    "ZOOM_FETCH_FAILED",
                    "Failed to list Zoom cloud recordings.",
                    http_status=resp.status_code,
                    retryable=resp.status_code >= 500,
                )
            meetings = list(resp.json().get("meetings") or [])[: max(1, min(limit, 30))]
            results: list[CapturedMeetingDTO] = []
            for m in meetings:
                ext_id = str(m.get("uuid") or m.get("id") or "").strip()
                if not ext_id:
                    continue
                files = list(m.get("recording_files") or [])
                transcript_file = next(
                    (f for f in files if str(f.get("file_type") or "").upper() == "TRANSCRIPT"),
                    None,
                )
                if transcript_file is None:
                    continue
                dl_url = str(transcript_file.get("download_url") or "")
                parsed_dl = urlparse(dl_url)
                host = (parsed_dl.hostname or "").lower()
                if parsed_dl.scheme != "https" or not (host == "zoom.us" or host.endswith(".zoom.us")):
                    continue
                dl_resp = http.get(dl_url, headers=headers, follow_redirects=True)
                if dl_resp.status_code == 429:
                    raise MeetingCaptureError(
                        "ZOOM_RATE_LIMITED",
                        "Zoom API rate limit reached while downloading transcript.",
                        http_status=429,
                        retryable=True,
                    )
                if dl_resp.status_code >= 400 or not dl_resp.text.strip():
                    continue
                m_date = None
                start_raw = m.get("start_time")
                if isinstance(start_raw, str):
                    try:
                        m_date = datetime.fromisoformat(start_raw.replace("Z", "+00:00"))
                    except ValueError:
                        m_date = None
                results.append(
                    CapturedMeetingDTO(
                        provider="zoom",
                        external_meeting_id=ext_id,
                        title=str(m.get("topic") or f"Zoom Meeting {ext_id[:8]}")[:280],
                        transcript_text=dl_resp.text,
                        transcript_format="vtt",
                        meeting_date=m_date,
                    )
                )
            return results
        except httpx.HTTPError as exc:
            raise MeetingCaptureError(
                "ZOOM_NETWORK_ERROR",
                "Network error communicating with Zoom API.",
                retryable=True,
            ) from exc
        finally:
            if owns:
                http.close()
