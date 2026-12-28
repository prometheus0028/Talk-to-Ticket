"""Configurable Speech-to-Text adapter (Mock, free Groq Whisper OpenAI-compatible, OpenAI, Azure)."""

from __future__ import annotations

import io
from dataclasses import dataclass, field

from openai import AzureOpenAI, OpenAI

from app.core.config import Settings
from app.services.transcript_parser import ParsedTurn


class TranscriptionError(RuntimeError):
    """Typed STT provider error."""

    def __init__(self, code: str, message: str, next_action: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.next_action = next_action


@dataclass(frozen=True)
class TranscriptionResult:
    provider: str
    is_mock: bool
    normalized_text: str
    turns: list[ParsedTurn]
    language: str | None = None
    confidence_avg: float | None = None
    warnings: list[str] = field(default_factory=list)


def transcribe_audio_bytes(
    *,
    settings: Settings,
    filename: str,
    data: bytes,
) -> TranscriptionResult:
    """Transcribe audio bytes via configured provider (diarization always requires user confirmation)."""
    provider = settings.transcription_provider
    if provider == "unavailable":
        raise TranscriptionError(
            code="STT_UNAVAILABLE",
            message="Backend speech-to-text is not enabled in this environment.",
            next_action="Use Upload/Paste Transcript or browser live dictation (if supported).",
        )

    if provider == "mock":
        turns_raw = [
            ("Speaker 1", "00:00:03", "Let's check DEMO-101 invoice export timeout status."),
            ("Speaker 2", "00:00:11", "I will fix the API timeout query and update tests today."),
            ("Speaker 1", "00:00:19", "Great, we are still waiting on Rahul for staging credentials."),
        ]
        lines: list[str] = []
        turns: list[ParsedTurn] = []
        cursor = 0
        for idx, (speaker, ts, text) in enumerate(turns_raw):
            rendered = f"{speaker}: {text}"
            start_off = cursor
            end_off = cursor + len(rendered)
            lines.append(rendered)
            cursor = end_off + 1
            turns.append(
                ParsedTurn(
                    turn_index=idx,
                    speaker_label=speaker,
                    text=text,
                    start_time_label=ts,
                    start_offset=start_off,
                    end_offset=end_off,
                    confidence=0.82,
                )
            )
        return TranscriptionResult(
            provider="mock",
            is_mock=True,
            normalized_text="\n".join(lines),
            turns=turns,
            language="en",
            confidence_avg=0.82,
            warnings=["MOCK_TRANSCRIPTION", "speaker_unconfirmed"],
        )

    # Real OpenAI-compatible (e.g. Groq Whisper free tier), OpenAI, or Azure OpenAI.
    if not data:
        raise TranscriptionError(
            code="EMPTY_AUDIO",
            message="Uploaded audio file is empty.",
            next_action="Record or upload a valid non-empty audio file.",
        )
    max_stt_bytes = 25 * 1024 * 1024  # Standard Whisper API single-request limit
    if len(data) > max_stt_bytes:
        raise TranscriptionError(
            code="AUDIO_TOO_LARGE_FOR_STT",
            message="Audio file exceeds the 25 MB speech-to-text API limit.",
            next_action="Use browser live captions while recording, compress to MP3/M4A, or split the file.",
        )
    size_mb = len(data) / (1024 * 1024)
    request_timeout = max(60.0, min(300.0, size_mb * 15.0))
    if provider == "openai_compatible":
        if not settings.transcription_base_url or not settings.transcription_api_key:
            raise TranscriptionError(
                code="STT_NOT_CONFIGURED",
                message="Speech-to-text provider credentials are not configured on the server.",
            )
        client: OpenAI = OpenAI(
            base_url=settings.transcription_base_url,
            api_key=settings.transcription_api_key,
            timeout=request_timeout,
        )
        model = settings.transcription_model or "whisper-large-v3-turbo"
    elif provider == "openai":
        if not settings.transcription_api_key and not settings.openai_api_key:
            raise TranscriptionError(
                code="STT_NOT_CONFIGURED",
                message="Speech-to-text provider API key is not configured on the server.",
            )
        client = OpenAI(
            api_key=settings.transcription_api_key or settings.openai_api_key,
            timeout=request_timeout,
        )
        model = settings.transcription_model or "whisper-1"
    else:
        if not settings.azure_openai_endpoint or not settings.azure_openai_api_key:
            raise TranscriptionError(
                code="STT_NOT_CONFIGURED",
                message="Azure OpenAI transcription credentials are missing.",
            )
        client = AzureOpenAI(
            azure_endpoint=settings.azure_openai_endpoint,
            api_key=settings.azure_openai_api_key,
            api_version=settings.azure_openai_api_version,
            timeout=request_timeout,
        )
        model = (
            settings.azure_openai_transcription_deployment
            or settings.transcription_model
            or settings.azure_openai_deployment
        )

    buf = io.BytesIO(data)
    buf.name = filename
    try:
        response = client.audio.transcriptions.create(
            model=model,
            file=buf,
            response_format="verbose_json",
        )
    except Exception as exc:
        raise TranscriptionError(
            code="STT_PROVIDER_ERROR",
            message=f"Transcription provider failed ({type(exc).__name__}).",
            next_action="Retry or upload/paste a transcript manually.",
        ) from exc

    segments = getattr(response, "segments", None) or []
    full_text = str(getattr(response, "text", "") or "").strip()
    language = getattr(response, "language", None)
    turns = []
    lines = []
    cursor = 0
    if segments:
        for _idx, seg in enumerate(segments):
            seg_text = str(getattr(seg, "text", None) or (seg.get("text", "") if isinstance(seg, dict) else "")).strip()
            if not seg_text:
                continue
            start_s = float(getattr(seg, "start", 0.0) if not isinstance(seg, dict) else seg.get("start", 0.0))
            end_s = float(getattr(seg, "end", 0.0) if not isinstance(seg, dict) else seg.get("end", 0.0))
            rendered = f"Speaker 1: {seg_text}"
            start_off = cursor
            end_off = cursor + len(rendered)
            lines.append(rendered)
            cursor = end_off + 1
            turns.append(
                ParsedTurn(
                    turn_index=len(turns),
                    speaker_label="Speaker 1",
                    text=seg_text,
                    start_time_label=f"{int(start_s // 60):02d}:{int(start_s % 60):02d}",
                    end_time_label=f"{int(end_s // 60):02d}:{int(end_s % 60):02d}",
                    start_offset=start_off,
                    end_offset=end_off,
                )
            )
    elif full_text:
        turns.append(
            ParsedTurn(
                turn_index=0,
                speaker_label=None,
                text=full_text,
                start_offset=0,
                end_offset=len(full_text),
            )
        )
        lines.append(full_text)

    return TranscriptionResult(
        provider=provider,
        is_mock=False,
        normalized_text="\n".join(lines),
        turns=turns,
        language=str(language) if language else None,
        warnings=["speaker_unconfirmed"],
    )
