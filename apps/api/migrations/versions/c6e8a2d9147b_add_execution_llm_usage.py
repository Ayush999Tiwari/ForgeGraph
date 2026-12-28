"""add token usage and provider metadata to execution llm rounds

Revision ID: c6e8a2d9147b
Revises: 1202e083bb55
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c6e8a2d9147b"
down_revision: str | Sequence[str] | None = "1202e083bb55"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "execution_llm_rounds",
        sa.Column("provider", sa.String(length=50), nullable=True),
    )
    op.add_column(
        "execution_llm_rounds",
        sa.Column("model", sa.String(length=255), nullable=True),
    )
    op.add_column(
        "execution_llm_rounds",
        sa.Column("prompt_tokens", sa.Integer(), nullable=True),
    )
    op.add_column(
        "execution_llm_rounds",
        sa.Column("completion_tokens", sa.Integer(), nullable=True),
    )
    op.add_column(
        "execution_llm_rounds",
        sa.Column("total_tokens", sa.Integer(), nullable=True),
    )
    op.add_column(
        "execution_llm_rounds",
        sa.Column("cached_tokens", sa.Integer(), nullable=True),
    )
    op.add_column(
        "execution_llm_rounds",
        sa.Column("cost", sa.Numeric(20, 12), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("execution_llm_rounds", "cost")
    op.drop_column("execution_llm_rounds", "cached_tokens")
    op.drop_column("execution_llm_rounds", "total_tokens")
    op.drop_column("execution_llm_rounds", "completion_tokens")
    op.drop_column("execution_llm_rounds", "prompt_tokens")
    op.drop_column("execution_llm_rounds", "model")
    op.drop_column("execution_llm_rounds", "provider")