
import uuid
from typing import Any

from sqlalchemy import exists, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from forgegraph_api.models.execution import Execution
from forgegraph_api.models.execution_tool_call import ExecutionToolCall


def _owns_execution(execution_id: uuid.UUID, claim_generation: int):
    """SQL predicate ensuring this worker still owns the execution."""
    return exists(
        select(Execution.id).where(
            Execution.id == execution_id,
            Execution.status == "running",
            Execution.claim_generation == claim_generation,
        )
    )


async def claim_tool_call(
    db: AsyncSession,
    *,
    execution_id: uuid.UUID,
    claim_generation: int,
    tool_call_id: str,
    tool_name: str,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    """
    Persist and atomically claim a tool call for the current execution owner.

    Completed results can be replayed. Running and uncertain calls are
    never automatically executed again.
    """
    if not tool_call_id or not tool_name:
        raise ValueError("tool_call_id and tool_name are required.")

    if not isinstance(arguments, dict):
        raise TypeError("Tool arguments must be a dictionary.")

    owner_result = await db.execute(
        select(Execution.id).where(
            Execution.id == execution_id,
            Execution.status == "running",
            Execution.claim_generation == claim_generation,
        )
    )

    if owner_result.scalar_one_or_none() is None:
        await db.rollback()
        return {
            "status": "ownership_lost",
            "error": "Worker no longer owns this execution.",
        }

    statement = (
        insert(ExecutionToolCall)
        .values(
            id=uuid.uuid4(),
            execution_id=execution_id,
            tool_call_id=tool_call_id,
            tool_name=tool_name,
            arguments=arguments,
            claim_generation=claim_generation,
            status="pending",
        )
        .on_conflict_do_nothing(
            constraint="uq_execution_tool_call_id",
        )
    )

    await db.execute(statement)
    await db.commit()

    result = await db.execute(
        select(ExecutionToolCall).where(
            ExecutionToolCall.execution_id == execution_id,
            ExecutionToolCall.tool_call_id == tool_call_id,
        )
    )
    record = result.scalar_one()

    if record.tool_name != tool_name or record.arguments != arguments:
        return {
            "status": "conflict",
            "error": (
                "The same tool_call_id was received with different "
                "tool arguments or tool name."
            ),
        }

    claim_statement = (
        update(ExecutionToolCall)
        .where(
            ExecutionToolCall.id == record.id,
            ExecutionToolCall.status == "pending",
            _owns_execution(execution_id, claim_generation),
        )
        .values(
            status="running",
            claim_generation=claim_generation,
            started_at=func.now(),
            updated_at=func.now(),
        )
        .returning(ExecutionToolCall.id)
    )

    claimed = await db.execute(claim_statement)
    claimed_id = claimed.scalar_one_or_none()
    await db.commit()

    if claimed_id is not None:
        return {
            "status": "claimed",
            "record_id": record.id,
            "claim_generation": claim_generation,
        }

    await db.refresh(record)

    if record.status == "completed":
        return {
            "status": "completed",
            "record_id": record.id,
            "result": record.result,
        }

    if record.status == "failed":
        return {
            "status": "failed",
            "record_id": record.id,
            "error": record.error_message or "Tool execution failed.",
            "result": record.result,
        }

    if record.status == "running":
        if record.claim_generation != claim_generation:
            return {
                "status": "uncertain",
                "record_id": record.id,
                "error": (
                    "This tool call belongs to another worker generation. "
                    "Automatic replay is blocked."
                ),
            }

        return {
            "status": "in_progress",
            "record_id": record.id,
            "error": "This tool call is already running.",
        }

    if record.status == "uncertain":
        return {
            "status": "uncertain",
            "record_id": record.id,
            "error": (
                "The previous tool execution outcome is unknown. "
                "Automatic replay is blocked."
            ),
        }

    return {
        "status": record.status,
        "record_id": record.id,
        "error": "Tool call could not be claimed.",
    }


async def complete_tool_call(
    db: AsyncSession,
    *,
    record_id: uuid.UUID,
    claim_generation: int,
    result: Any,
) -> bool:
    """Persist a successful result only for the current worker generation."""
    statement = (
        update(ExecutionToolCall)
        .where(
            ExecutionToolCall.id == record_id,
            ExecutionToolCall.status == "running",
            ExecutionToolCall.claim_generation == claim_generation,
            _owns_execution(
                ExecutionToolCall.execution_id,
                claim_generation,
            ),
        )
        .values(
            status="completed",
            result=result,
            error_message=None,
            completed_at=func.now(),
            updated_at=func.now(),
        )
        .returning(ExecutionToolCall.id)
    )

    completed = await db.execute(statement)
    updated_id = completed.scalar_one_or_none()
    await db.commit()

    return updated_id is not None


async def fail_tool_call(
    db: AsyncSession,
    *,
    record_id: uuid.UUID,
    claim_generation: int,
    error_message: str,
    result: Any = None,
) -> bool:
    """Persist a known tool failure only for the current worker generation."""
    statement = (
        update(ExecutionToolCall)
        .where(
            ExecutionToolCall.id == record_id,
            ExecutionToolCall.status == "running",
            ExecutionToolCall.claim_generation == claim_generation,
            _owns_execution(
                ExecutionToolCall.execution_id,
                claim_generation,
            ),
        )
        .values(
            status="failed",
            result=result,
            error_message=error_message[:10000],
            completed_at=func.now(),
            updated_at=func.now(),
        )
        .returning(ExecutionToolCall.id)
    )

    failed = await db.execute(statement)
    updated_id = failed.scalar_one_or_none()
    await db.commit()

    return updated_id is not None


async def mark_running_tool_calls_uncertain(
    db: AsyncSession,
    *,
    execution_id: uuid.UUID,
    claim_generation: int,
) -> int:
    """
    Mark older worker generations' running calls uncertain after recovery.

    Must be called after the new worker has successfully claimed execution.
    """
    statement = (
        update(ExecutionToolCall)
        .where(
            ExecutionToolCall.execution_id == execution_id,
            ExecutionToolCall.status == "running",
            ExecutionToolCall.claim_generation < claim_generation,
            _owns_execution(execution_id, claim_generation),
        )
        .values(
            status="uncertain",
            error_message=(
                "Worker recovery detected an interrupted tool call. "
                "Its side-effect outcome cannot be determined safely."
            ),
            updated_at=func.now(),
        )
        .returning(ExecutionToolCall.id)
    )

    result = await db.execute(statement)
    updated_ids = result.scalars().all()
    await db.commit()

    return len(updated_ids)
