import json
import logging
import os
import uuid
from datetime import UTC, datetime
from pathlib import Path

from fastapi import APIRouter, Header, HTTPException, status
from fastapi.responses import FileResponse
from sqlalchemy import inspect, select, update
from sqlalchemy.exc import IntegrityError

from forgegraph_api.core.artifacts import (
    verify_execution_artifact_archive,
)
from forgegraph_api.core.dependencies import CurrentUser, DbSession
from forgegraph_api.core.execution_logs import write_execution_log
from forgegraph_api.core.execution_outbox import (
    enqueue_execution_dispatch_event,
)
from forgegraph_api.core.sandbox import (
    SandboxError,
    docker_sandbox_provider,
)
from forgegraph_api.models.agent_plan import (
    ExecutionPlan,
    ExecutionPlanStep,
)
from forgegraph_api.models.conversation import Conversation
from forgegraph_api.models.execution import Execution
from forgegraph_api.models.execution_attempt import ExecutionAttempt
from forgegraph_api.models.execution_log import ExecutionLog
from forgegraph_api.schemas.execution import (
    ExecutionCreate,
    ExecutionResponse,
)
from forgegraph_api.schemas.execution_attempt import ExecutionAttemptResponse
from forgegraph_api.schemas.execution_log import ExecutionLogResponse

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Executions"])


async def get_owned_conversation(
    conversation_id: uuid.UUID,
    user_id: uuid.UUID,
    db: DbSession,
) -> Conversation:
    result = await db.execute(
        select(Conversation).where(
            Conversation.id == conversation_id,
            Conversation.user_id == user_id,
        )
    )

    conversation = result.scalar_one_or_none()

    if conversation is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found.",
        )

    return conversation


@router.post(
    "/conversations/{conversation_id}/executions",
    response_model=ExecutionResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_execution(
    conversation_id: uuid.UUID,
    payload: ExecutionCreate,
    current_user: CurrentUser,
    db: DbSession,
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
        max_length=255,
    ),
):
    await get_owned_conversation(
        conversation_id,
        current_user.id,
        db,
    )

    if idempotency_key is not None:
        idempotency_key = idempotency_key.strip() or None

    async def find_existing_execution():
        if idempotency_key is None:
            return None

        result = await db.execute(
            select(Execution).where(
                Execution.conversation_id == conversation_id,
                Execution.idempotency_key == idempotency_key,
            )
        )
        return result.scalar_one_or_none()

    async def validate_existing(execution: Execution):
        if execution.input != payload.input:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    "This Idempotency-Key has already been used "
                    "with a different execution input."
                ),
            )

        if execution.status == "queued":
            await enqueue_execution_dispatch_event(
                db,
                execution.id,
                dedupe_key=f"execution:{execution.id}:initial-dispatch",
            )
            await db.commit()
            await db.refresh(execution)

        return execution

    existing = await find_existing_execution()

    if existing is not None:
        return await validate_existing(existing)

    execution = Execution(
        conversation_id=conversation_id,
        input=payload.input,
        idempotency_key=idempotency_key,
    )

    db.add(execution)

    try:
        await db.flush()

        await enqueue_execution_dispatch_event(
            db,
            execution.id,
            dedupe_key=f"execution:{execution.id}:initial-dispatch",
        )

        await db.commit()

    except IntegrityError:
        await db.rollback()

        existing = await find_existing_execution()

        if existing is None:
            raise

        return await validate_existing(existing)

    await db.refresh(execution)

    logger.info(
        "Execution and outbox event committed | execution_id=%s",
        execution.id,
    )

    return execution


@router.get(
    "/conversations/{conversation_id}/executions",
    response_model=list[ExecutionResponse],
)
async def list_executions(
    conversation_id: uuid.UUID,
    current_user: CurrentUser,
    db: DbSession,
):
    await get_owned_conversation(
        conversation_id,
        current_user.id,
        db,
    )

    result = await db.execute(
        select(Execution)
        .where(Execution.conversation_id == conversation_id)
        .order_by(Execution.created_at.desc())
    )

    return result.scalars().all()


@router.get(
    "/executions/{execution_id}",
    response_model=ExecutionResponse,
)
async def get_execution(
    execution_id: uuid.UUID,
    current_user: CurrentUser,
    db: DbSession,
):
    result = await db.execute(
        select(Execution)
        .join(
            Conversation,
            Execution.conversation_id == Conversation.id,
        )
        .where(
            Execution.id == execution_id,
            Conversation.user_id == current_user.id,
        )
    )

    execution = result.scalar_one_or_none()

    if execution is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Execution not found.",
        )

    return execution


@router.get(
    "/executions/{execution_id}/logs",
    response_model=list[ExecutionLogResponse],
)
async def get_execution_logs(
    execution_id: uuid.UUID,
    db: DbSession,
    current_user: CurrentUser,
):
    result = await db.execute(
        select(ExecutionLog)
        .join(Execution, Execution.id == ExecutionLog.execution_id)
        .join(Conversation, Conversation.id == Execution.conversation_id)
        .where(
            Execution.id == execution_id,
            Conversation.user_id == current_user.id,
        )
        .order_by(ExecutionLog.created_at.asc())
    )

    logs = result.scalars().all()

    if not logs:
        execution_result = await db.execute(
            select(Execution.id)
            .join(Conversation, Conversation.id == Execution.conversation_id)
            .where(
                Execution.id == execution_id,
                Conversation.user_id == current_user.id,
            )
        )

        if execution_result.scalar_one_or_none() is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Execution not found.",
            )

    return logs


@router.post(
    "/executions/{execution_id}/cancel",
    response_model=ExecutionResponse,
)
async def cancel_execution(
    execution_id: uuid.UUID,
    current_user: CurrentUser,
    db: DbSession,
):
    result = await db.execute(
        select(Execution)
        .join(
            Conversation,
            Execution.conversation_id == Conversation.id,
        )
        .where(
            Execution.id == execution_id,
            Conversation.user_id == current_user.id,
        )
    )

    execution = result.scalar_one_or_none()

    if execution is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Execution not found.",
        )

    if execution.status == "cancelled":
        return execution

    if execution.status not in {"queued", "running"}:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(f"Cannot cancel execution with status '{execution.status}'."),
        )

    cancellation_result = await db.execute(
        update(Execution)
        .where(
            Execution.id == execution_id,
            Execution.status.in_(["queued", "running"]),
        )
        .values(
            status="cancelled",
            completed_at=datetime.now(UTC),
        )
        .returning(Execution.claim_generation)
    )

    claim_generation = cancellation_result.scalar_one_or_none()
    await db.commit()

    if claim_generation is None:
        await db.refresh(execution)

        if execution.status == "cancelled":
            return execution

        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Execution is no longer cancellable.",
        )

    await write_execution_log(
        db,
        execution_id,
        "execution.cancelled",
        "Execution cancellation requested",
        details={
            "claim_generation": claim_generation,
        },
        commit=True,
    )

    try:
        await docker_sandbox_provider.stop_execution(
            execution_id,
            claim_generation,
        )
    except SandboxError:
        logger.exception(
            "Could not immediately stop sandbox | execution_id=%s | generation=%s",
            execution_id,
            claim_generation,
        )

    await db.refresh(execution)
    return execution


@router.get(
    "/executions/{execution_id}/attempts",
    response_model=list[ExecutionAttemptResponse],
)
async def get_execution_attempts(
    execution_id: uuid.UUID,
    current_user: CurrentUser,
    db: DbSession,
):
    result = await db.execute(
        select(ExecutionAttempt)
        .join(
            Execution,
            Execution.id == ExecutionAttempt.execution_id,
        )
        .join(
            Conversation,
            Conversation.id == Execution.conversation_id,
        )
        .where(
            Execution.id == execution_id,
            Conversation.user_id == current_user.id,
        )
        .order_by(ExecutionAttempt.claim_generation.asc())
    )

    attempts = result.scalars().all()

    if not attempts:
        execution_result = await db.execute(
            select(Execution.id)
            .join(
                Conversation,
                Conversation.id == Execution.conversation_id,
            )
            .where(
                Execution.id == execution_id,
                Conversation.user_id == current_user.id,
            )
        )

        if execution_result.scalar_one_or_none() is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Execution not found.",
            )

    return attempts


def _serialize_row(row) -> dict:
    """Return the mapped column values of an ORM row."""

    return {
        attr.key: getattr(row, attr.key) for attr in inspect(row).mapper.column_attrs
    }


@router.get("/executions/{execution_id}/result")
async def get_execution_result(
    execution_id: uuid.UUID,
    current_user: CurrentUser,
    db: DbSession,
):
    execution_result = await db.execute(
        select(Execution)
        .join(
            Conversation,
            Execution.conversation_id == Conversation.id,
        )
        .where(
            Execution.id == execution_id,
            Conversation.user_id == current_user.id,
        )
    )

    execution = execution_result.scalar_one_or_none()

    if execution is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Execution not found.",
        )

    plan_result = await db.execute(
        select(ExecutionPlan).where(ExecutionPlan.execution_id == execution_id)
    )

    plan = plan_result.scalar_one_or_none()
    steps = []

    if plan is not None:
        step_query = select(ExecutionPlanStep).where(
            ExecutionPlanStep.plan_id == plan.id
        )

        for column_name in ("position", "step_index", "created_at"):
            if hasattr(ExecutionPlanStep, column_name):
                step_query = step_query.order_by(
                    getattr(ExecutionPlanStep, column_name).asc()
                )
                break

        steps_result = await db.execute(step_query)
        steps = [_serialize_row(step) for step in steps_result.scalars().all()]

    output = execution.output

    if output:
        try:
            output = json.loads(output)
        except json.JSONDecodeError:
            pass

    artifacts = output.get("artifacts") if isinstance(output, dict) else None

    return {
        "execution_id": execution.id,
        "status": execution.status,
        "input": execution.input,
        "output": output,
        "error_message": execution.error_message,
        "completed_at": execution.completed_at,
        "plan": _serialize_row(plan) if plan is not None else None,
        "steps": steps,
        "artifacts": artifacts,
    }


@router.get(
    "/executions/{execution_id}/artifacts/download",
    response_class=FileResponse,
)
async def download_execution_artifacts(
    execution_id: uuid.UUID,
    current_user: CurrentUser,
    db: DbSession,
) -> FileResponse:
    result = await db.execute(
        select(Execution)
        .join(
            Conversation,
            Execution.conversation_id == Conversation.id,
        )
        .where(
            Execution.id == execution_id,
            Conversation.user_id == current_user.id,
        )
    )

    execution = result.scalar_one_or_none()

    if execution is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Execution not found.",
        )

    if execution.status != "completed":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Artifacts are available only after execution completes.",
        )

    try:
        output = json.loads(execution.output or "")
    except (json.JSONDecodeError, TypeError):
        output = None

    manifest = output.get("artifacts") if isinstance(output, dict) else None

    if not isinstance(manifest, dict):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Artifact integrity metadata is unavailable.",
        )

    storage_root = Path(
        os.environ.get(
            "FORGEGRAPH_ARTIFACTS_DIR",
            str(Path.cwd() / ".forgegraph-artifacts"),
        )
    ).resolve()

    archive_path = storage_root / f"{execution_id}.zip"

    if archive_path.is_symlink():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid artifact path.",
        )

    archive_path = archive_path.resolve()

    if not archive_path.is_relative_to(storage_root):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid artifact path.",
        )

    if not archive_path.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Artifact archive not found.",
        )

    try:
        verify_execution_artifact_archive(archive_path, manifest)
    except (ValueError, TypeError):
        logger.exception(
            "Artifact integrity verification failed | execution_id=%s",
            execution_id,
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Artifact archive failed integrity verification.",
        ) from None

    return FileResponse(
        path=archive_path,
        media_type="application/zip",
        filename=f"forgegraph-{execution_id}.zip",
    )
