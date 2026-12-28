"""Multi-signal transparent Jira issue matcher (exact key + context + BM25).

Rules:
- Never matches across unauthorized projects.
- Semantic/lexical similarity NEVER overrides a contradictory exact issue key.
- Conflicting exact keys or close top candidates route to decision='ambiguous' (NEEDS_ISSUE).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from rank_bm25 import BM25Okapi

from app.integrations.jira.base import JiraIssueDTO
from app.services.jql_builder import extract_issue_keys_from_text

_WORD_RE = re.compile(r"[A-Za-z0-9_]{2,}")
_STOPWORDS = frozenset(
    {
        "the", "and", "for", "with", "that", "this", "from", "will", "have", "has", "was",
        "were", "are", "not", "but", "our", "you", "they", "them", "been", "into", "about",
        "today", "tomorrow", "still", "need", "needs", "said", "waiting", "fix", "update",
    }
)


def _tokenize(text: str) -> list[str]:
    return [t.lower() for t in _WORD_RE.findall(text) if t.lower() not in _STOPWORDS]


@dataclass(frozen=True)
class RankedCandidate:
    issue: JiraIssueDTO
    score: float
    rank: int
    signals: list[str] = field(default_factory=list)
    explanation: str = ""


@dataclass(frozen=True)
class MatchOutcome:
    decision: str  # match | ambiguous | none
    selected_issue_key: str | None
    candidates: list[RankedCandidate]
    signals: list[str]
    confidence_band: str  # high | medium | low | uncalibrated
    flags: list[str] = field(default_factory=list)


def match_issue_candidates(
    *,
    evidence_text: str,
    explicit_keys_in_evidence: list[str],
    meeting_keys: list[str],
    target_project_key: str,
    authorized_issues: list[JiraIssueDTO],
    semantic_scores: dict[str, float] | None = None,
    top_k: int = 5,
) -> MatchOutcome:
    """Rank authorized Jira issue snapshots transparently without inventing matches."""
    if not authorized_issues:
        return MatchOutcome(
            decision="none",
            selected_issue_key=None,
            candidates=[],
            signals=[],
            confidence_band="uncalibrated",
            flags=["issue_not_found"],
        )

    issue_map = {i.issue_key.upper(): i for i in authorized_issues}
    raw_ev_keys = explicit_keys_in_evidence or extract_issue_keys_from_text(evidence_text)
    ev_keys = list(dict.fromkeys(k.upper() for k in raw_ev_keys))
    mt_keys = list(dict.fromkeys(k.upper() for k in meeting_keys))

    # Multiple explicit keys inside one evidence passage must always require human disambiguation.
    if len(ev_keys) > 1:
        conflict_candidates: list[RankedCandidate] = []
        for idx, k in enumerate(ev_keys, start=1):
            iss = issue_map.get(k)
            if iss is not None:
                conflict_candidates.append(
                    RankedCandidate(
                        issue=iss,
                        score=1.0,
                        rank=idx,
                        signals=["exact_key_in_evidence", "conflicting_keys"],
                        explanation=f"Conflicting exact key {k} found in the same evidence excerpt.",
                    )
                )
        return MatchOutcome(
            decision="ambiguous",
            selected_issue_key=None,
            candidates=conflict_candidates[:top_k],
            signals=["conflicting_issue_keys"],
            confidence_band="low",
            flags=["conflicting_issue_keys"],
        )

    # Single explicit key in evidence is strongest — verify existence & never let BM25 override it!
    if len(ev_keys) == 1:
        key = ev_keys[0]
        matched = issue_map.get(key)
        if matched is None:
            return MatchOutcome(
                decision="none",
                selected_issue_key=None,
                candidates=[],
                signals=["exact_key_not_found_or_unauthorized"],
                confidence_band="low",
                flags=["issue_not_found"],
            )
        ranked = [
            RankedCandidate(
                issue=matched,
                score=100.0,
                rank=1,
                signals=["exact_key_in_evidence"],
                explanation=f"Exact authorized Jira key {key} appears verbatim in the evidence quote.",
            )
        ]
        # Include linked issues as low-priority informational context.
        for link_key in matched.linked_keys:
            linked_iss = issue_map.get(link_key.upper())
            if linked_iss is not None and len(ranked) < top_k:
                ranked.append(
                    RankedCandidate(
                        issue=linked_iss,
                        score=10.0,
                        rank=len(ranked) + 1,
                        signals=["linked_issue"],
                        explanation=f"Linked to {key}.",
                    )
                )
        return MatchOutcome(
            decision="match",
            selected_issue_key=matched.issue_key,
            candidates=ranked,
            signals=["exact_key_in_evidence"],
            confidence_band="high",
            flags=[],
        )

    # Otherwise combine BM25 lexical similarity + description token overlap (helps small
    # 1-3 ticket projects where BM25 IDF collapses to 0) + semantic + label/component + meeting key hints.
    corpus_token_lists = [
        _tokenize(f"{i.summary} {i.description} {' '.join(i.labels)} {' '.join(i.components)}")
        or [i.issue_key.lower()]
        for i in authorized_issues
    ]
    query_tokens = _tokenize(evidence_text)
    query_set = set(query_tokens)
    bm25_scores: list[float] = [0.0] * len(authorized_issues)
    if query_tokens:
        bm25 = BM25Okapi(corpus_token_lists)
        bm25_scores = [float(s) for s in bm25.get_scores(query_tokens)]

    max_bm25 = max(bm25_scores, default=0.0)
    scored: list[tuple[float, JiraIssueDTO, list[str], str]] = []
    ev_lower = evidence_text.lower()

    for idx, issue in enumerate(authorized_issues):
        score = 0.0
        signals: list[str] = []
        reasons: list[str] = []
        if issue.issue_key.upper() in mt_keys:
            score += 3.0
            signals.append("meeting_level_key_hint")
            reasons.append(f"{issue.issue_key} referenced elsewhere in this meeting")
        if issue.project_key.upper() == target_project_key.upper():
            score += 0.5
            signals.append("project_context")
        if max_bm25 > 0 and bm25_scores[idx] > 0:
            norm_bm25 = (bm25_scores[idx] / max_bm25) * 4.0
            score += norm_bm25
            signals.append("bm25_lexical_similarity")
            reasons.append("text overlap with summary/description")
        elif query_set:
            # Small-corpus fallback: surface partial description/summary matches at low confidence.
            doc_set = {tok for tok in corpus_token_lists[idx] if len(tok) >= 3}
            overlap = sorted(t for t in query_set & doc_set if len(t) >= 3)
            if overlap:
                overlap_ratio = len(overlap) / max(1, len({t for t in query_set if len(t) >= 3}))
                # Cap below 3.2 so pure overlap fallback routes as low-confidence candidate for human review.
                score += round(min(2.4, max(0.8, overlap_ratio * 2.4 + 0.15 * len(overlap))), 3)
                signals.append("description_overlap")
                reasons.append(f"description/summary match ({', '.join(overlap[:4])})")
        sem_sim = semantic_scores.get(issue.issue_key.upper(), 0.0) if semantic_scores else 0.0
        if sem_sim >= 0.35:
            score += sem_sim * 3.5
            signals.append("semantic_similarity")
            reasons.append(f"semantic similarity ({sem_sim:.2f})")
        label_hits = [lbl for lbl in issue.labels if lbl.lower() in ev_lower]
        if label_hits:
            score += 1.0
            signals.append("label_match")
            reasons.append(f"matching label(s): {', '.join(label_hits)}")
        comp_hits = [comp for comp in issue.components if comp.lower() in ev_lower]
        if comp_hits:
            score += 1.0
            signals.append("component_match")
            reasons.append(f"matching component(s): {', '.join(comp_hits)}")

        has_evidence_signal = (
            "bm25_lexical_similarity" in signals
            or "description_overlap" in signals
            or "semantic_similarity" in signals
            or "meeting_level_key_hint" in signals
            or bool(label_hits)
            or bool(comp_hits)
        )
        if score >= 1.0 and has_evidence_signal:
            scored.append((round(score, 3), issue, signals, "; ".join(reasons) or "project context"))

    scored.sort(key=lambda item: (-item[0], item[1].issue_key))
    if not scored:
        return MatchOutcome(
            decision="none",
            selected_issue_key=None,
            candidates=[],
            signals=[],
            confidence_band="uncalibrated",
            flags=["issue_not_found"],
        )

    candidates = [
        RankedCandidate(issue=iss, score=sc, rank=idx, signals=sigs, explanation=exp)
        for idx, (sc, iss, sigs, exp) in enumerate(scored[:top_k], start=1)
    ]

    top = candidates[0]
    second_score = candidates[1].score if len(candidates) > 1 else 0.0
    margin = top.score - second_score

    # Require clear top-1 lead to avoid silent wrong-ticket matching!
    if top.score >= 3.2 and (len(candidates) == 1 or margin >= 1.25):
        return MatchOutcome(
            decision="match",
            selected_issue_key=top.issue.issue_key,
            candidates=candidates,
            signals=top.signals,
            confidence_band="medium",
            flags=["low_match_signal"] if top.score < 4.5 else [],
        )

    return MatchOutcome(
        decision="ambiguous",
        selected_issue_key=None,
        candidates=candidates,
        signals=top.signals,
        confidence_band="low",
        flags=["low_match_signal"],
    )
