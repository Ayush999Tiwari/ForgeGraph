
"""add imports json to indexed files

Revision ID: f9ead33f8401
Revises: 3f07b641f3c0
Create Date: 2026-12-14 11:16:50.293642
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "f9ead33f8401"
down_revision: str | Sequence[str] | None = "3f07b641f3c0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "indexed_files",
        sa.Column(
            "imports_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("indexed_files", "imports_json")
