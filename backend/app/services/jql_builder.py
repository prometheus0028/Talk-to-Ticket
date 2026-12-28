"""Safe Jira key validation and parameterized JQL construction."""

from __future__ import annotations

import re
from collections.abc import Iterable

PROJECT_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,15}$")
ISSUE_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,15}-\d{1,8}$")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")


def validate_project_key(value: str) -> str:
    """Validate and normalize a Jira project key against a strict allowlist regex."""
    normalized = value.strip().upper()
    if not PROJECT_KEY_RE.match(normalized):
        raise ValueError(f"Invalid Jira project key format: {value!r}")
    return normalized


def validate_issue_key(value: str) -> str:
    """Validate and normalize a Jira issue key against a strict allowlist regex."""
    normalized = value.strip().upper()
    if not ISSUE_KEY_RE.match(normalized):
        raise ValueError(f"Invalid Jira issue key format: {value!r}")
    return normalized


_SPOKEN_NUMBERS: dict[str, str] = {
    "zero": "0",
    "one": "1",
    "two": "2",
    "three": "3",
    "four": "4",
    "five": "5",
    "six": "6",
    "seven": "7",
    "eight": "8",
    "nine": "9",
    "ten": "10",
    "eleven": "11",
    "twelve": "12",
    "thirteen": "13",
    "fourteen": "14",
    "fifteen": "15",
    "sixteen": "16",
    "seventeen": "17",
    "eighteen": "18",
    "nineteen": "19",
    "twenty": "20",
}
_SPOKEN_NUM_ALT = "|".join(sorted(_SPOKEN_NUMBERS.keys(), key=len, reverse=True))
_MULTIPLIERS = {2: "double", 3: "triple"}


def _project_key_spoken_pattern(project_key: str) -> re.Pattern[str]:
    """Match exact spoken variants of one authorized project key followed by an issue number."""
    pk = project_key.upper()
    # Build spaced/dotted/hyphenated letter spelling, e.g. TTT -> T[\s.\-]*T[\s.\-]*T
    spelled = r"[\s.\-]*".join(re.escape(ch) for ch in pk)
    variants = [spelled]
    # Support "triple T" for TTT, "double E" for EE, etc.
    if len(pk) in _MULTIPLIERS and len(set(pk)) == 1:
        variants.append(rf"{_MULTIPLIERS[len(pk)]}\s+{re.escape(pk[0])}")
    key_alt = "(?:" + "|".join(variants) + ")"
    sep = r"(?:\s*(?:-|–|—|\b(?:dash|hyphen|minus|ticket|issue|number|num)\b|#)\s*|\s+)"
    num_alt = rf"(?P<num>\d{{1,8}}|{_SPOKEN_NUM_ALT})"
    return re.compile(rf"(?<![A-Za-z0-9]){key_alt}{sep}{num_alt}(?![A-Za-z0-9])", re.I)


def normalize_spoken_issue_keys(text: str, project_keys: Iterable[str]) -> str:
    """Normalize spoken/ASR Jira issue keys (e.g. 'T T T 1', 'TTT dash one') -> 'TTT-1'.

    Strictly scoped to the provided authorized project keys so ordinary words and
    unrelated acronyms are never rewritten.
    """
    result = text
    for raw_pk in project_keys:
        try:
            pk = validate_project_key(raw_pk)
        except ValueError:
            continue
        pattern = _project_key_spoken_pattern(pk)

        def _replace(m: re.Match[str], _pk: str = pk) -> str:
            raw_num = m.group("num").lower()
            digits = _SPOKEN_NUMBERS.get(raw_num, raw_num)
            return f"{_pk}-{digits}"

        result = pattern.sub(_replace, result)
    return result


def extract_issue_keys_from_text(
    text: str,
    *,
    project_keys: Iterable[str] | None = None,
) -> list[str]:
    """Extract unique uppercase Jira issue keys preserving first-seen order.

    When project_keys are provided, spoken ASR variants (e.g. 'TTT 1', 'T T T dash one')
    for those authorized project keys are recognized as well.
    """
    source = normalize_spoken_issue_keys(text, project_keys) if project_keys else text
    seen: dict[str, None] = {}
    for match in re.finditer(r"\b([A-Z][A-Z0-9_]{1,15}-\d{1,8})\b", source.upper()):
        seen[match.group(1)] = None
    return list(seen.keys())


def escape_jql_literal(value: str) -> str:
    """Escape untrusted text for safe inclusion inside double-quoted JQL string literal."""
    cleaned = _CONTROL_CHARS_RE.sub(" ", value).strip()
    # Collapse excessive length and escape backslash then double quote.
    cleaned = cleaned[:120]
    cleaned = cleaned.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{cleaned}"'


def build_project_issue_search_jql(
    *,
    project_keys: Iterable[str],
    search_text: str | None = None,
    issue_keys: Iterable[str] | None = None,
) -> str:
    """Construct a strict, injection-safe JQL query restricted to authorized project keys."""
    valid_projects = [validate_project_key(k) for k in project_keys]
    if not valid_projects:
        raise ValueError("At least one authorized project key is required.")
    project_list = ", ".join(valid_projects)
    clauses = [f"project IN ({project_list})"]

    if issue_keys:
        valid_issues = [validate_issue_key(k) for k in issue_keys]
        if valid_issues:
            # Cross-check issue key project prefix is inside authorized projects.
            allowed_set = set(valid_projects)
            scoped = [k for k in valid_issues if k.split("-", 1)[0] in allowed_set]
            if not scoped:
                raise ValueError("Requested issue keys are outside authorized projects.")
            clauses.append(f"key IN ({', '.join(scoped)})")

    if search_text and search_text.strip():
        literal = escape_jql_literal(search_text)
        clauses.append(f"(summary ~ {literal} OR description ~ {literal})")

    return " AND ".join(clauses) + " ORDER BY updated DESC"
