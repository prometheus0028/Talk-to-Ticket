"""Security hardening migration: server-side revoked_sessions and OAuth PKCE code verifier.

Revision ID: 0003_security_hardening
Revises: 0002_enterprise_collaboration
Create Date: 2026-12-22
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_security_hardening"
down_revision: str | None = "0002_enterprise_collaboration"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _column_names(inspector: sa.Inspector, table_name: str) -> set[str]:
    return {col["name"] for col in inspector.get_columns(table_name)}


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if "oauth_states" in tables:
        cols = _column_names(inspector, "oauth_states")
        if "code_verifier_encrypted" not in cols:
            with op.batch_alter_table("oauth_states") as batch_op:
                batch_op.add_column(sa.Column("code_verifier_encrypted", sa.Text(), nullable=True))

    if "revoked_sessions" not in tables:
        op.create_table(
            "revoked_sessions",
            sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
            sa.Column("nonce_hash", sa.String(length=64), nullable=False),
            sa.Column("user_id", sa.String(length=36), nullable=True),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=False),
            sa.UniqueConstraint("nonce_hash", name="uq_revoked_sessions_nonce_hash"),
        )
        op.create_index("ix_revoked_sessions_nonce_hash", "revoked_sessions", ["nonce_hash"])
        op.create_index("ix_revoked_sessions_user_id", "revoked_sessions", ["user_id"])
        op.create_index("ix_revoked_sessions_expires_at", "revoked_sessions", ["expires_at"])


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if "revoked_sessions" in tables:
        op.drop_index("ix_revoked_sessions_expires_at", table_name="revoked_sessions")
        op.drop_index("ix_revoked_sessions_user_id", table_name="revoked_sessions")
        op.drop_index("ix_revoked_sessions_nonce_hash", table_name="revoked_sessions")
        op.drop_table("revoked_sessions")

    if "oauth_states" in tables:
        cols = _column_names(inspector, "oauth_states")
        if "code_verifier_encrypted" in cols:
            with op.batch_alter_table("oauth_states") as batch_op:
                batch_op.drop_column("code_verifier_encrypted")
