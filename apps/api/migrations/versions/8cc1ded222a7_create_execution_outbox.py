
"""create execution outbox

Revision ID: 8cc1ded222a7
Revises: 6420f033b880
Create Date: 2026-12-21 15:16:49.143996
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "8cc1ded222a7"
down_revision: str | Sequence[str] | None = "6420f033b880"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "execution_outbox",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("event_type", sa.String(length=100), nullable=False),
        sa.Column("aggregate_type", sa.String(length=50), nullable=False),
        sa.Column("aggregate_id", sa.UUID(), nullable=False),
        sa.Column("dedupe_key", sa.String(length=255), nullable=False),
        sa.Column(
            "payload",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.String(length=20),
            server_default="pending",
            nullable=False,
        ),
        sa.Column(
            "attempts",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
        sa.Column(
            "available_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("locked_at", sa.DateTime(timezone=True)),
        sa.Column("locked_by", sa.String(length=255)),
        sa.Column("published_at", sa.DateTime(timezone=True)),
        sa.Column("last_error", sa.Text()),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'processing', 'published', 'dead')",
            name="ck_execution_outbox_status",
        ),
        sa.CheckConstraint(
            "attempts >= 0",
            name="ck_execution_outbox_attempts_nonnegative",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "dedupe_key",
            name="uq_execution_outbox_dedupe_key",
        ),
    )

    op.create_index(
        "ix_execution_outbox_aggregate",
        "execution_outbox",
        ["aggregate_id", "created_at"],
        unique=False,
    )

    op.create_index(
        "ix_execution_outbox_dispatch",
        "execution_outbox",
        ["status", "available_at", "created_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_execution_outbox_dispatch",
        table_name="execution_outbox",
    )

    op.drop_index(
        "ix_execution_outbox_aggregate",
        table_name="execution_outbox",
    )

    op.drop_table("execution_outbox")
