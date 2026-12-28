
"""add sandbox claim generation

Revision ID: 6420f033b880
Revises: 740df2663681
Create Date: 2026-12-19 10:36:28.138739
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "6420f033b880"
down_revision: str | Sequence[str] | None = "740df2663681"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Add nullable first so existing rows remain valid.
    op.add_column(
        "sandboxes",
        sa.Column("claim_generation", sa.Integer(), nullable=True),
    )

    # Preserve the generation associated with each existing execution.
    op.execute(
        sa.text(
            """
            UPDATE sandboxes AS s
            SET claim_generation = COALESCE(e.claim_generation, 0)
            FROM executions AS e
            WHERE e.id = s.execution_id
            """
        )
    )

    # Enforce generation ownership for all future sandbox records.
    op.alter_column(
        "sandboxes",
        "claim_generation",
        existing_type=sa.Integer(),
        nullable=False,
    )


def downgrade() -> None:
    op.drop_column("sandboxes", "claim_generation")
