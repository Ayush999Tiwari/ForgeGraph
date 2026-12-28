"""add execution repository snapshot manifest

Revision ID: 740df2663681
Revises: a31c9f2d7e40
Create Date: 2026-12-18 17:18:24.758239

"""
from collections.abc import Sequence

# revision identifiers, used by Alembic.
revision: str = '740df2663681'
down_revision: str | Sequence[str] | None = 'a31c9f2d7e40'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""


def downgrade() -> None:
    """Downgrade schema."""
