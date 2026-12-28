"""Safe Atlassian Document Format (ADF v1) builder and Jira comment property generator."""

from __future__ import annotations

from typing import Any

from app.core.crypto import hash_canonical

_MAX_COMMENT_CHARS = 30_000


def build_adf_comment(
    *,
    kind: str,
    body_text: str,
    draft_id: str,
    revision_number: int,
    work_owner_label: str | None = None,
    evidence_ref_label: str | None = None,
) -> dict[str, Any]:
    """Construct strict ADF v1 JSON strictly from server-side revision text (no raw HTML/scripts)."""
    safe_body = body_text.strip()[:_MAX_COMMENT_CHARS]
    content: list[dict[str, Any]] = [
        {
            "type": "paragraph",
            "content": [
                {"type": "text", "text": f"[{kind.replace('_', ' ').upper()}] ", "marks": [{"type": "strong"}]},
                {"type": "text", "text": safe_body},
            ],
        }
    ]
    meta_parts: list[str] = []
    if work_owner_label:
        meta_parts.append(f"Work owner: {work_owner_label}")
    if evidence_ref_label:
        meta_parts.append(f"Source: {evidence_ref_label}")
    if meta_parts:
        content.append(
            {
                "type": "paragraph",
                "content": [
                    {"type": "text", "text": " · ".join(meta_parts), "marks": [{"type": "em"}]}
                ],
            }
        )
    content.append({"type": "rule"})
    content.append(
        {
            "type": "paragraph",
            "content": [
                {
                    "type": "text",
                    "text": f"Posted via Talk to Ticket · ref:{draft_id}:r{revision_number}",
                    "marks": [{"type": "em"}],
                }
            ],
        }
    )
    return {"type": "doc", "version": 1, "content": content}


def compute_revision_content_hash(
    *,
    jira_issue_key: str | None,
    body_text: str,
    adf_json: dict[str, Any],
) -> str:
    """Compute canonical SHA-256 hash binding approval to exact issue + content + ADF."""
    return hash_canonical(
        {
            "jira_issue_key": (jira_issue_key or "").upper(),
            "body_text": body_text,
            "adf_json": adf_json,
        }
    )


def build_jira_comment_properties(
    *,
    draft_id: str,
    revision_id: str,
    content_hash: str,
    idempotency_key: str,
) -> list[dict[str, Any]]:
    """Build machine-readable Jira comment property used during uncertain-post reconciliation."""
    return [
        {
            "key": "talk_to_ticket",
            "value": {
                "draft_id": draft_id,
                "revision_id": revision_id,
                "content_hash": content_hash,
                "idempotency_key": idempotency_key,
            },
        }
    ]
