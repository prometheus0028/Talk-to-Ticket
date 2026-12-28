"""Google Meet auto-capture adapter reading transcript files from a shared Google Drive folder.

Uses a Google Cloud Service Account JSON (drive.readonly scope) with RS256 JWT exchange via
`cryptography` (no extra SDK required). Share the target Meet Recordings folder with the
service account email as Viewer.
"""

from __future__ import annotations

import base64
import json
import re
import time
from datetime import UTC, datetime
from urllib.parse import quote

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from app.core.config import Settings
from app.integrations.meetings.base import CapturedMeetingDTO, MeetingCaptureError

_GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105
_DRIVE_API_BASE = "https://www.googleapis.com/drive/v3"


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


class GoogleMeetCaptureAdapter:
    provider_name = "google_meet"

    def __init__(self, settings: Settings, *, client: httpx.Client | None = None) -> None:
        self._settings = settings
        self._client = client

    def is_configured(self) -> bool:
        return self._settings.has_gmeet_capture

    def _build_signed_assertion(self, sa_info: dict[str, str]) -> str:
        client_email = sa_info.get("client_email", "").strip()
        private_key_pem = sa_info.get("private_key", "").strip()
        if not client_email or not private_key_pem:
            raise MeetingCaptureError(
                "GMEET_INVALID_CREDENTIALS",
                "Google service account JSON is missing client_email or private_key.",
                http_status=400,
            )
        now = int(time.time())
        header = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}).encode("utf-8"))
        claims = _b64url(
            json.dumps(
                {
                    "iss": client_email,
                    "scope": "https://www.googleapis.com/auth/drive.readonly",
                    "aud": _GOOGLE_TOKEN_URL,
                    "iat": now,
                    "exp": now + 300,
                }
            ).encode("utf-8")
        )
        signing_input = f"{header}.{claims}".encode("ascii")
        try:
            key = serialization.load_pem_private_key(private_key_pem.encode("utf-8"), password=None)
            if not isinstance(key, rsa.RSAPrivateKey):
                raise MeetingCaptureError("GMEET_INVALID_CREDENTIALS", "Service account key must be RSA.")
            sig = key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
        except MeetingCaptureError:
            raise
        except Exception as exc:
            raise MeetingCaptureError(
                "GMEET_INVALID_CREDENTIALS",
                "Could not parse Google service account private key.",
                http_status=400,
            ) from exc
        return f"{header}.{claims}.{_b64url(sig)}"

    def _get_access_token(self, http: httpx.Client) -> str:
        try:
            sa_info = json.loads(self._settings.gmeet_capture_service_account_json)
        except json.JSONDecodeError as exc:
            raise MeetingCaptureError(
                "GMEET_INVALID_CREDENTIALS",
                "GMEET_CAPTURE_SERVICE_ACCOUNT_JSON must be valid JSON.",
                http_status=400,
            ) from exc
        assertion = self._build_signed_assertion(sa_info)
        resp = http.post(
            _GOOGLE_TOKEN_URL,
            data={
                "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                "assertion": assertion,
            },
        )
        if resp.status_code == 429:
            raise MeetingCaptureError(
                "GMEET_RATE_LIMITED",
                "Google OAuth rate limit reached. Retry after backoff.",
                http_status=429,
                retryable=True,
            )
        if resp.status_code >= 400:
            raise MeetingCaptureError(
                "GMEET_AUTH_FAILED",
                "Could not authenticate with Google Drive API.",
                http_status=resp.status_code,
            )
        token = str(resp.json().get("access_token") or "")
        if not token:
            raise MeetingCaptureError("GMEET_AUTH_FAILED", "Google OAuth returned an empty token.")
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
                "Google Meet auto-capture is not configured on this server.",
                http_status=400,
            )
        folder_id = self._settings.gmeet_capture_folder_id.strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{4,128}", folder_id):
            raise MeetingCaptureError(
                "GMEET_INVALID_FOLDER_ID",
                "GMEET_CAPTURE_FOLDER_ID must contain only letters, digits, underscores, or hyphens.",
                http_status=400,
            )
        since_iso = since.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        owns = self._client is None
        http = self._client or httpx.Client(timeout=15.0)
        try:
            token = self._get_access_token(http)
            headers = {"Authorization": f"Bearer {token}"}
            query = f"'{folder_id}' in parents and trashed = false and modifiedTime >= '{since_iso}'"
            resp = http.get(
                f"{_DRIVE_API_BASE}/files",
                params={
                    "q": query,
                    "pageSize": max(1, min(limit, 30)),
                    "fields": "files(id,name,mimeType,modifiedTime)",
                },
                headers=headers,
            )
            if resp.status_code == 429:
                raise MeetingCaptureError(
                    "GMEET_RATE_LIMITED",
                    "Google Drive API rate limit reached.",
                    http_status=429,
                    retryable=True,
                )
            if resp.status_code >= 400:
                raise MeetingCaptureError(
                    "GMEET_FETCH_FAILED",
                    "Failed to list Google Meet transcript files in Drive.",
                    http_status=resp.status_code,
                    retryable=resp.status_code >= 500,
                )
            files = list(resp.json().get("files") or [])[: max(1, min(limit, 30))]
            results: list[CapturedMeetingDTO] = []
            for f in files:
                file_id = str(f.get("id") or "").strip()
                mime = str(f.get("mimeType") or "")
                name = str(f.get("name") or f"Google Meet {file_id[:8]}")
                if not file_id:
                    continue
                if mime == "application/vnd.google-apps.document":
                    dl_url = f"{_DRIVE_API_BASE}/files/{quote(file_id, safe='')}/export?mimeType=text/plain"
                    fmt = "txt"
                elif mime in ("text/plain", "text/vtt"):
                    dl_url = f"{_DRIVE_API_BASE}/files/{quote(file_id, safe='')}?alt=media"
                    fmt = "vtt" if mime == "text/vtt" or name.lower().endswith(".vtt") else "txt"
                else:
                    continue
                dl_resp = http.get(dl_url, headers=headers)
                if dl_resp.status_code == 429:
                    raise MeetingCaptureError(
                        "GMEET_RATE_LIMITED",
                        "Google Drive API rate limit reached while exporting transcript.",
                        http_status=429,
                        retryable=True,
                    )
                if dl_resp.status_code >= 400 or not dl_resp.text.strip():
                    continue
                m_date = None
                mod_raw = f.get("modifiedTime")
                if isinstance(mod_raw, str):
                    try:
                        m_date = datetime.fromisoformat(mod_raw.replace("Z", "+00:00"))
                    except ValueError:
                        m_date = None
                results.append(
                    CapturedMeetingDTO(
                        provider="google_meet",
                        external_meeting_id=file_id,
                        title=name[:280],
                        transcript_text=dl_resp.text,
                        transcript_format=fmt,
                        meeting_date=m_date,
                    )
                )
            return results
        except httpx.HTTPError as exc:
            raise MeetingCaptureError(
                "GMEET_NETWORK_ERROR",
                "Network error communicating with Google Drive API.",
                retryable=True,
            ) from exc
        finally:
            if owns:
                http.close()
