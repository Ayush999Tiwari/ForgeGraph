from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from forgegraph_api.models.agent_plan import (
    ExecutionPlan,
    ExecutionPlanStep,
)


class NonRetryableStepError(RuntimeError):
    """Raised when retrying a step cannot reasonably recover it."""
def validate_dependency_graph(steps: list[dict[str, Any]]) -> None:
    dependencies = {step["id"]: set(step.get("depends_on", [])) for step in steps}

    completed: set[str] = set()

    while len(completed) < len(dependencies):
        ready = {
            step_id
            for step_id, required in dependencies.items()
            if step_id not in completed and required.issubset(completed)
        }

        if not ready:
            raise ValueError("Plan contains a dependency cycle.")

        completed.update(ready)


async def persist_execution_plan(
    db: AsyncSession,
    execution_id: UUID,
    plan: dict[str, Any],
) -> ExecutionPlan:
    steps = plan.get("steps")

    if not isinstance(steps, list) or not steps:
        raise TypeError("Plan must contain at least one step.")

    normalized_ids: set[str] = set()

    for step in steps:
        if not isinstance(step, dict):
            raise TypeError("Every plan step must be an object.")

        step_id = step.get("id")

        if not isinstance(step_id, str) or not step_id.strip():
            raise TypeError("Every step must have a non-empty id.")

        if step_id in normalized_ids:
            raise TypeError(f"Duplicate step id: {step_id}")

        normalized_ids.add(step_id)

        if not isinstance(step.get("type"), str):
            raise TypeError(f"Step {step_id} has an invalid type.")

        if not isinstance(step.get("title"), str):
            raise TypeError(f"Step {step_id} has an invalid title.")

        if not isinstance(step.get("description", ""), str):
            raise TypeError(f"Step {step_id} has an invalid description.")

        dependencies = step.get("depends_on", [])

        if not isinstance(dependencies, list) or not all(
            isinstance(dependency, str) for dependency in dependencies
        ):
            raise TypeError(f"Step {step_id} dependencies must be a list of strings.")

        if len(dependencies) != len(set(dependencies)):
            raise ValueError(f"Step {step_id} contains duplicate dependencies.")

    for step in steps:
        unknown = set(step.get("depends_on", [])) - normalized_ids

        if unknown:
            raise ValueError(
                f"Step {step['id']} has unknown dependencies: {sorted(unknown)}"
            )

    validate_dependency_graph(steps)

    result = await db.execute(
        select(ExecutionPlan)
        .where(ExecutionPlan.execution_id == execution_id)
        .with_for_update()
    )

    existing_plan = result.scalar_one_or_none()

    if existing_plan is not None:
        await db.commit()
        return existing_plan

    execution_plan = ExecutionPlan(
        execution_id=execution_id,
        status="pending",
        plan_json=plan,
        total_steps=len(steps),
        completed_steps=0,
    )

    db.add(execution_plan)
    await db.flush()

    for position, step in enumerate(steps):
        db.add(
            ExecutionPlanStep(
                plan_id=execution_plan.id,
                step_key=step["id"],
                position=position,
                step_type=step["type"],
                title=step["title"],
                description=step.get("description", ""),
                dependencies=step.get("depends_on", []),
                step_json=step,
                status="pending",
            )
        )

    await db.commit()

    # flush() already populated the generated ID.
    # Avoid refresh() because it starts another transaction.
    return execution_plan


async def claim_next_plan_step(
    db: AsyncSession,
    plan_id: UUID,
) -> ExecutionPlanStep | None:
    async with db.begin():
        plan_result = await db.execute(
            select(ExecutionPlan).where(ExecutionPlan.id == plan_id).with_for_update()
        )
        plan = plan_result.scalar_one_or_none()

        if plan is None:
            raise ValueError("Execution plan not found.")

        if plan.status in {"completed", "failed"}:
            return None

        result = await db.execute(
            select(ExecutionPlanStep)
            .where(
                ExecutionPlanStep.plan_id == plan_id,
                ExecutionPlanStep.status == "pending",
            )
            .order_by(ExecutionPlanStep.position)
            .with_for_update(skip_locked=True)
        )

        candidates = result.scalars().all()

        if not candidates:
            return None

        for step in candidates:
            dependencies = step.dependencies or []

            dependency_result = await db.execute(
                select(
                    ExecutionPlanStep.step_key,
                    ExecutionPlanStep.status,
                ).where(
                    ExecutionPlanStep.plan_id == plan_id,
                    ExecutionPlanStep.step_key.in_(dependencies),
                )
            )

            dependency_statuses = dict(dependency_result.all())

            if any(
                dependency_statuses.get(dependency) in {"failed", "blocked"}
                for dependency in dependencies
            ):
                step.status = "blocked"
                continue

            if not all(
                dependency_statuses.get(dependency) == "completed"
                for dependency in dependencies
            ):
                continue

            step.status = "running"
            step.attempt_count += 1
            step.started_at = datetime.now(UTC)
            plan.status = "running"

            return step

    return None


async def complete_plan_step(
    db: AsyncSession,
    step_id: UUID,
    output: dict[str, Any] | None = None,
) -> None:
    async with db.begin():
        result = await db.execute(
            select(ExecutionPlanStep)
            .where(ExecutionPlanStep.id == step_id)
            .with_for_update()
        )
        step = result.scalar_one_or_none()

        if step is None:
            raise ValueError("Plan step not found.")

        if step.status != "running":
            raise ValueError("Only running steps can be completed.")

        plan_result = await db.execute(
            select(ExecutionPlan)
            .where(ExecutionPlan.id == step.plan_id)
            .with_for_update()
        )
        plan = plan_result.scalar_one_or_none()

        if plan is None:
            raise ValueError("Execution plan not found.")

        step.status = "completed"
        step.output_json = output or {}
        step.completed_at = datetime.now(UTC)

        plan.completed_steps += 1

        if plan.completed_steps >= plan.total_steps:
            plan.completed_steps = plan.total_steps
            plan.status = "completed"


async def fail_plan_step(
    db: AsyncSession,
    step_id: UUID,
    error_message: str,
    max_attempts: int = 3,
    retryable: bool = True,
) -> None:
    if max_attempts < 1:
        raise ValueError("max_attempts must be at least 1.")

    async with db.begin():
        result = await db.execute(
            select(ExecutionPlanStep)
            .where(ExecutionPlanStep.id == step_id)
            .with_for_update()
        )
        step = result.scalar_one_or_none()

        if step is None:
            raise ValueError("Plan step not found.")

        if step.status != "running":
            raise ValueError("Only running steps can fail.")

        plan_result = await db.execute(
            select(ExecutionPlan)
            .where(ExecutionPlan.id == step.plan_id)
            .with_for_update()
        )
        plan = plan_result.scalar_one_or_none()

        if plan is None:
            raise ValueError("Execution plan not found.")

        retry = retryable and step.attempt_count < max_attempts

        step.status = "pending" if retry else "failed"
        step.error_message = error_message[:10000]
        step.completed_at = None if retry else datetime.now(UTC)
        step.started_at = None if retry else step.started_at

        plan.status = "running" if retry else "failed"


async def recover_stale_plan_steps(
    db: AsyncSession,
    plan_id: UUID,
    stale_after_seconds: int = 900,
    max_attempts: int = 3,
) -> dict[str, int]:
    if stale_after_seconds < 60:
        raise ValueError("stale_after_seconds must be at least 60.")

    if max_attempts < 1:
        raise ValueError("max_attempts must be at least 1.")

    cutoff = datetime.now(UTC) - timedelta(seconds=stale_after_seconds)

    recovered = 0
    failed = 0

    async with db.begin():
        result = await db.execute(
            select(ExecutionPlanStep)
            .where(
                ExecutionPlanStep.plan_id == plan_id,
                ExecutionPlanStep.status == "running",
                ExecutionPlanStep.started_at < cutoff,
            )
            .with_for_update(skip_locked=True)
        )

        stale_steps = result.scalars().all()

        for step in stale_steps:
            if step.attempt_count >= max_attempts:
                step.status = "failed"
                step.error_message = (
                    "Step exceeded maximum attempts after worker recovery."
                )
                step.completed_at = datetime.now(UTC)
                failed += 1
            else:
                step.status = "pending"
                step.started_at = None
                step.error_message = "Recovered after stale worker execution."
                recovered += 1

        if failed:
            plan_result = await db.execute(
                select(ExecutionPlan)
                .where(ExecutionPlan.id == plan_id)
                .with_for_update()
            )
            plan = plan_result.scalar_one_or_none()

            if plan is not None:
                plan.status = "failed"

    return {
        "recovered": recovered,
        "failed": failed,
    }


async def get_dependency_outputs(
    db: AsyncSession,
    plan_id: UUID,
    dependencies: list[str],
) -> dict[str, Any]:
    if not dependencies:
        return {}

    async with db.begin():
        result = await db.execute(
            select(
                ExecutionPlanStep.step_key,
                ExecutionPlanStep.output_json,
                ExecutionPlanStep.status,
            ).where(
                ExecutionPlanStep.plan_id == plan_id,
                ExecutionPlanStep.step_key.in_(dependencies),
            )
        )

        rows = result.all()

    outputs: dict[str, Any] = {}

    for step_key, output, status in rows:
        if status != "completed":
            raise ValueError(f"Dependency {step_key} has not completed.")

        outputs[step_key] = output or {}

    if len(outputs) != len(set(dependencies)):
        raise ValueError("One or more dependencies were not found.")

    return outputs
