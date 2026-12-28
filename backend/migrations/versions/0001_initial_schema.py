"""Initial canonical schema with append-only audit triggers.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-21
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from app.db import models  # noqa: F401
from app.db.base import Base

revision: str = "0001_initial_schema"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _install_audit_immutability_triggers() -> None:
    """Install defense-in-depth triggers blocking UPDATE/DELETE on audit_events.

    NOTE: Database triggers do NOT protect against privileged DB-file/host administrators.
    """
    dialect = op.get_bind().dialect.name
    if dialect == "sqlite":
        op.execute(
            sa.text(
                """
                CREATE TRIGGER IF NOT EXISTS trg_audit_events_no_update
                BEFORE UPDATE ON audit_events
                BEGIN
                    SELECT RAISE(ABORT, 'audit_events is append-only');
                END;
                """
            )
        )
        op.execute(
            sa.text(
                """
                CREATE TRIGGER IF NOT EXISTS trg_audit_events_no_delete
                BEFORE DELETE ON audit_events
                BEGIN
                    SELECT RAISE(ABORT, 'audit_events is append-only');
                END;
                """
            )
        )
    elif dialect == "postgresql":
        op.execute(
            sa.text(
                """
                CREATE OR REPLACE FUNCTION prevent_audit_mutation()
                RETURNS TRIGGER AS $$
                BEGIN
                    RAISE EXCEPTION 'audit_events is append-only';
                END;
                $$ LANGUAGE plpgsql;
                """
            )
        )
        op.execute(
            sa.text(
                """
                CREATE TRIGGER trg_audit_events_immutable
                BEFORE UPDATE OR DELETE ON audit_events
                FOR EACH ROW EXECUTE FUNCTION prevent_audit_mutation();
                """
            )
        )


def _drop_audit_immutability_triggers() -> None:
    dialect = op.get_bind().dialect.name
    if dialect == "sqlite":
        op.execute(sa.text("DROP TRIGGER IF EXISTS trg_audit_events_no_update;"))
        op.execute(sa.text("DROP TRIGGER IF EXISTS trg_audit_events_no_delete;"))
    elif dialect == "postgresql":
        op.execute(sa.text("DROP TRIGGER IF EXISTS trg_audit_events_immutable ON audit_events;"))
        op.execute(sa.text("DROP FUNCTION IF EXISTS prevent_audit_mutation();"))


def upgrade() -> None:
    bind = op.get_bind()
    Base.metadata.create_all(bind=bind, checkfirst=True)
    _install_audit_immutability_triggers()


def downgrade() -> None:
    _drop_audit_immutability_triggers()
    bind = op.get_bind()
    Base.metadata.drop_all(bind=bind, checkfirst=True)
