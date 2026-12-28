"""Add active_review_seconds column on approvals for accurate review-time metrics.

Revision ID: 0005_active_review_seconds
Revises: 0004_reminders_and_capture
Create Date: 2026-12-24
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0005_active_review_seconds"
down_revision = "0004_reminders_and_capture"
branch_labels = None
depends_on = None


def _has_column(table: str, column: str) -> bool:
    inspector = sa.inspect(op.get_bind())
    return any(col["name"] == column for col in inspector.get_columns(table))


def upgrade() -> None:
    if not _has_column("approvals", "active_review_seconds"):
        with op.batch_alter_table("approvals") as batch_op:
            batch_op.add_column(sa.Column("active_review_seconds", sa.Integer(), nullable=True))


def downgrade() -> None:
    if _has_column("approvals", "active_review_seconds"):
        with op.batch_alter_table("approvals") as batch_op:
            batch_op.drop_column("active_review_seconds")
