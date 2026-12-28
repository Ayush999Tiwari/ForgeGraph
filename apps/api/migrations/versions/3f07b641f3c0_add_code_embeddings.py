
"""add code embeddings

Revision ID: 3f07b641f3c0
Revises: 29d63c5fb988
Create Date: 2026-12-12 09:06:30.105088

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector

revision: str = "3f07b641f3c0"
down_revision: str | Sequence[str] | None = "29d63c5fb988"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Ensure pgvector is available before creating the vector column.
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    op.create_table(
        "code_embeddings",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("indexed_file_id", sa.Uuid(), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("embedding", Vector(384), nullable=False),
        sa.Column("model_name", sa.String(length=100), nullable=False),
        sa.Column("start_line", sa.Integer(), nullable=False),
        sa.Column("end_line", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["indexed_file_id"],
            ["indexed_files.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "indexed_file_id",
            "chunk_index",
            name="uq_code_embedding_file_chunk",
        ),
    )

    op.create_index(
        "ix_code_embeddings_indexed_file_id",
        "code_embeddings",
        ["indexed_file_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_code_embeddings_indexed_file_id",
        table_name="code_embeddings",
    )
    op.drop_table("code_embeddings")
