"""Deterministic work-owner identity resolver respecting strict separation of roles.

Resolution precedence ONLY for already-supported person mentions or explicit self-commitments:
1. Per-meeting confirmed meeting_speaker_maps
2. Unique exact directory/display-name match in tenant
3. Unique approved alias in speaker_aliases
4. Otherwise unresolved (None) — duplicate names/aliases ALWAYS remain ambiguous!
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import MeetingSpeakerMap, SpeakerAlias, TranscriptTurn, User

_NAME_PART = r"[A-Za-z][A-Za-z'.\-]{1,28}"
_INTRO_PATTERNS = (
    re.compile(rf"\bmy\s+name\s+is\s+({_NAME_PART}(?:\s+{_NAME_PART})?)\b", re.I),
    re.compile(
        rf"\b(?:hi|hello|hey)[,!]?\s+(?:this\s+is|i['’]?m|i\s+am)\s+({_NAME_PART}(?:\s+{_NAME_PART})?)\b",
        re.I,
    ),
    re.compile(rf"\bthis\s+is\s+({_NAME_PART}(?:\s+{_NAME_PART})?)\s+speaking\b", re.I),
)
_INTRO_NON_NAMES = frozenset(
    {
        "blocked", "done", "ready", "working", "updating", "here", "sorry", "going",
        "checking", "fixing", "taking", "still", "not", "very", "so", "just", "also",
        "good", "fine", "okay", "ok", "calling", "speaking", "sharing", "back", "late",
        "online", "offline", "testing", "running", "sending", "looking", "waiting",
        "the", "this", "that", "from", "with", "about", "today", "tomorrow", "yes", "no",
    }
)


def extract_spoken_self_name(text: str) -> str | None:
    """Extract an explicitly spoken self-introduction name (e.g. 'my name is Alex')."""
    for pat in _INTRO_PATTERNS:
        m = pat.search(text)
        if not m:
            continue
        raw = m.group(1).strip().strip(".,!?")
        parts = [p for p in raw.split() if p.lower() not in _INTRO_NON_NAMES]
        if parts:
            # Trim common trailing filler words ("my name is Alex and" -> "Alex")
            cleaned: list[str] = []
            for p in parts:
                if p.lower() in {"and", "i", "from", "at", "in", "on", "who", "here", "speaking"}:
                    break
                cleaned.append(p)
            if cleaned:
                return " ".join(cleaned[:2])
    return None


def _match_unique_user_by_spoken_name(
    db: Session,
    *,
    tenant_id: str,
    spoken_name: str,
) -> tuple[User | None, str]:
    """Match a spoken intro name to a single active workspace user without guessing on collisions."""
    norm = spoken_name.strip().lower()
    if not norm:
        return None, "empty"

    users = db.scalars(
        select(User).where(User.tenant_id == tenant_id, User.is_active.is_(True))
    ).all()

    # 1. Exact full display-name match (case-insensitive)
    exact = [u for u in users if u.display_name.strip().lower() == norm]
    if len(exact) == 1:
        return exact[0], "exact_name"
    if len(exact) > 1:
        return None, "ambiguous"

    # 2. Unique first-name match (e.g. "Alex" -> only if exactly 1 user has first name "Alex")
    first_token = norm.split()[0]
    first_matches = [u for u in users if u.display_name.strip().lower().split()[:1] == [first_token]]
    if len(first_matches) == 1:
        return first_matches[0], "unique_first_name"
    if len(first_matches) > 1:
        return None, "ambiguous"

    # 3. Unique approved alias match
    alias_rows = db.scalars(
        select(SpeakerAlias).where(
            SpeakerAlias.tenant_id == tenant_id,
            SpeakerAlias.alias_normalized == first_token,
            SpeakerAlias.approved.is_(True),
        )
    ).all()
    distinct_uids = {r.user_id for r in alias_rows}
    if len(distinct_uids) == 1:
        uid = next(iter(distinct_uids))
        matched = next((u for u in users if u.id == uid), None)
        if matched is not None:
            return matched, "unique_alias"
    if len(distinct_uids) > 1:
        return None, "ambiguous"

    return None, "not_found"


def suggest_speakers_from_introductions(
    db: Session,
    *,
    tenant_id: str,
    meeting_id: str,
    turns: list[TranscriptTurn],
) -> list[dict[str, str | None]]:
    """Auto-suggest unconfirmed MeetingSpeakerMap entries when a speaker introduces themselves.

    Safety invariants:
    - Never overwrites an already-confirmed human speaker mapping.
    - Never guesses when multiple workspace users share the spoken name/first name.
    - Leaves confirmed=False so the human confirms identity before extraction relies on it.
    """
    existing = {
        sm.speaker_label: sm
        for sm in db.scalars(
            select(MeetingSpeakerMap).where(MeetingSpeakerMap.meeting_id == meeting_id)
        ).all()
    }
    suggestions: list[dict[str, str | None]] = []
    seen_labels: set[str] = set()

    for t in turns:
        label = (t.speaker_label or "").strip()
        if not label or label in seen_labels:
            continue
        cur = existing.get(label)
        if cur is not None and cur.confirmed:
            seen_labels.add(label)
            continue
        spoken = extract_spoken_self_name(t.text)
        if not spoken:
            continue
        seen_labels.add(label)
        user, status_reason = _match_unique_user_by_spoken_name(
            db,
            tenant_id=tenant_id,
            spoken_name=spoken,
        )
        if user is None:
            suggestions.append(
                {"speaker_label": label, "spoken_name": spoken, "status": status_reason, "user_id": None}
            )
            continue
        if cur is None:
            db.add(
                MeetingSpeakerMap(
                    tenant_id=tenant_id,
                    meeting_id=meeting_id,
                    speaker_label=label,
                    resolved_user_id=user.id,
                    confirmed=False,
                )
            )
        else:
            cur.resolved_user_id = user.id
            cur.confirmed = False
        suggestions.append(
            {"speaker_label": label, "spoken_name": spoken, "status": status_reason, "user_id": user.id}
        )

    if suggestions:
        db.flush()
    return suggestions


@dataclass(frozen=True)
class OwnerResolutionResult:
    work_owner_user_id: str | None
    speaker_user_id: str | None
    reason: str
    flags: list[str] = field(default_factory=list)


def _resolve_mention_to_user(
    db: Session,
    *,
    tenant_id: str,
    mention: str,
    meeting_speaker_maps: dict[str, MeetingSpeakerMap],
) -> tuple[str | None, str, str | None]:
    """Resolve one supported person mention; returns (user_id, reason, flag)."""
    norm = mention.strip().lower()
    if not norm:
        return None, "Empty mention.", "owner_unresolved"

    # 1. Per-meeting confirmed speaker mapping (exact label case-insensitive).
    for label, sm in meeting_speaker_maps.items():
        if label.strip().lower() == norm and sm.confirmed and sm.resolved_user_id:
            return sm.resolved_user_id, f"Resolved via confirmed meeting speaker map ({label}).", None

    # 2. Unique exact display-name match within tenant.
    exact_users = db.scalars(
        select(User).where(User.tenant_id == tenant_id, User.is_active.is_(True))
    ).all()
    name_matches = [u for u in exact_users if u.display_name.strip().lower() == norm]
    if len(name_matches) == 1:
        return name_matches[0].id, f"Resolved via unique directory display name ({name_matches[0].display_name}).", None
    if len(name_matches) > 1:
        return None, f"Multiple users share display name '{mention}'.", "owner_ambiguous"

    # 3. Unique approved alias in speaker_aliases.
    alias_rows = db.scalars(
        select(SpeakerAlias).where(
            SpeakerAlias.tenant_id == tenant_id,
            SpeakerAlias.alias_normalized == norm,
            SpeakerAlias.approved.is_(True),
        )
    ).all()
    distinct_uids = {row.user_id for row in alias_rows}
    if len(distinct_uids) == 1:
        uid = next(iter(distinct_uids))
        return uid, f"Resolved via unique approved alias '{mention}'.", None
    if len(distinct_uids) > 1:
        return (
            None,
            f"Ambiguous alias '{mention}' matches {len(distinct_uids)} workspace users.",
            "owner_ambiguous",
        )

    return None, f"No unique directory user or approved alias found for '{mention}'.", "owner_unresolved"


def resolve_owner(
    db: Session,
    *,
    tenant_id: str,
    meeting_id: str,
    speaker_label: str | None,
    commitment_type: str,
    explicit_owner_mentions: list[str],
) -> OwnerResolutionResult:
    """Resolve work owner separately from speaker and Jira assignee."""
    sp_rows = db.scalars(
        select(MeetingSpeakerMap).where(MeetingSpeakerMap.meeting_id == meeting_id)
    ).all()
    sp_map = {r.speaker_label.strip().lower(): r for r in sp_rows}

    speaker_uid: str | None = None
    if speaker_label:
        uid, _reason, _flag = _resolve_mention_to_user(
            db,
            tenant_id=tenant_id,
            mention=speaker_label,
            meeting_speaker_maps=sp_map,
        )
        speaker_uid = uid

    if commitment_type == "self_commitment":
        if not speaker_label:
            return OwnerResolutionResult(
                work_owner_user_id=None,
                speaker_user_id=None,
                reason="First-person commitment detected, but speaker label is unknown.",
                flags=["owner_unresolved", "speaker_unconfirmed"],
            )
        uid, reason, flag = _resolve_mention_to_user(
            db,
            tenant_id=tenant_id,
            mention=speaker_label,
            meeting_speaker_maps=sp_map,
        )
        return OwnerResolutionResult(
            work_owner_user_id=uid,
            speaker_user_id=speaker_uid,
            reason=f"Explicit first-person commitment: {reason}",
            flags=[flag] if flag else [],
        )

    if commitment_type == "explicit_assignment" and explicit_owner_mentions:
        mention = explicit_owner_mentions[0]
        uid, reason, flag = _resolve_mention_to_user(
            db,
            tenant_id=tenant_id,
            mention=mention,
            meeting_speaker_maps=sp_map,
        )
        return OwnerResolutionResult(
            work_owner_user_id=uid,
            speaker_user_id=speaker_uid,
            reason=f"Explicit named assignment ('{mention}'): {reason}",
            flags=[flag] if flag else [],
        )

    if commitment_type == "dependency":
        return OwnerResolutionResult(
            work_owner_user_id=None,
            speaker_user_id=speaker_uid,
            reason="Dependency mention ('waiting on') is not work ownership.",
            flags=["owner_unresolved"],
        )

    if commitment_type == "reported_speech":
        return OwnerResolutionResult(
            work_owner_user_id=None,
            speaker_user_id=speaker_uid,
            reason="Reported speech ('said he/she fixed') requires confirmation before assigning owner.",
            flags=["owner_unresolved"],
        )

    if commitment_type == "group":
        return OwnerResolutionResult(
            work_owner_user_id=None,
            speaker_user_id=speaker_uid,
            reason="Group commitment ('we will') does not identify an individual work owner.",
            flags=["owner_unresolved"],
        )

    return OwnerResolutionResult(
        work_owner_user_id=None,
        speaker_user_id=speaker_uid,
        reason="No explicit ownership commitment detected; routed to human triage.",
        flags=["owner_unresolved"],
    )
