"""Azure AI Speech Neural Text-to-Speech (TTS) REST adapter (zero heavy SDK required)."""

from __future__ import annotations

import html
import re

import httpx

from app.core.config import Settings

_SAFE_VOICE_RE = re.compile(r"^[a-z]{2,3}-[A-Z]{2}-[A-Za-z0-9]+Neural$")
_SAFE_REGION_RE = re.compile(r"^[a-z0-9-]{2,32}$")


class TtsError(RuntimeError):
    """Typed TTS synthesis error."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def build_ssml(text: str, *, voice: str) -> str:
    """Build strictly XML-escaped SSML payload (prevents SSML injection from transcript text)."""
    safe_voice = voice.strip() if _SAFE_VOICE_RE.match(voice.strip()) else "en-US-JennyNeural"
    lang = "-".join(safe_voice.split("-")[:2])
    escaped_text = html.escape(text.strip()[:4000], quote=True)
    return (
        f'<speak version="1.0" xml:lang="{lang}">'
        f'<voice xml:lang="{lang}" name="{safe_voice}">{escaped_text}</voice>'
        "</speak>"
    )


def synthesize_azure_tts_mp3(
    *,
    settings: Settings,
    text: str,
    voice: str | None = None,
    client: httpx.Client | None = None,
) -> bytes:
    """Synthesize MP3 audio bytes using Azure AI Speech Neural TTS REST API."""
    if not settings.is_azure_tts:
        raise TtsError(
            "TTS_NOT_CONFIGURED",
            "Azure AI Speech TTS is not configured on this server (falling back to browser speech).",
        )
    region = settings.azure_speech_region.strip().lower()
    if not _SAFE_REGION_RE.match(region):
        raise TtsError("TTS_INVALID_REGION", "Configured AZURE_SPEECH_REGION is invalid.")
    cleaned = text.strip()
    if not cleaned:
        raise TtsError("TTS_EMPTY_TEXT", "Text for speech playback cannot be empty.")

    endpoint = f"https://{region}.tts.speech.microsoft.com/cognitiveservices/v1"
    ssml = build_ssml(cleaned, voice=voice or settings.azure_speech_voice)
    headers = {
        "Ocp-Apim-Subscription-Key": settings.azure_speech_key.strip(),
        "Content-Type": "application/ssml+xml",
        "X-Microsoft-OutputFormat": "audio-24khz-48kbitrate-mono-mp3",
        "User-Agent": "talk-to-ticket",
    }

    owns = client is None
    http = client or httpx.Client(timeout=20.0)
    try:
        resp = http.post(endpoint, content=ssml.encode("utf-8"), headers=headers)
    except httpx.HTTPError as exc:
        raise TtsError("TTS_PROVIDER_ERROR", "Could not reach Azure AI Speech endpoint.") from exc
    finally:
        if owns:
            http.close()

    if resp.status_code >= 400:
        raise TtsError(
            "TTS_PROVIDER_REJECTED",
            f"Azure AI Speech rejected synthesis request (HTTP {resp.status_code}).",
        )
    return bytes(resp.content)
