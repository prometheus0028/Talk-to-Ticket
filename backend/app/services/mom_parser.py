"""Safe Minutes of Meeting (MoM) parser for DOCX, text PDF, and plain text/subtitle files."""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from typing import Any

import charset_normalizer
import pdfplumber
from docx import Document
from pypdf import PdfReader

from app.services.jql_builder import extract_issue_keys_from_text
from app.services.ocr_service import extract_text_from_scanned_pdf
from app.services.transcript_parser import (
    ParsedTurn,
    normalize_unicode,
    parse_plain_transcript,
    parse_vtt_or_srt,
)

_SCANNED_CHARS_PER_PAGE_THRESHOLD = 15

_SECTION_HEADING_KEYWORDS = (
    "agenda",
    "attendees",
    "participants",
    "decision",
    "action item",
    "next step",
    "blocker",
    "risk",
    "follow-up",
    "follow up",
    "progress",
    "status",
    "summary",
)


@dataclass(frozen=True)
class ParsedDocument:
    normalized_text: str
    turns: list[ParsedTurn]
    sections: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    page_count: int | None = None
    attendees_detected: list[str] = field(default_factory=list)
    jira_keys_detected: list[str] = field(default_factory=list)


def _decode_text_bytes(data: bytes) -> str:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        best = charset_normalizer.from_bytes(data).best()
        if best is not None:
            return str(best)
        return data.decode("latin-1", errors="replace")


def _detect_section_heading(text: str) -> str | None:
    stripped = text.strip().rstrip(":")
    if not stripped or len(stripped) > 80:
        return None
    lower = stripped.lower()
    if any(kw in lower for kw in _SECTION_HEADING_KEYWORDS):
        return stripped
    return None


def _parse_docx(data: bytes) -> ParsedDocument:
    doc = Document(io.BytesIO(data))
    turns: list[ParsedTurn] = []
    sections: list[dict[str, Any]] = []
    rendered_lines: list[str] = []
    warnings: list[str] = []
    attendees: list[str] = []
    cursor = 0
    current_heading: str | None = None

    for p_idx, para in enumerate(doc.paragraphs, start=1):
        text = normalize_unicode(para.text).strip()
        if not text:
            continue
        style_name = (para.style.name if para.style else "") or ""
        is_heading = style_name.lower().startswith("heading") or bool(_detect_section_heading(text) and len(text) < 60)
        if is_heading:
            current_heading = text.rstrip(":")
            sections.append({"heading": current_heading, "type": "heading", "paragraph": p_idx})
            continue
        if current_heading and "attendee" in current_heading.lower():
            attendees.extend([a.strip() for a in re.split(r"[,;]", text) if a.strip()])
        start_offset = cursor
        end_offset = cursor + len(text)
        rendered_lines.append(text)
        cursor = end_offset + 1
        turns.append(
            ParsedTurn(
                turn_index=len(turns),
                speaker_label=None,
                text=text,
                start_offset=start_offset,
                end_offset=end_offset,
                section_heading=current_heading,
                table_ref=f"para:{p_idx}",
            )
        )

    for t_idx, table in enumerate(doc.tables, start=1):
        headers = [normalize_unicode(c.text).strip() for c in table.rows[0].cells] if table.rows else []
        sections.append({"heading": current_heading or f"Table {t_idx}", "type": "table", "headers": headers})
        for r_idx, row in enumerate(table.rows[1:] if len(table.rows) > 1 else table.rows, start=1):
            cells = [normalize_unicode(c.text).strip() for c in row.cells]
            if not any(cells):
                continue
            if headers and len(headers) == len(cells) and len(table.rows) > 1:
                row_text = " | ".join(f"{h}: {v}" for h, v in zip(headers, cells, strict=False) if v)
            else:
                row_text = " | ".join(c for c in cells if c)
            start_offset = cursor
            end_offset = cursor + len(row_text)
            rendered_lines.append(row_text)
            cursor = end_offset + 1
            turns.append(
                ParsedTurn(
                    turn_index=len(turns),
                    speaker_label=None,
                    text=row_text,
                    start_offset=start_offset,
                    end_offset=end_offset,
                    section_heading=current_heading or f"Table {t_idx}",
                    table_ref=f"table:{t_idx}:row:{r_idx}",
                )
            )

    full_text = "\n".join(rendered_lines)
    if not full_text.strip():
        warnings.append("empty_document")
    return ParsedDocument(
        normalized_text=full_text,
        turns=turns,
        sections=sections,
        warnings=warnings,
        attendees_detected=list(dict.fromkeys(attendees)),
        jira_keys_detected=extract_issue_keys_from_text(full_text),
    )


def _parse_pdf(data: bytes, *, ocr_enabled: bool) -> ParsedDocument:
    reader = PdfReader(io.BytesIO(data))
    page_count = len(reader.pages)
    turns: list[ParsedTurn] = []
    sections: list[dict[str, Any]] = []
    rendered_lines: list[str] = []
    warnings: list[str] = []
    cursor = 0
    total_chars = 0
    has_images = False
    current_heading: str | None = None

    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for p_num, page in enumerate(pdf.pages, start=1):
            if page.images:
                has_images = True
            raw_page_text = normalize_unicode(page.extract_text() or "")
            total_chars += len(raw_page_text.strip())
            for line_idx, raw_line in enumerate(raw_page_text.split("\n"), start=1):
                line = raw_line.strip()
                if not line:
                    continue
                maybe_heading = _detect_section_heading(line)
                if maybe_heading and line.endswith(":"):
                    current_heading = maybe_heading
                    sections.append({"heading": current_heading, "type": "heading", "page": p_num})
                    continue
                start_offset = cursor
                end_offset = cursor + len(line)
                rendered_lines.append(line)
                cursor = end_offset + 1
                turns.append(
                    ParsedTurn(
                        turn_index=len(turns),
                        speaker_label=None,
                        text=line,
                        start_offset=start_offset,
                        end_offset=end_offset,
                        page_number=p_num,
                        section_heading=current_heading,
                        table_ref=f"page:{p_num}:line:{line_idx}",
                    )
                )
            for t_idx, table in enumerate(page.extract_tables() or [], start=1):
                for r_idx, row in enumerate(table, start=1):
                    cells = [normalize_unicode(c or "").strip() for c in row]
                    if not any(cells):
                        continue
                    row_text = " | ".join(c for c in cells if c)
                    start_offset = cursor
                    end_offset = cursor + len(row_text)
                    rendered_lines.append(row_text)
                    cursor = end_offset + 1
                    turns.append(
                        ParsedTurn(
                            turn_index=len(turns),
                            speaker_label=None,
                            text=row_text,
                            start_offset=start_offset,
                            end_offset=end_offset,
                            page_number=p_num,
                            section_heading=current_heading or f"Page {p_num} Table {t_idx}",
                            table_ref=f"page:{p_num}:table:{t_idx}:row:{r_idx}",
                        )
                    )

    avg_chars = total_chars / max(1, page_count)
    if avg_chars < _SCANNED_CHARS_PER_PAGE_THRESHOLD:
        if has_images or total_chars == 0:
            if ocr_enabled:
                ocr_result = extract_text_from_scanned_pdf(data, max_pages=min(page_count, 50))
                if ocr_result.engine == "none":
                    warnings.append("OCR_ENGINE_UNAVAILABLE")
                    warnings.append("SCANNED_PDF_OCR_REQUIRED")
                else:
                    ocr_turns: list[ParsedTurn] = []
                    ocr_lines: list[str] = []
                    ocr_cursor = 0
                    for p_num, page_txt in enumerate(ocr_result.page_texts, start=1):
                        for line_idx, raw_line in enumerate(normalize_unicode(page_txt).split("\n"), start=1):
                            line = raw_line.strip()
                            if not line:
                                continue
                            start_offset = ocr_cursor
                            end_offset = ocr_cursor + len(line)
                            ocr_lines.append(line)
                            ocr_cursor = end_offset + 1
                            ocr_turns.append(
                                ParsedTurn(
                                    turn_index=len(ocr_turns),
                                    speaker_label=None,
                                    text=line,
                                    start_offset=start_offset,
                                    end_offset=end_offset,
                                    page_number=p_num,
                                    section_heading=f"OCR Page {p_num}",
                                    table_ref=f"page:{p_num}:ocr:{line_idx}",
                                )
                            )
                    if ocr_turns:
                        turns = ocr_turns
                        rendered_lines = ocr_lines
                        warnings.append("SCANNED_PDF_OCR_APPLIED")
                    else:
                        warnings.append("SCANNED_PDF_NO_TEXT_AFTER_OCR")
                    warnings.extend(ocr_result.warnings)
            else:
                warnings.append("SCANNED_PDF_NO_OCR")
        else:
            warnings.append("low_text_density")

    full_text = "\n".join(rendered_lines)
    return ParsedDocument(
        normalized_text=full_text,
        turns=turns,
        sections=sections,
        warnings=warnings,
        page_count=page_count,
        jira_keys_detected=extract_issue_keys_from_text(full_text),
    )


def parse_document_bytes(
    *,
    extension: str,
    data: bytes,
    ocr_enabled: bool = False,
) -> ParsedDocument:
    """Dispatch safe document parser according to validated extension."""
    ext = extension.lower()
    if ext == ".docx":
        return _parse_docx(data)
    if ext == ".pdf":
        return _parse_pdf(data, ocr_enabled=ocr_enabled)
    raw_text = _decode_text_bytes(data)
    if ext in (".vtt", ".srt"):
        parsed = parse_vtt_or_srt(raw_text)
    else:
        parsed = parse_plain_transcript(raw_text)
    sections = []
    for turn in parsed.turns:
        heading = _detect_section_heading(turn.text)
        if heading:
            sections.append({"heading": heading, "type": "detected"})
    return ParsedDocument(
        normalized_text=parsed.normalized_text,
        turns=parsed.turns,
        sections=sections,
        warnings=list(parsed.warnings),
        jira_keys_detected=extract_issue_keys_from_text(parsed.normalized_text),
    )
