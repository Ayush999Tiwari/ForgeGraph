
import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from forgegraph_api.models.execution_log import ExecutionLog


async def write_execution_log(
    session: AsyncSession,
    execution_id: uuid.UUID,
    event: str,
    message: str,
    *,
    level: str = "INFO",
    details: dict[str, Any] | None = None,
    commit: bool = False,
) -> ExecutionLog:
    log = ExecutionLog(
        execution_id=execution_id,
        level=level,
        event=event,
        message=message,
        details=details,
    )
    session.add(log)

    if commit:
        await session.commit()
    else:
        await session.flush()

    return log
