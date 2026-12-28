"""Strict Pydantic schemas for AI extraction (never requests hidden chain-of-thought)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

ItemKind = Literal["progress", "blocker", "next_step", "decision", "risk", "question", "informational"]
CommitmentType = Literal["self_commitment", "explicit_assignment", "reported_speech", "dependency", "group", "none"]


class CandidateItemSchema(BaseModel):
    item_id: str = Field(min_length=1, max_length=64)
    kind: ItemKind
    source_text: str = Field(min_length=1, max_length=2000)
    turn_index: int = Field(ge=0)
    speaker_label: str | None = Field(default=None, max_length=128)
    explicit_issue_keys: list[str] = Field(default_factory=list)
    explicit_owner_mentions: list[str] = Field(default_factory=list)
    explicit_due_date_text: str | None = Field(default=None, max_length=128)
    commitment_type: CommitmentType = "none"
    uncertainty_flags: list[str] = Field(default_factory=list)
    model_reasoning_summary: str = Field(default="", max_length=500)
    proposed_comment: str = Field(default="", max_length=2000)


class ExtractionBatchSchema(BaseModel):
    items: list[CandidateItemSchema] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
