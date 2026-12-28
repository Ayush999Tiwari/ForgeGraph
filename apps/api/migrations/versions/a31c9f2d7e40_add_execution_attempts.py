"""add execution attempts
Revision ID: a31c9f2d7e40
Revises: 868f9ed0f1db
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "a31c9f2d7e40"
down_revision: str | Sequence[str] | None = "868f9ed0f1db"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "executions",
        sa.Column(
            "repository_snapshot_manifest",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column(
        "executions",
        "repository_snapshot_manifest",
    )
