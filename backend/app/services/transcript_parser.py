"""Transcript normalization and speaker/timestamp turn splitting with exact char offsets."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

# Matches:
#   [00:12:34] Priya Nair: text
#   Priya Nair (00:12:34): text
#   Priya Nair: text
#   Speaker 1: text
_BRACKET_TIME_SPEAKER_RE = re.compile(
    r"^\[(?P<time>\d{1,2}:\d{2}(?::\d{2})?(?:\.\d{1,3})?)\]\s+(?P<speaker>[^:\n]{1,80}):\s*(?P<text>.+)$"
)
_PAREN_TIME_SPEAKER_RE = re.compile(
    r"^(?P<speaker>[^:(\n]{1,80})\s*\((?P<time>\d{1,2}:\d{2}(?::\d{2})?(?:\.\d{1,3})?)\)\s*:\s*(?P<text>.+)$"
)
_PLAIN_SPEAKER_RE = re.compile(r"^(?P<speaker>[A-Za-z][A-Za-z0-9 .'\-_/]{0,60}):\s+(?P<text>.+)$")
_VTT_CUE_RE = re.compile(
    r"^(?P<start>\d{2}:\d{2}(?::\d{2})?[.,]\d{3})\s*-->\s*(?P<end>\d{2}:\d{2}(?::\d{2})?[.,]\d{3})"
)


@dataclass(frozen=True)
class ParsedTurn:
    turn_index: int
    speaker_label: str | None
    text: str
    start_time_label: str | None = None
    end_time_label: str | None = None
    start_offset: int = 0
    end_offset: int = 0
    page_number: int | None = None
    section_heading: str | None = None
    table_ref: str | None = None
    confidence: float | None = None


@dataclass(frozen=True)
class ParsedTranscript:
    normalized_text: str
    turns: list[ParsedTurn]
    warnings: list[str]


def normalize_unicode(text: str) -> str:
    """Normalize line endings and Unicode to NFC so offsets remain deterministic."""
    unified = text.replace("\r\n", "\n").replace("\r", "\n")
    return unicodedata.normalize("NFC", unified)


def _strip_vtt_tags(line: str) -> str:
    return re.sub(r"</?[^>]+>", "", line).strip()


def parse_vtt_or_srt(raw_text: str) -> ParsedTranscript:
    """Parse WebVTT or SRT subtitle/transcript content preserving timestamps and offsets."""
    text = normalize_unicode(raw_text)
    lines = text.split("\n")
    turns: list[ParsedTurn] = []
    warnings: list[str] = []
    normalized_chunks: list[str] = []
    cursor = 0

    idx = 0
    while idx < len(lines):
        line = lines[idx].strip()
        if not line or line == "WEBVTT" or line.isdigit():
            idx += 1
            continue
        cue = _VTT_CUE_RE.match(line)
        if cue:
            start_t = cue.group("start").replace(",", ".")
            end_t = cue.group("end").replace(",", ".")
            idx += 1
            body_lines: list[str] = []
            while idx < len(lines) and lines[idx].strip():
                body_lines.append(_strip_vtt_tags(lines[idx]))
                idx += 1
            joined = " ".join(part for part in body_lines if part).strip()
            if not joined:
                continue
            speaker: str | None = None
            content = joined
            m_plain = _PLAIN_SPEAKER_RE.match(joined)
            if m_plain:
                speaker = m_plain.group("speaker").strip()
                content = m_plain.group("text").strip()
            rendered = f"{speaker}: {content}" if speaker else content
            start_offset = cursor
            end_offset = cursor + len(rendered)
            normalized_chunks.append(rendered)
            cursor = end_offset + 1
            turns.append(
                ParsedTurn(
                    turn_index=len(turns),
                    speaker_label=speaker,
                    text=content,
                    start_time_label=start_t,
                    end_time_label=end_t,
                    start_offset=start_offset,
                    end_offset=end_offset,
                )
            )
            continue
        idx += 1

    if not turns:
        warnings.append("no_vtt_cues_detected")
        return parse_plain_transcript(raw_text)
    if all(t.speaker_label is None for t in turns):
        warnings.append("no_speaker_labels")
    return ParsedTranscript(normalized_text="\n".join(normalized_chunks), turns=turns, warnings=warnings)


def parse_plain_transcript(raw_text: str) -> ParsedTranscript:
    """Parse pasted/TXT transcript into speaker turns with exact character offsets."""
    text = normalize_unicode(raw_text)
    warnings: list[str] = []
    if not text.strip():
        return ParsedTranscript(normalized_text="", turns=[], warnings=["empty_transcript"])

    turns: list[ParsedTurn] = []
    normalized_lines: list[str] = []
    cursor = 0
    speakers_seen: set[str] = set()

    for raw_line in text.split("\n"):
        line = raw_line.strip()
        if not line:
            continue
        speaker: str | None = None
        time_label: str | None = None
        content = line

        m_bracket = _BRACKET_TIME_SPEAKER_RE.match(line)
        m_paren = _PAREN_TIME_SPEAKER_RE.match(line) if not m_bracket else None
        m_plain = _PLAIN_SPEAKER_RE.match(line) if not (m_bracket or m_paren) else None

        if m_bracket:
            speaker = m_bracket.group("speaker").strip()
            time_label = m_bracket.group("time").strip()
            content = m_bracket.group("text").strip()
        elif m_paren:
            speaker = m_paren.group("speaker").strip()
            time_label = m_paren.group("time").strip()
            content = m_paren.group("text").strip()
        elif m_plain:
            candidate_speaker = m_plain.group("speaker").strip()
            # Avoid misclassifying generic header keys like "Date:" or "Note:" as speaker turns.
            if candidate_speaker.lower() not in {"date", "agenda", "attendees", "note", "notes", "subject", "title"}:
                speaker = candidate_speaker
                content = m_plain.group("text").strip()

        if not content:
            continue
        if speaker:
            speakers_seen.add(speaker)
        rendered = f"{speaker}: {content}" if speaker else content
        start_offset = cursor
        end_offset = cursor + len(rendered)
        normalized_lines.append(rendered)
        cursor = end_offset + 1
        turns.append(
            ParsedTurn(
                turn_index=len(turns),
                speaker_label=speaker,
                text=content,
                start_time_label=time_label,
                start_offset=start_offset,
                end_offset=end_offset,
            )
        )

    if not speakers_seen:
        warnings.append("no_speaker_labels")
    elif any(t.speaker_label is None for t in turns):
        warnings.append("partial_speaker_labels")
    return ParsedTranscript(normalized_text="\n".join(normalized_lines), turns=turns, warnings=warnings)
