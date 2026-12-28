"""End-to-end processing run orchestrator (Extract -> Validate -> Match -> Resolve -> Draft)."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.jira import build_adapter_for_connection
from app.core.config import Settings
from app.core.crypto import sha256_hex
from app.db.models import (
    Draft,
    DraftRevision,
    DraftState,
    ExtractedItem,
    IssueCandidate,
    JiraConnection,
    JiraIssueSnapshot,
    Meeting,
    ProcessingRun,
    RunState,
    Tenant,
    Transcript,
    TranscriptTurn,
    User,
    assert_run_transition,
)
from app.integrations.jira.base import JiraAdapterError, JiraIssueDTO
from app.integrations.jira.mock_adapter import get_shared_mock_adapter
from app.services.adf_builder import build_adf_comment, compute_revision_content_hash
from app.services.audit_service import record_audit_event
from app.services.embeddings import compute_semantic_scores, embed_texts
from app.services.evidence_validator import validate_candidate_item
from app.services.jira_matcher import match_issue_candidates
from app.services.jql_builder import extract_issue_keys_from_text
from app.services.llm_extractor import ExtractionError, extract_candidates
from app.services.owner_resolver import resolve_owner, suggest_speakers_from_introductions
from app.services.reviewer_policy import select_reviewer

_SAFETY_BLOCKING_FLAGS = frozenset(
    {
        "evidence_not_mappable",
        "conflicting_issue_keys",
        "issue_not_found",
        "reviewer_unresolved",
        "prompt_injection_detected",
    }
)


def _format_source_ref(ref: dict[str, object]) -> str:
    parts: list[str] = []
    if ref.get("speaker_label"):
        parts.append(str(ref["speaker_label"]))
    if ref.get("start_time_label"):
        parts.append(f"@{ref['start_time_label']}")
    if ref.get("page_number"):
        parts.append(f"p.{ref['page_number']}")
    if ref.get("table_ref"):
        parts.append(str(ref["table_ref"]))
    return " ".join(parts) or "source excerpt"


def _transition_run(db: Session, run: ProcessingRun, next_state: str, step: str) -> None:
    assert_run_transition(run.state, next_state)
    run.state = next_state
    run.current_step = step
    db.flush()


def _fetch_authorized_jira_issues(
    db: Session,
    *,
    meeting: Meeting,
    authorized_project_keys: set[str],
    settings: Settings,
) -> list[JiraIssueDTO]:
    scoped = sorted(authorized_project_keys)
    if not scoped:
        return []
    conn: JiraConnection | None = None
    if meeting.connection_id:
        candidate = db.get(JiraConnection, meeting.connection_id)
        if candidate is not None and candidate.tenant_id == meeting.tenant_id and (
            candidate.mode != "oauth_3lo"
            or candidate.scope == "workspace"
            or candidate.user_id == meeting.created_by_user_id
        ):
            conn = candidate
    if conn is None:
        conns = db.scalars(
            select(JiraConnection)
            .where(JiraConnection.tenant_id == meeting.tenant_id, JiraConnection.state == "CONNECTED")
            .order_by(JiraConnection.created_at.desc())
        ).all()
        conn = next(
            (
                c
                for c in conns
                if c.mode != "oauth_3lo"
                or c.scope == "workspace"
                or c.user_id == meeting.created_by_user_id
            ),
            None,
        )
    if conn is not None:
        adapter = build_adapter_for_connection(db, conn, settings)
    elif settings.is_mock_jira:
        adapter = get_shared_mock_adapter()
    else:
        return []
    try:
        issues = adapter.search_issues(scoped, max_results=100)
    except JiraAdapterError:
        return []

    # Cache minimal authorized issue snapshots.
    now = datetime.now(UTC)
    for iss in issues:
        snap = db.scalar(
            select(JiraIssueSnapshot).where(
                JiraIssueSnapshot.tenant_id == meeting.tenant_id,
                JiraIssueSnapshot.project_key == iss.project_key,
                JiraIssueSnapshot.issue_key == iss.issue_key,
            )
        )
        if snap is None:
            snap = JiraIssueSnapshot(
                tenant_id=meeting.tenant_id,
                project_key=iss.project_key,
                issue_key=iss.issue_key,
                summary=iss.summary,
                description=iss.description[:2000],
                status_name=iss.status_name,
                assignee_account_id=iss.assignee_account_id,
                assignee_display_name=iss.assignee_display_name,
                reporter_display_name=iss.reporter_display_name,
                labels=list(iss.labels),
                components=list(iss.components),
                linked_keys=list(iss.linked_keys),
                browse_url=iss.browse_url,
                fetched_at=now,
            )
            db.add(snap)
        else:
            snap.summary = iss.summary
            snap.description = iss.description[:2000]
            snap.status_name = iss.status_name
            snap.assignee_account_id = iss.assignee_account_id
            snap.assignee_display_name = iss.assignee_display_name
            snap.fetched_at = now
    db.flush()
    return issues


def execute_processing_run(
    db: Session,
    *,
    run: ProcessingRun,
    meeting: Meeting,
    authorized_project_keys: set[str],
    settings: Settings,
    actor_user_id: str | None = None,
) -> ProcessingRun:
    """Execute one deterministic processing run and produce evidence-backed drafts."""
    tenant = db.get(Tenant, meeting.tenant_id)
    if tenant is None:
        run.state = RunState.FAILED.value
        run.error_code = "TENANT_NOT_FOUND"
        db.commit()
        return run

    transcript = db.scalar(select(Transcript).where(Transcript.meeting_id == meeting.id))
    if transcript is None or not transcript.normalized_text.strip():
        run.state = RunState.NEEDS_INPUT.value
        run.error_code = "EMPTY_TRANSCRIPT"
        run.error_message = "Add or parse a MoM/transcript before running extraction."
        db.commit()
        return run

    turns = list(
        db.scalars(
            select(TranscriptTurn)
            .where(TranscriptTurn.transcript_id == transcript.id)
            .order_by(TranscriptTurn.turn_index.asc())
        ).all()
    )
    if not turns:
        run.state = RunState.NEEDS_INPUT.value
        run.error_code = "NO_TRANSCRIPT_TURNS"
        run.error_message = "No readable turns were found in the meeting content."
        db.commit()
        return run

    run.started_at = datetime.now(UTC)
    # Suggest speaker identity mappings from self-introductions (e.g. "my name is Alex")
    # without overriding confirmed human selections or guessing on ambiguous names.
    suggest_speakers_from_introductions(
        db,
        tenant_id=meeting.tenant_id,
        meeting_id=meeting.id,
        turns=turns,
    )
    if run.state == RunState.QUEUED.value:
        _transition_run(db, run, RunState.PARSING.value, "PARSE")
    _transition_run(db, run, RunState.EXTRACTING.value, "EXTRACT")
    record_audit_event(
        db,
        tenant_id=meeting.tenant_id,
        actor_user_id=actor_user_id,
        actor_type="user" if actor_user_id else "system_worker",
        action="RUN_STARTED",
        entity_type="processing_run",
        entity_id=run.id,
        project_key=meeting.project_key,
        metadata={"llm_provider": settings.llm_provider},
    )

    try:
        tz = ZoneInfo(meeting.timezone or "UTC")
    except ZoneInfoNotFoundError:
        tz = ZoneInfo("UTC")
    base_dt = meeting.meeting_date or meeting.created_at or datetime.now(UTC)
    if base_dt.tzinfo is None:
        base_dt = base_dt.replace(tzinfo=UTC)
    ref_date = base_dt.astimezone(tz).date()

    try:
        batch = extract_candidates(
            settings=settings,
            turns=turns,
            jira_project_key=meeting.project_key,
            reference_date=ref_date,
        )
    except ExtractionError as exc:
        run.state = RunState.FAILED.value
        run.error_code = exc.code
        run.error_message = exc.message
        db.commit()
        return run

    turns_by_idx = {t.turn_index: t for t in turns}
    warnings = list(batch.warnings)
    meeting_keys = extract_issue_keys_from_text(
        transcript.normalized_text,
        project_keys=[meeting.project_key],
    )

    validated_items = []
    for cand in batch.items:
        v_item, drop_reason = validate_candidate_item(
            cand,
            turns_by_idx,
            diarization_confirmed=transcript.diarization_confirmed,
            project_keys=[meeting.project_key],
        )
        if v_item is None:
            record_audit_event(
                db,
                tenant_id=meeting.tenant_id,
                actor_user_id=actor_user_id,
                actor_type="system_worker",
                action="ITEM_DROPPED",
                entity_type="processing_run",
                entity_id=run.id,
                project_key=meeting.project_key,
                metadata={"reason": drop_reason or "validation_failed"},
            )
            continue
        validated_items.append(v_item)

    _transition_run(db, run, RunState.MATCHING.value, "MATCH")
    authorized_issues = _fetch_authorized_jira_issues(
        db,
        meeting=meeting,
        authorized_project_keys=authorized_project_keys,
        settings=settings,
    )

    _transition_run(db, run, RunState.RESOLVING.value, "RESOLVE")
    # Pre-embed authorized Jira issues once per run when an embeddings provider is enabled.
    issue_vectors: list[list[float]] | None = None
    if settings.embeddings_provider != "none" and authorized_issues:
        issue_docs = [
            f"{i.summary} {i.description[:500]} {' '.join(i.labels)} {' '.join(i.components)}"
            for i in authorized_issues
        ]
        issue_vectors = embed_texts(settings, issue_docs)
    persisted_drafts = 0

    for v_item in validated_items:
        sem_scores = (
            compute_semantic_scores(
                settings,
                query_text=v_item.source_text,
                issues=authorized_issues,
                issue_vectors=issue_vectors,
            )
            if issue_vectors is not None and not v_item.explicit_issue_keys
            else None
        )
        match = match_issue_candidates(
            evidence_text=v_item.source_text,
            explicit_keys_in_evidence=v_item.explicit_issue_keys,
            meeting_keys=meeting_keys,
            target_project_key=meeting.project_key,
            authorized_issues=authorized_issues,
            semantic_scores=sem_scores,
        )
        owner = resolve_owner(
            db,
            tenant_id=meeting.tenant_id,
            meeting_id=meeting.id,
            speaker_label=v_item.speaker_label,
            commitment_type=v_item.commitment_type,
            explicit_owner_mentions=v_item.explicit_owner_mentions,
        )

        selected_issue = next(
            (c.issue for c in match.candidates if c.issue.issue_key == match.selected_issue_key),
            None,
        )
        reviewer = select_reviewer(
            db,
            tenant=tenant,
            project_key=selected_issue.project_key if selected_issue else meeting.project_key,
            designated_reviewer_id=meeting.designated_reviewer_id,
            work_owner_user_id=owner.work_owner_user_id,
            jira_assignee_account_id=selected_issue.assignee_account_id if selected_issue else None,
        )

        all_flags = list(dict.fromkeys([*v_item.uncertainty_flags, *match.flags, *owner.flags, *reviewer.flags]))
        blocking_flags = [f for f in all_flags if f in _SAFETY_BLOCKING_FLAGS]

        # Promote unambiguous ISO date resolved by LLM (e.g. "2026-12-22") into explicit_due_date_text.
        resolved_due_text = v_item.explicit_due_date_text
        if v_item.proposed_comment:
            m_iso = re.search(r"\b(\d{4}-\d{2}-\d{2})\b", v_item.proposed_comment)
            if m_iso:
                resolved_due_text = m_iso.group(1)

        ext_item = ExtractedItem(
            tenant_id=meeting.tenant_id,
            meeting_id=meeting.id,
            run_id=run.id,
            turn_id=v_item.turn_id,
            kind=v_item.kind,
            source_text=v_item.source_text,
            speaker_label=v_item.speaker_label,
            speaker_user_id=owner.speaker_user_id,
            source_ref_json=v_item.source_ref_json,
            explicit_issue_keys=v_item.explicit_issue_keys,
            explicit_owner_mentions=v_item.explicit_owner_mentions,
            explicit_due_date_text=resolved_due_text,
            commitment_type=v_item.commitment_type,
            uncertainty_flags=all_flags,
            model_reasoning_summary=v_item.model_reasoning_summary,
            evidence_valid=v_item.evidence_valid,
            selected_issue_key=match.selected_issue_key,
            match_decision=match.decision,
            confidence_band=match.confidence_band,
            resolved_owner_user_id=owner.work_owner_user_id,
            owner_resolution_reason=owner.reason,
        )
        db.add(ext_item)
        db.flush()

        for ranked_cand in match.candidates:
            db.add(
                IssueCandidate(
                    tenant_id=meeting.tenant_id,
                    item_id=ext_item.id,
                    issue_key=ranked_cand.issue.issue_key,
                    project_key=ranked_cand.issue.project_key,
                    summary=ranked_cand.issue.summary,
                    status_name=ranked_cand.issue.status_name,
                    assignee_display_name=ranked_cand.issue.assignee_display_name,
                    score=ranked_cand.score,
                    rank=ranked_cand.rank,
                    signals=ranked_cand.signals,
                    explanation=ranked_cand.explanation,
                )
            )

        # Drafts are created for every validated candidate item; ambiguous/unmatched go to NEEDS_ISSUE.
        draft_status = (
            DraftState.PENDING_REVIEW.value
            if match.decision == "match" and match.selected_issue_key
            else DraftState.NEEDS_ISSUE.value
        )
        owner_display: str | None = None
        if owner.work_owner_user_id:
            owner_user = db.get(User, owner.work_owner_user_id)
            owner_display = owner_user.display_name if owner_user else None

        statement_fp = sha256_hex(f"{v_item.kind}:{v_item.source_text.strip().lower()}")
        # Prevent duplicate drafts for the same meeting + issue + statement across re-runs.
        existing_draft = db.scalar(
            select(Draft).where(
                Draft.tenant_id == meeting.tenant_id,
                Draft.meeting_id == meeting.id,
                Draft.jira_issue_key == match.selected_issue_key,
                Draft.statement_fingerprint == statement_fp,
                Draft.status.not_in([DraftState.REJECTED.value, DraftState.CONTENT_PURGED.value]),
            )
        )
        if existing_draft is not None:
            # Remove the redundant ExtractedItem added above so evidence list stays deduplicated too.
            db.delete(ext_item)
            db.flush()
            continue

        draft = Draft(
            tenant_id=meeting.tenant_id,
            meeting_id=meeting.id,
            item_id=ext_item.id,
            project_key=selected_issue.project_key if selected_issue else meeting.project_key,
            jira_issue_key=match.selected_issue_key,
            work_owner_user_id=owner.work_owner_user_id,
            work_owner_reason=owner.reason,
            jira_assignee_display_name=selected_issue.assignee_display_name if selected_issue else None,
            reviewer_user_id=reviewer.reviewer_user_id,
            reviewer_reason=reviewer.reason,
            status=draft_status,
            blocking_flags=blocking_flags,
            statement_fingerprint=statement_fp,
        )
        db.add(draft)
        db.flush()

        draft_body = v_item.proposed_comment or v_item.source_text
        adf = build_adf_comment(
            kind=v_item.kind,
            body_text=draft_body,
            draft_id=draft.id,
            revision_number=1,
            work_owner_label=owner_display,
            evidence_ref_label=_format_source_ref(v_item.source_ref_json),
        )
        content_hash = compute_revision_content_hash(
            jira_issue_key=draft.jira_issue_key,
            body_text=draft_body,
            adf_json=adf,
        )
        rev = DraftRevision(
            tenant_id=meeting.tenant_id,
            draft_id=draft.id,
            revision_number=1,
            jira_issue_key=draft.jira_issue_key,
            body_text=draft_body,
            adf_json=adf,
            content_hash=content_hash,
            author_user_id=actor_user_id,
            edit_note="Initial AI-drafted Jira comment linked to exact source evidence.",
        )
        db.add(rev)
        db.flush()
        draft.current_revision_id = rev.id
        persisted_drafts += 1

    _transition_run(db, run, RunState.DRAFTING.value, "DRAFT")
    run.warnings = list(dict.fromkeys(warnings))
    run.completed_at = datetime.now(UTC)
    _transition_run(db, run, RunState.COMPLETED.value, "REVIEW")
    record_audit_event(
        db,
        tenant_id=meeting.tenant_id,
        actor_user_id=actor_user_id,
        actor_type="user" if actor_user_id else "system_worker",
        action="RUN_COMPLETED",
        entity_type="processing_run",
        entity_id=run.id,
        project_key=meeting.project_key,
        metadata={"item_count": len(validated_items), "draft_count": persisted_drafts},
    )
    db.commit()
    db.refresh(run)
    return run
