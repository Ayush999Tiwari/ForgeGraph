
"""Add execution fencing tokens.

Revision ID: 868f9ed0f1db
Revises: 9723b88ba502
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import context, op

revision: str = "868f9ed0f1db"
down_revision: str | Sequence[str] | None = "9723b88ba502"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _get_columns(table_name: str) -> set[str]:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    return {
        column["name"]
        for column in inspector.get_columns(table_name)
    }


def _get_check_constraints(table_name: str) -> set[str]:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    return {
        constraint["name"]
        for constraint in inspector.get_check_constraints(table_name)
    }


def upgrade() -> None:
    if context.is_offline_mode():
        # Revision 9723b88ba502 already adds executions.claim_generation.
        # This revision adds fencing to tool calls and both constraints.
        op.add_column(
            "execution_tool_calls",
            sa.Column(
                "claim_generation",
                sa.Integer(),
                server_default="0",
                nullable=False,
            ),
        )

        op.create_check_constraint(
            "ck_execution_claim_generation",
            "executions",
            "claim_generation >= 0",
        )

        op.create_check_constraint(
            "ck_execution_tool_call_claim_generation",
            "execution_tool_calls",
            "claim_generation >= 0",
        )
        return

    # Online mode: retain protection against partially applied schemas.
    if "claim_generation" not in _get_columns("executions"):
        op.add_column(
            "executions",
            sa.Column(
                "claim_generation",
                sa.Integer(),
                server_default="0",
                nullable=False,
            ),
        )

    if "claim_generation" not in _get_columns("execution_tool_calls"):
        op.add_column(
            "execution_tool_calls",
            sa.Column(
                "claim_generation",
                sa.Integer(),
                server_default="0",
                nullable=False,
            ),
        )

    if "ck_execution_claim_generation" not in _get_check_constraints(
        "executions"
    ):
        op.create_check_constraint(
            "ck_execution_claim_generation",
            "executions",
            "claim_generation >= 0",
        )

    if "ck_execution_tool_call_claim_generation" not in (
        _get_check_constraints("execution_tool_calls")
    ):
        op.create_check_constraint(
            "ck_execution_tool_call_claim_generation",
            "execution_tool_calls",
            "claim_generation >= 0",
        )


def downgrade() -> None:
    if context.is_offline_mode():
        op.drop_constraint(
            "ck_execution_tool_call_claim_generation",
            "execution_tool_calls",
            type_="check",
        )
        op.drop_constraint(
            "ck_execution_claim_generation",
            "executions",
            type_="check",
        )
        op.drop_column(
            "execution_tool_calls",
            "claim_generation",
        )
        return

    if "ck_execution_tool_call_claim_generation" in (
        _get_check_constraints("execution_tool_calls")
    ):
        op.drop_constraint(
            "ck_execution_tool_call_claim_generation",
            "execution_tool_calls",
            type_="check",
        )

    if "ck_execution_claim_generation" in _get_check_constraints(
        "executions"
    ):
        op.drop_constraint(
            "ck_execution_claim_generation",
            "executions",
            type_="check",
        )

    if "claim_generation" in _get_columns("execution_tool_calls"):
        op.drop_column(
            "execution_tool_calls",
            "claim_generation",
        )
