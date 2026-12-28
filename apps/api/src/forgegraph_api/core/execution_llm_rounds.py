
from typing import Any
from uuid import UUID

from sqlalchemy import exists, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from forgegraph_api.models.execution import Execution
from forgegraph_api.models.execution_llm_round import ExecutionLLMRound


class ExecutionOwnershipLost(RuntimeError):
    """Raised when a worker no longer owns the execution."""


def _owns_execution(execution_id: UUID, claim_generation: int):
    return exists(
        select(Execution.id).where(
            Execution.id == execution_id,
            Execution.status == "running",
            Execution.claim_generation == claim_generation,
        )
    )


async def _assert_execution_owner(
    db: AsyncSession,
    execution_id: UUID,
    claim_generation: int,
) -> None:
    result = await db.execute(
        select(Execution.id).where(
            Execution.id == execution_id,
            Execution.status == "running",
            Execution.claim_generation == claim_generation,
        )
    )

    if result.scalar_one_or_none() is None:
        raise ExecutionOwnershipLost(
            "Worker no longer owns this execution."
        )


async def get_or_create_llm_round(
    db: AsyncSession,
    execution_id: UUID,
    claim_generation: int,
    round_number: int,
    request_messages: list[dict[str, Any]],
    tool_definitions: list[dict[str, Any]],
    tool_choice: str = "auto",
) -> dict[str, Any]:
    """
    Get an existing durable LLM round or create it.

    Existing request data and persisted responses are never overwritten
    during recovery. Only the current execution owner can access the round.
    """
    await _assert_execution_owner(
        db,
        execution_id,
        claim_generation,
    )

    statement = (
        insert(ExecutionLLMRound)
        .values(
            execution_id=execution_id,
            round_number=round_number,
            request_messages=request_messages,
            tool_definitions=tool_definitions,
            tool_choice=tool_choice,
            status="pending",
        )
        .on_conflict_do_nothing(
            constraint="uq_execution_llm_round",
        )
    )

    await db.execute(statement)
    await db.commit()

    await _assert_execution_owner(
        db,
        execution_id,
        claim_generation,
    )

    result = await db.execute(
        select(ExecutionLLMRound).where(
            ExecutionLLMRound.execution_id == execution_id,
            ExecutionLLMRound.round_number == round_number,
        )
    )

    record = result.scalar_one()

    return {
        "id": record.id,
        "request_messages": record.request_messages,
        "tool_definitions": record.tool_definitions,
        "tool_choice": record.tool_choice,
        "assistant_message": record.assistant_message,
        "status": record.status,
        "provider": record.provider,
        "model": record.model,
        "prompt_tokens": record.prompt_tokens,
        "completion_tokens": record.completion_tokens,
        "total_tokens": record.total_tokens,
        "cached_tokens": record.cached_tokens,
        "cost": record.cost,
    }


async def save_llm_response(
    db: AsyncSession,
    record_id: UUID,
    claim_generation: int,
    assistant_message: dict[str, Any],
    usage: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Persist an assistant response and its usage exactly once.

    Response and usage are written atomically. If the response already
    exists, recovery returns it without overwriting or double-counting
    its usage.

    Stale workers cannot read or write through this helper.
    """
    record_result = await db.execute(
        select(
            ExecutionLLMRound.execution_id,
        ).where(
            ExecutionLLMRound.id == record_id,
        )
    )

    execution_id = record_result.scalar_one_or_none()

    if execution_id is None:
        raise RuntimeError("LLM round does not exist.")

    await _assert_execution_owner(
        db,
        execution_id,
        claim_generation,
    )

    usage_values: dict[str, Any] = {}

    if usage is not None:
        allowed_fields = (
            "provider",
            "model",
            "prompt_tokens",
            "completion_tokens",
            "total_tokens",
            "cached_tokens",
            "cost",
        )

        usage_values = {
            field: usage[field]
            for field in allowed_fields
            if field in usage
        }

    result = await db.execute(
        update(ExecutionLLMRound)
        .where(
            ExecutionLLMRound.id == record_id,
            ExecutionLLMRound.assistant_message.is_(None),
            _owns_execution(execution_id, claim_generation),
        )
        .values(
            assistant_message=assistant_message,
            status="responded",
            **usage_values,
        )
        .returning(ExecutionLLMRound.assistant_message)
    )

    saved_message = result.scalar_one_or_none()

    if saved_message is not None:
        await db.commit()
        return saved_message

    await db.rollback()

    await _assert_execution_owner(
        db,
        execution_id,
        claim_generation,
    )

    existing = await db.execute(
        select(ExecutionLLMRound.assistant_message).where(
            ExecutionLLMRound.id == record_id,
            _owns_execution(execution_id, claim_generation),
        )
    )

    saved_message = existing.scalar_one_or_none()

    if saved_message is None:
        await db.rollback()
        raise RuntimeError(
            "LLM response could not be persisted."
        )

    await db.commit()

    return saved_message


async def mark_llm_round_completed(
    db: AsyncSession,
    record_id: UUID,
    claim_generation: int,
) -> bool:
    """Complete an LLM round only for its current execution owner."""
    record_result = await db.execute(
        select(
            ExecutionLLMRound.execution_id,
        ).where(
            ExecutionLLMRound.id == record_id,
        )
    )

    execution_id = record_result.scalar_one_or_none()

    if execution_id is None:
        return False

    result = await db.execute(
        update(ExecutionLLMRound)
        .where(
            ExecutionLLMRound.id == record_id,
            ExecutionLLMRound.status.in_(["responded", "completed"]),
            _owns_execution(execution_id, claim_generation),
        )
        .values(
            status="completed",
        )
        .returning(ExecutionLLMRound.id)
    )

    completed_id = result.scalar_one_or_none()
    await db.commit()

    return completed_id is not None
