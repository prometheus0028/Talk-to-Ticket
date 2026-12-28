"""Enterprise collaboration additions: workspace scope, webhooks, snapshot freshness, usage counters.

Revision ID: 0002_enterprise_collaboration
Revises: 0001_initial_schema
Create Date: 2026-12-22
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002_enterprise_collaboration"
down_revision: str | None = "0001_initial_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _column_names(inspector: sa.Inspector, table_name: str) -> set[str]:
    return {col["name"] for col in inspector.get_columns(table_name)}


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if "jira_connections" in tables:
        jc_cols = _column_names(inspector, "jira_connections")
        with op.batch_alter_table("jira_connections") as batch_op:
            if "scope" not in jc_cols:
                batch_op.add_column(
                    sa.Column("scope", sa.String(length=16), nullable=False, server_default="personal")
                )
            if "webhook_secret_encrypted" not in jc_cols:
                batch_op.add_column(sa.Column("webhook_secret_encrypted", sa.Text(), nullable=True))

    if "jira_issue_snapshots" in tables:
        snap_cols = _column_names(inspector, "jira_issue_snapshots")
        with op.batch_alter_table("jira_issue_snapshots") as batch_op:
            if "remote_updated_at" not in snap_cols:
                batch_op.add_column(sa.Column("remote_updated_at", sa.DateTime(timezone=True), nullable=True))
            if "is_deleted_remote" not in snap_cols:
                batch_op.add_column(
                    sa.Column("is_deleted_remote", sa.Boolean(), nullable=False, server_default=sa.false())
                )

    if "webhook_events" not in tables:
        op.create_table(
            "webhook_events",
            sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
            sa.Column(
                "tenant_id",
                sa.String(length=36),
                sa.ForeignKey("tenants.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "connection_id",
                sa.String(length=36),
                sa.ForeignKey("jira_connections.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("event_id", sa.String(length=128), nullable=False),
            sa.Column("event_type", sa.String(length=100), nullable=False),
            sa.Column("issue_key", sa.String(length=32), nullable=True),
            sa.Column("status", sa.String(length=32), nullable=False, server_default="PROCESSED"),
            sa.Column("summary", sa.String(length=300), nullable=False, server_default=""),
            sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
            sa.UniqueConstraint("event_id", name="uq_webhook_events_event_id"),
        )
        op.create_index("ix_webhook_events_tenant_issue", "webhook_events", ["tenant_id", "issue_key"])

    if "usage_counters" not in tables:
        op.create_table(
            "usage_counters",
            sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
            sa.Column(
                "tenant_id",
                sa.String(length=36),
                sa.ForeignKey("tenants.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("usage_date", sa.String(length=10), nullable=False),
            sa.Column("provider", sa.String(length=32), nullable=False),
            sa.Column("request_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("rate_limited_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("retry_after_until", sa.DateTime(timezone=True), nullable=True),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.UniqueConstraint("tenant_id", "usage_date", "provider", name="uq_usage_counters_tenant_day_prov"),
        )
        op.create_index("ix_usage_counters_tenant_id", "usage_counters", ["tenant_id"])


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if "usage_counters" in tables:
        op.drop_index("ix_usage_counters_tenant_id", table_name="usage_counters")
        op.drop_table("usage_counters")

    if "webhook_events" in tables:
        op.drop_index("ix_webhook_events_tenant_issue", table_name="webhook_events")
        op.drop_table("webhook_events")

    if "jira_issue_snapshots" in tables:
        snap_cols = _column_names(inspector, "jira_issue_snapshots")
        with op.batch_alter_table("jira_issue_snapshots") as batch_op:
            if "is_deleted_remote" in snap_cols:
                batch_op.drop_column("is_deleted_remote")
            if "remote_updated_at" in snap_cols:
                batch_op.drop_column("remote_updated_at")

    if "jira_connections" in tables:
        jc_cols = _column_names(inspector, "jira_connections")
        with op.batch_alter_table("jira_connections") as batch_op:
            if "webhook_secret_encrypted" in jc_cols:
                batch_op.drop_column("webhook_secret_encrypted")
            if "scope" in jc_cols:
                batch_op.drop_column("scope")
