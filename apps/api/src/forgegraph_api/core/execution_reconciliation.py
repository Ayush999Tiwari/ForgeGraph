
import asyncio
import logging
from datetime import UTC, datetime
from typing import Any

import docker
from sqlalchemy import select

from forgegraph_api.models.execution import Execution
from forgegraph_api.models.sandbox import Sandbox

logger = logging.getLogger(__name__)

MANAGED_LABEL = "forgegraph.managed"
EXECUTION_ID_LABEL = "forgegraph.execution_id"
CLAIM_GENERATION_LABEL = "forgegraph.claim_generation"


def _remove_orphaned_containers(
    active_generations: dict[str, int],
) -> dict[str, Any]:
    """Remove managed containers not owned by an active generation."""
    stats = {
        "discovered": 0,
        "preserved": 0,
        "removed": 0,
        "failed": 0,
    }

    existing_container_ids: set[str] = set()
    preserved_container_ids: set[str] = set()
    removed_container_ids: set[str] = set()
    failed_container_ids: set[str] = set()

    client = None

    try:
        client = docker.from_env()

        containers = client.containers.list(
            all=True,
            filters={"label": f"{MANAGED_LABEL}=true"},
        )

        stats["discovered"] = len(containers)

        for container in containers:
            container_id = container.id
            existing_container_ids.add(container_id)

            labels = container.labels or {}
            execution_id = labels.get(EXECUTION_ID_LABEL)
            generation_value = labels.get(CLAIM_GENERATION_LABEL)

            try:
                container_generation = int(generation_value)
            except (TypeError, ValueError):
                container_generation = None

            is_active_generation = (
                execution_id is not None
                and container_generation is not None
                and active_generations.get(execution_id)
                == container_generation
            )

            if is_active_generation:
                preserved_container_ids.add(container_id)
                stats["preserved"] += 1

                logger.info(
                    "ACTIVE SANDBOX PRESERVED | "
                    "container=%s | execution_id=%s | generation=%s",
                    container_id[:12],
                    execution_id,
                    container_generation,
                )
                continue

            try:
                logger.warning(
                    "ORPHAN SANDBOX REMOVAL STARTED | "
                    "container=%s | execution_id=%s | generation=%s",
                    container_id[:12],
                    execution_id,
                    container_generation,
                )

                container.remove(force=True, v=True)

                stats["removed"] += 1
                removed_container_ids.add(container_id)

                logger.warning(
                    "ORPHAN SANDBOX REMOVED | "
                    "container=%s | execution_id=%s | generation=%s",
                    container_id[:12],
                    execution_id,
                    container_generation,
                )

            except docker.errors.NotFound:
                stats["removed"] += 1
                removed_container_ids.add(container_id)

            except docker.errors.DockerException:
                stats["failed"] += 1
                failed_container_ids.add(container_id)

                logger.exception(
                    "ORPHAN SANDBOX REMOVAL FAILED | container=%s",
                    container_id[:12],
                )

        return {
            "stats": stats,
            "existing_container_ids": existing_container_ids,
            "preserved_container_ids": preserved_container_ids,
            "removed_container_ids": removed_container_ids,
            "failed_container_ids": failed_container_ids,
        }

    finally:
        if client is not None:
            client.close()


async def _reconcile_sandbox_records(
    session_factory: Any,
    active_generations: dict[str, int],
    existing_container_ids: set[str],
    preserved_container_ids: set[str],
    removed_container_ids: set[str],
    failed_container_ids: set[str],
) -> dict[str, int]:
    """Synchronize sandbox records with generation-specific Docker state."""
    stats = {
        "records_checked": 0,
        "records_removed": 0,
        "records_failed": 0,
        "cleanup_pending": 0,
    }

    async with session_factory() as db:
        result = await db.execute(select(Sandbox))
        sandboxes = result.scalars().all()

        now = datetime.now(UTC)

        for sandbox in sandboxes:
            stats["records_checked"] += 1

            if sandbox.status == "removed":
                continue

            execution_id = str(sandbox.execution_id)
            claim_generation = sandbox.claim_generation
            container_id = sandbox.container_id

            active_generation = active_generations.get(execution_id)

            is_active_generation = (
                active_generation is not None
                and active_generation == claim_generation
            )

            if is_active_generation:
                if container_id is None:
                    # Provisioning may not have created the container yet.
                    continue

                if container_id in preserved_container_ids:
                    continue

                sandbox.status = "failed"
                sandbox.error_message = (
                    "Active generation sandbox container was missing "
                    "or did not match its Docker generation labels."
                )
                stats["records_failed"] += 1

                logger.error(
                    "ACTIVE SANDBOX CONTAINER MISSING OR MISMATCHED | "
                    "execution_id=%s | generation=%s | sandbox_id=%s",
                    execution_id,
                    claim_generation,
                    sandbox.id,
                )
                continue

            # A failed Docker removal must remain retryable.
            if container_id in failed_container_ids:
                sandbox.status = "cleanup_pending"
                sandbox.error_message = (
                    "Docker container cleanup failed during reconciliation."
                )
                stats["cleanup_pending"] += 1
                continue

            # This record belongs to an inactive generation.
            # Never remove a container preserved for another generation.
            if (
                container_id is None
                or container_id in removed_container_ids
                or container_id not in existing_container_ids
                or container_id in preserved_container_ids
            ):
                sandbox.status = "removed"
                sandbox.removed_at = now
                sandbox.error_message = None
                stats["records_removed"] += 1

                logger.info(
                    "SANDBOX RECORD MARKED REMOVED | "
                    "sandbox_id=%s | execution_id=%s | generation=%s",
                    sandbox.id,
                    execution_id,
                    claim_generation,
                )

        await db.commit()

    return stats


async def reconcile_orphaned_sandboxes(
    session_factory: Any,
) -> dict[str, int]:
    """
    Reconcile Docker containers and persisted sandbox records.

    Only the container belonging to the currently active claim generation
    is preserved. All stale generations are cleaned up.
    """
    logger.warning("SANDBOX RECONCILIATION STARTED")

    async with session_factory() as db:
        result = await db.execute(
            select(
                Execution.id,
                Execution.claim_generation,
            ).where(
                Execution.status == "running"
            )
        )

        active_generations = {
            str(execution_id): claim_generation
            for execution_id, claim_generation in result.all()
        }

    logger.warning(
        "SANDBOX RECONCILIATION ACTIVE GENERATIONS | count=%s",
        len(active_generations),
    )

    try:
        docker_result = await asyncio.to_thread(
            _remove_orphaned_containers,
            active_generations,
        )

    except docker.errors.DockerException:
        logger.exception(
            "SANDBOX RECONCILIATION COULD NOT CONNECT TO DOCKER"
        )

        return {
            "discovered": 0,
            "preserved": 0,
            "removed": 0,
            "failed": 1,
            "records_checked": 0,
            "records_removed": 0,
            "records_failed": 0,
            "cleanup_pending": 0,
        }

    docker_stats = docker_result["stats"]

    record_stats = await _reconcile_sandbox_records(
        session_factory,
        active_generations,
        docker_result["existing_container_ids"],
        docker_result["preserved_container_ids"],
        docker_result["removed_container_ids"],
        docker_result["failed_container_ids"],
    )

    stats = {
        **docker_stats,
        **record_stats,
    }

    logger.warning(
        "SANDBOX RECONCILIATION FINISHED | "
        "discovered=%s | preserved=%s | removed=%s | failed=%s | "
        "records_checked=%s | records_removed=%s | "
        "records_failed=%s | cleanup_pending=%s",
        stats["discovered"],
        stats["preserved"],
        stats["removed"],
        stats["failed"],
        stats["records_checked"],
        stats["records_removed"],
        stats["records_failed"],
        stats["cleanup_pending"],
    )

    return stats
