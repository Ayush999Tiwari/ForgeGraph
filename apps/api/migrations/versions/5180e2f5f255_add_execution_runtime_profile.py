
"""add execution runtime profile

Revision ID: 5180e2f5f255
Revises: b71c9e4a2d60
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "5180e2f5f255"
down_revision: str | None = "b71c9e4a2d60"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "executions",
        sa.Column(
            "runtime_profile",
            sa.String(length=20),
            server_default="python",
            nullable=False,
        ),
    )

    op.create_check_constraint(
        "ck_execution_runtime_profile",
        "executions",
        "runtime_profile IN ('python', 'node', 'java', 'go', 'rust')",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_execution_runtime_profile",
        "executions",
        type_="check",
    )

    op.drop_column("executions", "runtime_profile")
