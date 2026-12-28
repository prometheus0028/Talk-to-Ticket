"""Deterministic fail-closed evidence validator verifying LLM proposals against source turns."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from app.db.models import TranscriptTurn
from app.schemas.extraction import CandidateItemSchema
from app.services.jql_builder import extract_issue_keys_from_text
from app.services.llm_extractor import redact_secrets_for_llm
from app.services.transcript_parser import normalize_unicode

_TOKEN_RE = re.compile(r"[A-Za-z0-9_'-]+")
_NEGATION_RE = re.compile(r"\b(not|n't|never|cannot|can't|won't|didn't|no longer|blocked|failed|unable)\b", re.I)
_HEDGE_RE = re.compile(r"\b(maybe|probably|might|could|possibly|if |assuming|tentative|perhaps|unsure)\b", re.I)
_NUMERIC_DATE_RE = re.compile(r"\b\d{1,2}/\d{1,2}/\d{2,4}\b")
_RELATIVE_DATE_RE = re.compile(
    r"\b(today|tomorrow|next\s+(?:monday|tuesday|wednesday|thursday|friday|week|sprint)|end\s+of\s+(?:day|week)|eod|eow|soon)\b",
    re.I,
)
_PROMPT_INJECTION_RE = re.compile(
    r"(ignore\s+(?:all\s+)?previous\s+instructions|system\s+prompt|reveal\s+secrets?|post\s+to\s+jira\s+immediately|auto[\s-]?approve)",
    re.I,
)


@dataclass(frozen=True)
class ValidatedExtractedItem:
    kind: str
    source_text: str
    turn_id: str
    speaker_label: str | None
    source_ref_json: dict[str, Any]
    explicit_issue_keys: list[str]
    explicit_owner_mentions: list[str]
    explicit_due_date_text: str | None
    commitment_type: str
    uncertainty_flags: list[str] = field(default_factory=list)
    model_reasoning_summary: str = ""
    proposed_comment: str = ""
    evidence_valid: bool = True


def _is_deletion_only_subsequence(candidate: str, source: str) -> bool:
    """Return True iff every token in candidate appears in source in identical relative order."""
    cand_tokens = [t.lower() for t in _TOKEN_RE.findall(candidate)]
    src_tokens = [t.lower() for t in _TOKEN_RE.findall(source)]
    if not cand_tokens:
        return False
    src_idx = 0
    for tok in cand_tokens:
        while src_idx < len(src_tokens) and src_tokens[src_idx] != tok:
            src_idx += 1
        if src_idx == len(src_tokens):
            return False
        src_idx += 1
    return True


def _preserves_critical_qualifiers(candidate: str, source: str) -> bool:
    """Ensure deletion-only shortening did not strip negations or hedges present in the turn."""
    if _NEGATION_RE.search(source) and not _NEGATION_RE.search(candidate):
        return False
    if _HEDGE_RE.search(source) and not _HEDGE_RE.search(candidate):
        return False
    return True


def validate_candidate_item(
    candidate: CandidateItemSchema,
    turns_by_index: dict[int, TranscriptTurn],
    *,
    diarization_confirmed: bool = True,
    project_keys: list[str] | None = None,
) -> tuple[ValidatedExtractedItem | None, str | None]:
    """Deterministically validate one candidate against its exact source turn.

    Returns (validated_item, drop_reason). Never invents missing facts or paraphrases.
    """
    turn = turns_by_index.get(candidate.turn_index)
    if turn is None:
        return None, "turn_index_not_found"

    norm_source = normalize_unicode(turn.text).strip()
    norm_cand = normalize_unicode(candidate.source_text).strip()
    flags: list[str] = list(dict.fromkeys(candidate.uncertainty_flags))
    evidence_valid = True

    # Fail closed if quote is empty or not verbatim / deletion-only within this single turn.
    if norm_cand == norm_source or norm_cand in norm_source:
        verified_text = norm_cand
        if not _preserves_critical_qualifiers(verified_text, norm_source):
            # Restore full verbatim turn so negations/hedges can never be silently dropped.
            verified_text = norm_source
            flags.append("kind_uncertain")
    elif _is_deletion_only_subsequence(norm_cand, norm_source) and _preserves_critical_qualifiers(
        norm_cand, norm_source
    ):
        verified_text = norm_cand
    else:
        # Never accept hallucinated/paraphrased or cross-speaker merged text; flag & fall back to verbatim quote.
        verified_text = norm_source
        evidence_valid = False
        flags.append("evidence_not_mappable")

    # Never allow model to invent speaker attribution; source turn is authoritative.
    speaker_label = turn.speaker_label
    if not speaker_label or not diarization_confirmed:
        flags.append("speaker_unconfirmed")

    # Verify explicit issue keys actually appear inside the verified evidence text
    # (also recognizing spoken ASR forms like "TTT 1" / "T T T dash one" for authorized projects).
    actual_keys_in_evidence = extract_issue_keys_from_text(verified_text, project_keys=project_keys)
    if len(actual_keys_in_evidence) > 1:
        flags.append("conflicting_issue_keys")

    # Flag suspicious prompt-injection text inside meeting content.
    if _PROMPT_INJECTION_RE.search(norm_source):
        flags.append("prompt_injection_detected")

    # Flag date ambiguity (numeric MM/DD vs DD/MM or relative dates without timezone),
    # even when the extractor left explicit_due_date_text blank.
    due_text = candidate.explicit_due_date_text
    if due_text and due_text.lower() not in verified_text.lower():
        due_text = None  # Never retain hallucinated due date.
    if (due_text and (_NUMERIC_DATE_RE.search(due_text) or _RELATIVE_DATE_RE.search(due_text))) or (
        _NUMERIC_DATE_RE.search(verified_text)
    ):
        flags.append("deadline_ambiguous")

    # Preserve tense distinction ("started" is not "completed").
    if candidate.kind == "progress" and re.search(
        r"\b(started|working on|looking into|investigating)\b", verified_text, re.I
    ):
        if re.search(r"\b(completed|done|finished)\b", candidate.model_reasoning_summary, re.I):
            flags.append("kind_uncertain")

    # Validate explicit owner mentions appear verbatim in verified text.
    verified_mentions = [
        m for m in candidate.explicit_owner_mentions if m.strip() and m.strip().lower() in verified_text.lower()
    ]

    # Hedge language adds uncertainty flag.
    if _HEDGE_RE.search(verified_text):
        flags.append("kind_uncertain")

    # Flag source parse/low-confidence warnings carried by turn.
    if turn.confidence is not None and turn.confidence < 0.7:
        flags.append("transcription_low_confidence")

    source_ref: dict[str, Any] = {
        "turn_id": turn.id,
        "turn_index": turn.turn_index,
        "speaker_label": speaker_label,
        "start_time_label": turn.start_time_label,
        "end_time_label": turn.end_time_label,
        "start_offset": turn.start_offset,
        "end_offset": turn.end_offset,
        "page_number": turn.page_number,
        "section_heading": turn.section_heading,
        "table_ref": turn.table_ref,
    }

    return (
        ValidatedExtractedItem(
            kind=candidate.kind,
            source_text=verified_text,
            turn_id=turn.id,
            speaker_label=speaker_label,
            source_ref_json=source_ref,
            explicit_issue_keys=actual_keys_in_evidence,
            explicit_owner_mentions=verified_mentions,
            explicit_due_date_text=due_text,
            commitment_type=candidate.commitment_type,
            uncertainty_flags=list(dict.fromkeys(flags)),
            model_reasoning_summary=candidate.model_reasoning_summary[:500],
            proposed_comment=(
                redact_secrets_for_llm(candidate.proposed_comment.strip()[:2000])
                or redact_secrets_for_llm(verified_text)
            ),
            evidence_valid=evidence_valid,
        ),
        None,
    )
