"""Add reminder tracking on drafts and external auto-capture IDs on meetings.

Revision ID: 0004_reminders_and_capture
Revises: 0003_security_hardening
Create Date: 2026-12-23
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004_reminders_and_capture"
down_revision: str | None = "0003_security_hardening"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _column_names(inspector: sa.Inspector, table_name: str) -> set[str]:
    return {col["name"] for col in inspector.get_columns(table_name)}


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if "drafts" in tables:
        cols = _column_names(inspector, "drafts")
        with op.batch_alter_table("drafts") as batch_op:
            if "last_reminded_at" not in cols:
                batch_op.add_column(sa.Column("last_reminded_at", sa.DateTime(timezone=True), nullable=True))
            if "reminder_count" not in cols:
                batch_op.add_column(sa.Column("reminder_count", sa.Integer(), nullable=False, server_default="0"))

    if "meetings" in tables:
        cols = _column_names(inspector, "meetings")
        with op.batch_alter_table("meetings") as batch_op:
            if "external_provider" not in cols:
                batch_op.add_column(sa.Column("external_provider", sa.String(length=32), nullable=True))
            if "external_meeting_id" not in cols:
                batch_op.add_column(sa.Column("external_meeting_id", sa.String(length=255), nullable=True))
        existing_indexes = {idx["name"] for idx in inspector.get_indexes("meetings")}
        if "ix_meetings_external_meeting_id" not in existing_indexes:
            op.create_index("ix_meetings_external_meeting_id", "meetings", ["external_meeting_id"])


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if "meetings" in tables:
        existing_indexes = {idx["name"] for idx in inspector.get_indexes("meetings")}
        if "ix_meetings_external_meeting_id" in existing_indexes:
            op.drop_index("ix_meetings_external_meeting_id", table_name="meetings")
        cols = _column_names(inspector, "meetings")
        with op.batch_alter_table("meetings") as batch_op:
            if "external_meeting_id" in cols:
                batch_op.drop_column("external_meeting_id")
            if "external_provider" in cols:
                batch_op.drop_column("external_provider")

    if "drafts" in tables:
        cols = _column_names(inspector, "drafts")
        with op.batch_alter_table("drafts") as batch_op:
            if "reminder_count" in cols:
                batch_op.drop_column("reminder_count")
            if "last_reminded_at" in cols:
                batch_op.drop_column("last_reminded_at")
