import asyncio
import logging
import os
import re
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, ClassVar
from uuid import UUID, uuid4

import httpx
from arq import Retry
from arq.connections import RedisSettings
from forgegraph_api.core.config import settings
from forgegraph_api.core.execution_claims import (
    execution_reconciliation_lock,
)
from forgegraph_api.core.execution_logs import write_execution_log
from forgegraph_api.core.execution_orchestrator import process_execution
from forgegraph_api.core.execution_outbox_dispatcher import (
    outbox_dispatcher_loop,
)
from forgegraph_api.core.execution_reconciliation import (
    reconcile_orphaned_sandboxes,
)
from forgegraph_api.core.execution_recovery import recover_stale_executions
from forgegraph_api.core.github_auth import get_valid_github_access_token
from forgegraph_api.core.sandbox import (
    SandboxInfrastructureError,
    docker_sandbox_provider,
)
from forgegraph_api.core.startup_lock import startup_lock
from forgegraph_api.models.cartograph import (
    IndexedFile,
    RepositoryIndex,
)
from forgegraph_api.models.conversation import Conversation
from forgegraph_api.models.execution import Execution
from forgegraph_api.models.execution_attempt import ExecutionAttempt
from forgegraph_api.models.github_connection import GitHubConnection
from forgegraph_api.models.ingestion_job import IngestionJob
from forgegraph_api.models.project import Project
from forgegraph_api.models.repository import Repository
from litellm import APIConnectionError, RateLimitError, Timeout
from sqlalchemy import select, text, update
from sqlalchemy.exc import SQLAlchemyError

from forgegraph_worker.cartograph.embedding_pipeline import (
    generate_repository_embeddings,
)
from forgegraph_worker.cartograph.indexer import index_repository
from forgegraph_worker.cartograph.persistence import (
    persist_repository_index,
)
from forgegraph_worker.cartograph.scip_importer import (
    SCIPImportError,
    import_scip_index,
)
from forgegraph_worker.database import SessionLocal, close_database, engine
from forgegraph_worker.repository_ingestion import (
    RepositoryIngestionError,
    cleanup_repository_workspace,
    download_repository_snapshot,
    get_changed_repository_files,
)

logger = logging.getLogger(__name__)
MAX_EXECUTION_ATTEMPTS = 3
RETRY_DELAYS = {
    1: 5,
    2: 15,
}
RETRYABLE_EXCEPTIONS = (
    APIConnectionError,
    RateLimitError,
    Timeout,
    SandboxInfrastructureError,
)


async def startup(ctx: dict[str, Any]) -> None:
    worker_id = str(uuid4())
    process_id = os.getpid()
    started_at = datetime.now(UTC).isoformat()
    ctx["worker_id"] = worker_id
    ctx["process_id"] = process_id
    ctx["worker_started_at"] = started_at
    logger.warning(
        "FORGEGRAPH WORKER STARTUP INITIATED "
        "| worker_id=%s | process_id=%s | started_at=%s",
        worker_id,
        process_id,
        started_at,
    )
    try:
        async with engine.connect() as connection:
            await connection.execute(text("SELECT 1"))
        ctx["database_ready"] = True
        logger.warning(
            "WORKER DATABASE CONNECTION VERIFIED | worker_id=%s",
            worker_id,
        )
        async with (
            startup_lock(ctx["redis"]),
            execution_reconciliation_lock(engine),
        ):
            logger.warning(
                "WORKER STARTUP LOCK ACTIVE | worker_id=%s | renewable lease enabled",
                worker_id,
            )
            # Step 1: Recover executions interrupted by worker crashes.
            recovered = await recover_stale_executions(
                ctx["redis"],
                SessionLocal,
                timeout_seconds=settings.execution_timeout_seconds,
                worker_id=worker_id,
            )
            logger.warning(
                "WORKER STARTUP RECOVERY COMPLETED | worker_id=%s | enqueued=%s",
                worker_id,
                recovered,
            )
            # Step 2: Reconcile Docker containers and database records.
            logger.warning(
                "WORKER SANDBOX RECONCILIATION STARTED | worker_id=%s",
                worker_id,
            )
            sandbox_stats = await reconcile_orphaned_sandboxes(SessionLocal)
            logger.warning(
                "WORKER STARTUP SANDBOX RECONCILIATION COMPLETED "
                "| worker_id=%s | discovered=%s | preserved=%s "
                "| removed=%s | failed=%s | records_checked=%s "
                "| records_removed=%s | records_failed=%s "
                "| cleanup_pending=%s",
                worker_id,
                sandbox_stats["discovered"],
                sandbox_stats["preserved"],
                sandbox_stats["removed"],
                sandbox_stats["failed"],
                sandbox_stats["records_checked"],
                sandbox_stats["records_removed"],
                sandbox_stats["records_failed"],
                sandbox_stats["cleanup_pending"],
            )
        # Restore local state after distributed reconciliation finishes.
        restored_sandboxes = await docker_sandbox_provider.restore_states()
        logger.warning(
            "WORKER SANDBOX STATE RESTORATION COMPLETED | worker_id=%s | restored=%s",
            worker_id,
            restored_sandboxes,
        )
        logger.warning(
            "FORGEGRAPH WORKER STARTUP COMPLETED | worker_id=%s | process_id=%s",
            worker_id,
            process_id,
        )
        ctx["outbox_dispatcher_task"] = asyncio.create_task(
            outbox_dispatcher_loop(
                ctx["redis"],
                SessionLocal,
                worker_id=worker_id,
            ),
            name=f"outbox-dispatcher-{worker_id}",
        )
    except Exception:
        ctx["database_ready"] = False
        logger.exception(
            "WORKER STARTUP FAILED | worker_id=%s | process_id=%s",
            worker_id,
            process_id,
        )
        raise


async def shutdown(ctx: dict[str, Any]) -> None:
    worker_id = ctx.get("worker_id")
    process_id = ctx.get("process_id")
    logger.warning(
        "FORGEGRAPH WORKER SHUTDOWN INITIATED | worker_id=%s | process_id=%s",
        worker_id,
        process_id,
    )
    dispatcher_task = ctx.get("outbox_dispatcher_task")
    if dispatcher_task is not None:
        dispatcher_task.cancel()
        await asyncio.gather(
            dispatcher_task,
            return_exceptions=True,
        )
    try:
        await close_database()
    finally:
        logger.warning(
            "FORGEGRAPH WORKER SHUTDOWN COMPLETED | worker_id=%s | process_id=%s",
            worker_id,
            process_id,
        )


async def health_check(ctx: dict[str, Any]) -> dict[str, Any]:
    database_healthy = False
    try:
        async with SessionLocal() as session:
            await session.execute(text("SELECT 1"))
        database_healthy = True
    except SQLAlchemyError:
        logger.exception(
            "WORKER HEALTH CHECK DATABASE FAILED | worker_id=%s",
            ctx.get("worker_id"),
        )
    ctx["database_ready"] = database_healthy
    return {
        "status": "healthy" if database_healthy else "unhealthy",
        "worker": "forgegraph",
        "worker_id": ctx.get("worker_id"),
        "process_id": ctx.get("process_id"),
        "started_at": ctx.get("worker_started_at"),
        "database": database_healthy,
    }


async def _prepare_execution_workspace(
    db,
    execution_id: UUID,
    claim_generation: int,
    workspace: Path,
) -> None:
    """Resolve, pin and hydrate repositories for one execution generation."""
    workspace = workspace.resolve()
    workspace.mkdir(parents=True, exist_ok=True)
    execution_result = await db.execute(
        select(Execution).where(Execution.id == execution_id)
    )
    execution = execution_result.scalar_one_or_none()
    if execution is None:
        raise RuntimeError("Execution not found during workspace preparation.")
    conversation_result = await db.execute(
        select(Conversation).where(Conversation.id == execution.conversation_id)
    )
    conversation = conversation_result.scalar_one_or_none()
    if conversation is None:
        raise RuntimeError("Execution conversation no longer exists.")
    # No linked project: intentionally use an empty workspace.
    if conversation.project_id is None:
        if execution.repository_snapshot_manifest is None:
            execution.repository_snapshot_manifest = []
            await db.commit()
        await write_execution_log(
            db,
            execution_id,
            "execution.workspace_prepared",
            "Execution workspace prepared without a linked project.",
            details={
                "claim_generation": claim_generation,
                "repository_count": 0,
            },
            commit=True,
        )
        return
    project_result = await db.execute(
        select(Project).where(Project.id == conversation.project_id)
    )
    project = project_result.scalar_one_or_none()
    if project is None:
        raise RuntimeError("Conversation project no longer exists.")
    manifest = execution.repository_snapshot_manifest
    # Resolve repositories only when no manifest has been pinned yet.
    if manifest is None:
        repositories_result = await db.execute(
            select(Repository)
            .where(Repository.project_id == project.id)
            .order_by(
                Repository.created_at.asc(),
                Repository.id.asc(),
            )
        )
        repositories = list(repositories_result.scalars().all())
        # An empty project does not require GitHub authorization.
        if not repositories:
            execution.repository_snapshot_manifest = []
            await db.commit()
            await write_execution_log(
                db,
                execution_id,
                "execution.workspace_prepared",
                "Project has no connected repositories; workspace is empty.",
                details={
                    "claim_generation": claim_generation,
                    "repository_count": 0,
                },
                commit=True,
            )
            return
        github_result = await db.execute(
            select(GitHubConnection).where(GitHubConnection.user_id == project.user_id)
        )
        github_connection = github_result.scalar_one_or_none()
        if github_connection is None:
            raise RuntimeError(
                "GitHub account is not connected. Reconnect GitHub to "
                "execute against this project."
            )
        try:
            access_token = await get_valid_github_access_token(
                github_connection,
                db,
            )
        except (ValueError, httpx.HTTPError) as exc:
            raise RuntimeError(
                "GitHub authorization failed. Reconnect GitHub."
            ) from exc
        manifest = []
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(20.0, connect=10.0)
        ) as client:
            headers = {
                "Authorization": f"Bearer {access_token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            }
            for repository in repositories:
                if not repository.full_name or not repository.default_branch:
                    raise RuntimeError(
                        f"Repository metadata is incomplete: {repository.id}"
                    )
                response = await client.get(
                    "https://api.github.com/repos/"
                    f"{repository.full_name}/commits/"
                    f"{repository.default_branch}",
                    headers=headers,
                )
                if response.status_code != 200:
                    raise RuntimeError(
                        "Unable to pin repository commit for "
                        f"{repository.full_name}: HTTP {response.status_code}"
                    )
                commit_sha = response.json().get("sha")
                if (
                    not isinstance(commit_sha, str)
                    or len(commit_sha) not in {40, 64}
                    or any(
                        char not in "0123456789abcdef" for char in commit_sha.lower()
                    )
                ):
                    raise RuntimeError(
                        f"GitHub returned an invalid commit for {repository.full_name}."
                    )
                repository_slug = (
                    re.sub(
                        r"[^a-z0-9-]+",
                        "-",
                        repository.full_name.split("/")[-1].lower(),
                    ).strip("-")
                    or "repository"
                )
                manifest.append(
                    {
                        "repository_id": str(repository.id),
                        "full_name": repository.full_name,
                        "default_branch": repository.default_branch,
                        "commit_sha": commit_sha,
                        "directory": (f"{repository_slug}-{str(repository.id)[:8]}"),
                    }
                )
        # Persist all commit pins before downloading any repository.
        execution.repository_snapshot_manifest = manifest
        await db.commit()
        await write_execution_log(
            db,
            execution_id,
            "execution.repositories_pinned",
            "Repository commits pinned for this execution.",
            details={
                "claim_generation": claim_generation,
                "repositories": [
                    {
                        "repository_id": item["repository_id"],
                        "full_name": item["full_name"],
                        "commit_sha": item["commit_sha"],
                    }
                    for item in manifest
                ],
            },
            commit=True,
        )
    if not isinstance(manifest, list):
        raise TypeError("Execution repository manifest is invalid.")
    if not manifest:
        await write_execution_log(
            db,
            execution_id,
            "execution.workspace_prepared",
            "Project has no connected repositories; workspace is empty.",
            details={
                "claim_generation": claim_generation,
                "repository_count": 0,
            },
            commit=True,
        )
        return
    # Existing pinned manifests still need a valid GitHub token to download.
    github_result = await db.execute(
        select(GitHubConnection).where(GitHubConnection.user_id == project.user_id)
    )
    github_connection = github_result.scalar_one_or_none()
    if github_connection is None:
        raise RuntimeError(
            "GitHub account is not connected. Reconnect GitHub to execute "
            "against this project."
        )
    try:
        access_token = await get_valid_github_access_token(
            github_connection,
            db,
        )
    except (ValueError, httpx.HTTPError) as exc:
        raise RuntimeError("GitHub authorization failed. Reconnect GitHub.") from exc
    hydrated_repositories = []
    for item in manifest:
        if not isinstance(item, dict):
            raise TypeError("Invalid repository manifest entry.")
        repository_id = item.get("repository_id")
        full_name = item.get("full_name")
        default_branch = item.get("default_branch")
        commit_sha = item.get("commit_sha")
        directory = item.get("directory")
        if not all(
            isinstance(value, str) and value
            for value in (
                repository_id,
                full_name,
                default_branch,
                commit_sha,
                directory,
            )
        ):
            raise RuntimeError("Repository manifest entry is incomplete.")
        if len(commit_sha) not in {40, 64} or any(
            char not in "0123456789abcdef" for char in commit_sha.lower()
        ):
            raise RuntimeError(f"Invalid pinned commit SHA for {full_name}.")
        # Directory must be a single safe path component.
        if (
            Path(directory).name != directory
            or directory in {".", ".."}
            or "/" in directory
            or "\\" in directory
        ):
            raise RuntimeError("Unsafe repository workspace directory.")
        destination = (workspace / directory).resolve()
        if not destination.is_relative_to(workspace):
            raise RuntimeError("Repository destination escaped execution workspace.")
        # Make hydration idempotent within the same generation.
        # Never remove anything outside the validated workspace.
        if destination.exists():
            if destination.is_dir() and not destination.is_symlink():
                await asyncio.to_thread(shutil.rmtree, destination)
            else:
                raise RuntimeError(
                    f"Repository destination is not a safe directory: {directory}"
                )
        snapshot = await download_repository_snapshot(
            full_name=full_name,
            default_branch=default_branch,
            access_token=access_token,
            commit_sha=commit_sha,
            include_all_files=True,
        )
        try:
            snapshot_commit_sha = snapshot.get("commit_sha")
            source_path = Path(snapshot["source_path"]).resolve()
            if snapshot_commit_sha != commit_sha:
                raise RuntimeError(
                    f"Snapshot commit mismatch for {full_name}: "
                    f"expected {commit_sha}, got {snapshot_commit_sha}."
                )
            if not source_path.is_dir():
                raise RuntimeError(
                    f"Repository snapshot source does not exist: {full_name}"
                )
            await asyncio.to_thread(
                shutil.copytree,
                source_path,
                destination,
            )
        finally:
            await cleanup_repository_workspace(snapshot["workspace"])
        hydrated_repositories.append(
            {
                "repository_id": repository_id,
                "full_name": full_name,
                "commit_sha": commit_sha,
                "directory": directory,
                "file_count": snapshot.get("file_count"),
            }
        )
    await write_execution_log(
        db,
        execution_id,
        "execution.workspace_prepared",
        "Repository snapshots hydrated into execution workspace.",
        details={
            "claim_generation": claim_generation,
            "repository_count": len(hydrated_repositories),
            "repositories": hydrated_repositories,
        },
        commit=True,
    )


async def run_execution(
    ctx: dict[str, Any],
    execution_id: str,
) -> dict[str, Any]:
    worker_id = ctx.get("worker_id", "unknown")
    process_id = ctx.get("process_id")
    job_try = int(ctx.get("job_try", 1))

    try:
        parsed_execution_id = UUID(execution_id)
    except ValueError:
        logger.error(
            "WORKER RECEIVED INVALID EXECUTION ID | execution_id=%s | worker_id=%s",
            execution_id,
            worker_id,
        )
        return {
            "status": "error",
            "message": "Invalid execution ID.",
        }

    logger.warning(
        "WORKER EXECUTION JOB STARTED "
        "| execution_id=%s | worker_id=%s "
        "| process_id=%s | job_try=%s",
        parsed_execution_id,
        worker_id,
        process_id,
        job_try,
    )

    async with SessionLocal() as db:
        claim_generation: int | None = None

        def capture_claim_generation(generation: int) -> None:
            nonlocal claim_generation
            claim_generation = generation

        try:
            await write_execution_log(
                db,
                parsed_execution_id,
                "execution.worker_job_received",
                "Worker received execution job; execution claim is not yet confirmed",
                level="INFO",
                details={
                    "worker_id": worker_id,
                    "process_id": process_id,
                    "job_try": job_try,
                    "worker_started_at": ctx.get("worker_started_at"),
                },
                commit=True,
            )

            result = await process_execution(
                db,
                parsed_execution_id,
                SessionLocal,
                workspace_preparer=_prepare_execution_workspace,
                claim_generation_callback=capture_claim_generation,
            )

            await write_execution_log(
                db,
                parsed_execution_id,
                "execution.worker_finished",
                "Worker execution job returned.",
                level="INFO",
                details={
                    "worker_id": worker_id,
                    "process_id": process_id,
                    "job_try": job_try,
                    "result_status": (
                        result.get("status") if isinstance(result, dict) else None
                    ),
                },
                commit=True,
            )

            logger.warning(
                "WORKER EXECUTION JOB FINISHED "
                "| execution_id=%s | worker_id=%s "
                "| process_id=%s | job_try=%s | result=%s",
                parsed_execution_id,
                worker_id,
                process_id,
                job_try,
                result,
            )

            return result

        except RETRYABLE_EXCEPTIONS as exc:
            await db.rollback()

            if claim_generation is None:
                logger.error(
                    "EXECUTION RETRY ABORTED | execution_id=%s "
                    "| reason=missing_claim_generation",
                    parsed_execution_id,
                )
                raise

            now = datetime.now(UTC)
            delay = RETRY_DELAYS.get(job_try, 15)

            # Update only the attempt owned by this exact generation.
            attempt_result = await db.execute(
                update(ExecutionAttempt)
                .where(
                    ExecutionAttempt.execution_id == parsed_execution_id,
                    ExecutionAttempt.claim_generation == claim_generation,
                    ExecutionAttempt.status == "running",
                )
                .values(
                    status="failed",
                    finished_at=now,
                    error_message=str(exc)[:2000],
                )
                .returning(ExecutionAttempt.id)
            )

            attempt_id = attempt_result.scalar_one_or_none()

            if attempt_id is None:
                await db.rollback()

                logger.warning(
                    "EXECUTION RETRY SKIPPED | execution_id=%s "
                    "| generation=%s | reason=attempt_not_running",
                    parsed_execution_id,
                    claim_generation,
                )
                raise

            if job_try >= MAX_EXECUTION_ATTEMPTS:
                await db.commit()

                logger.error(
                    "EXECUTION RETRIES EXHAUSTED | execution_id=%s "
                    "| generation=%s | attempts=%s",
                    parsed_execution_id,
                    claim_generation,
                    job_try,
                )
                raise

            # Requeue only if this exact generation is still failed.
            retry_result = await db.execute(
                update(Execution)
                .where(
                    Execution.id == parsed_execution_id,
                    Execution.status == "failed",
                    Execution.claim_generation == claim_generation,
                )
                .values(
                    status="queued",
                    error_message=None,
                    started_at=None,
                    heartbeat_at=None,
                    completed_at=None,
                )
                .returning(Execution.id)
            )

            reset_id = retry_result.scalar_one_or_none()

            if reset_id is None:
                await db.rollback()

                logger.warning(
                    "EXECUTION RETRY SKIPPED | execution_id=%s "
                    "| generation=%s | reason=ownership_changed",
                    parsed_execution_id,
                    claim_generation,
                )
                raise

            # Attempt failure and execution requeue commit atomically.
            await db.commit()

            await write_execution_log(
                db,
                parsed_execution_id,
                "execution.retry_scheduled",
                "Transient failure detected; execution queued for retry.",
                level="WARNING",
                details={
                    "worker_id": worker_id,
                    "process_id": process_id,
                    "attempt": job_try,
                    "next_attempt": job_try + 1,
                    "max_attempts": MAX_EXECUTION_ATTEMPTS,
                    "attempt_id": str(attempt_id),
                    "claim_generation": claim_generation,
                    "retry_delay_seconds": delay,
                    "error_type": type(exc).__name__,
                    "error": str(exc)[:2000],
                },
                commit=True,
            )

            logger.warning(
                "EXECUTION RETRY SCHEDULED | execution_id=%s "
                "| generation=%s | attempt=%s/%s | delay=%s",
                parsed_execution_id,
                claim_generation,
                job_try,
                MAX_EXECUTION_ATTEMPTS,
                delay,
            )

            raise Retry(defer=delay) from exc


async def fail_ingestion(
    db,
    job: IngestionJob,
    message: str,
) -> dict:
    job.status = "failed"
    job.error_message = message
    job.completed_at = datetime.now(UTC)
    await db.commit()
    return {
        "status": "failed",
        "message": message,
    }


async def process_repository(
    ctx: dict,
    ingestion_job_id: str,
    repository_id: str,
) -> dict:
    workspace = None
    try:
        async with SessionLocal() as db:
            job_result = await db.execute(
                select(IngestionJob).where(IngestionJob.id == UUID(ingestion_job_id))
            )
            job = job_result.scalar_one_or_none()
            if job is None:
                return {
                    "status": "error",
                    "message": "Ingestion job not found.",
                }
            if job.status == "completed":
                return {"status": "already_completed"}
            repo_result = await db.execute(
                select(Repository).where(Repository.id == UUID(repository_id))
            )
            repository = repo_result.scalar_one_or_none()
            if repository is None:
                return await fail_ingestion(db, job, "Repository not found.")
            project_result = await db.execute(
                select(Project).where(Project.id == repository.project_id)
            )
            project = project_result.scalar_one_or_none()
            if project is None:
                return await fail_ingestion(db, job, "Project not found.")
            github_result = await db.execute(
                select(GitHubConnection).where(
                    GitHubConnection.user_id == project.user_id
                )
            )
            github_connection = github_result.scalar_one_or_none()
            if github_connection is None:
                return await fail_ingestion(db, job, "GitHub account is not connected.")
            try:
                access_token = await get_valid_github_access_token(
                    github_connection,
                    db,
                )
            except (ValueError, httpx.HTTPError):
                return await fail_ingestion(
                    db,
                    job,
                    "GitHub authorization failed. Reconnect GitHub.",
                )
            job.status = "running"
            job.current_stage = "validating_repository"
            job.progress = 10
            job.started_at = datetime.now(UTC)
            job.completed_at = None
            job.error_message = None
            await db.commit()
            try:
                async with httpx.AsyncClient(timeout=20.0) as client:
                    response = await client.get(
                        f"https://api.github.com/repos/{repository.full_name}",
                        headers={
                            "Authorization": f"Bearer {access_token}",
                            "Accept": "application/vnd.github+json",
                            "X-GitHub-Api-Version": "2022-11-28",
                        },
                    )
            except httpx.HTTPError:
                return await fail_ingestion(db, job, "Unable to contact GitHub API.")
            if response.status_code == 401:
                return await fail_ingestion(
                    db,
                    job,
                    "GitHub authorization expired. Reconnect GitHub.",
                )
            if response.status_code == 403:
                return await fail_ingestion(
                    db,
                    job,
                    "GitHub access denied or API rate limit exceeded.",
                )
            if response.status_code == 404:
                return await fail_ingestion(
                    db,
                    job,
                    "Repository not found or no longer accessible.",
                )
            if response.status_code != 200:
                return await fail_ingestion(
                    db,
                    job,
                    "GitHub repository validation failed.",
                )
            try:
                github_repo = response.json()
            except ValueError:
                return await fail_ingestion(
                    db,
                    job,
                    "GitHub returned an invalid repository response.",
                )
            if str(github_repo.get("id")) != repository.external_id:
                return await fail_ingestion(
                    db,
                    job,
                    "GitHub repository identity mismatch.",
                )
            default_branch = github_repo.get("default_branch")
            if not default_branch:
                return await fail_ingestion(
                    db,
                    job,
                    "GitHub repository default branch is unavailable.",
                )
            try:
                async with httpx.AsyncClient(timeout=20.0) as client:
                    commit_response = await client.get(
                        f"https://api.github.com/repos/{repository.full_name}/commits/{default_branch}",
                        headers={
                            "Authorization": f"Bearer {access_token}",
                            "Accept": "application/vnd.github+json",
                            "X-GitHub-Api-Version": "2022-11-28",
                        },
                    )
                if commit_response.status_code != 200:
                    return await fail_ingestion(
                        db,
                        job,
                        "Unable to resolve latest repository commit.",
                    )
                latest_commit_sha = commit_response.json().get("sha")
                if not latest_commit_sha:
                    return await fail_ingestion(
                        db,
                        job,
                        "GitHub returned an invalid commit response.",
                    )
            except (httpx.HTTPError, ValueError):
                return await fail_ingestion(
                    db,
                    job,
                    "Unable to resolve latest repository commit.",
                )
            previous_result = await db.execute(
                select(RepositoryIndex)
                .where(
                    RepositoryIndex.repository_id == repository.id,
                    RepositoryIndex.status == "completed",
                )
                .order_by(RepositoryIndex.created_at.desc())
                .limit(1)
            )
            previous_index = previous_result.scalar_one_or_none()
            if previous_index and previous_index.commit_sha == latest_commit_sha:
                job.current_stage = "completed"
                job.progress = 100
                job.status = "completed"
                job.commit_sha = latest_commit_sha
                job.completed_at = datetime.now(UTC)
                job.error_message = None
                await db.commit()
                return {
                    "status": "already_up_to_date",
                    "repository": repository.full_name,
                    "commit_sha": latest_commit_sha,
                    "index_id": str(previous_index.id),
                }
            job.current_stage = "downloading_snapshot"
            job.progress = 20
            await db.commit()
            try:
                snapshot = await download_repository_snapshot(
                    full_name=repository.full_name,
                    default_branch=default_branch,
                    access_token=access_token,
                )
                workspace = snapshot["workspace"]
            except (
                RepositoryIngestionError,
                httpx.HTTPError,
                OSError,
            ):
                return await fail_ingestion(
                    db,
                    job,
                    "Repository snapshot download failed.",
                )
            commit_sha = snapshot["commit_sha"]
            changed_paths = None
            previous_parsed_files = None
            if previous_index:
                try:
                    changed_files = await get_changed_repository_files(
                        full_name=repository.full_name,
                        base_commit=previous_index.commit_sha,
                        head_commit=commit_sha,
                        access_token=access_token,
                    )
                    changed_paths = list(
                        dict.fromkeys(
                            changed_files["added"]
                            + changed_files["modified"]
                            + changed_files["renamed"]
                        )
                    )
                    previous_files_result = await db.execute(
                        select(IndexedFile).where(
                            IndexedFile.index_id == previous_index.id
                        )
                    )
                    previous_indexed_files = list(previous_files_result.scalars())
                    if len(previous_indexed_files) != previous_index.file_count:
                        changed_paths = None
                    else:
                        previous_parsed_files = []
                        for indexed_file in previous_indexed_files:
                            imports = indexed_file.imports_json or []
                            if len(imports) != indexed_file.import_count:
                                previous_parsed_files = None
                                changed_paths = None
                                break
                            previous_parsed_files.append(
                                {
                                    "file_path": indexed_file.file_path,
                                    "language": indexed_file.language,
                                    "has_syntax_errors": (
                                        indexed_file.has_syntax_errors
                                    ),
                                    "symbol_count": indexed_file.symbol_count,
                                    "import_count": indexed_file.import_count,
                                    "imports": imports,
                                    "symbols": [],
                                }
                            )
                except (
                    RepositoryIngestionError,
                    httpx.HTTPError,
                    SQLAlchemyError,
                ):
                    changed_paths = None
                    previous_parsed_files = None
            if snapshot.get("scip_index_path"):
                # SCIP references span the full repository snapshot. Reparse
                # every source file so definitions and byte offsets are
                # resolved against current Cartograph AST symbols and text.
                changed_paths = None
                previous_parsed_files = None

            job.current_stage = "indexing"
            job.progress = 40
            job.commit_sha = commit_sha
            await db.commit()
            try:
                index_result = await index_repository(
                    source_root=snapshot["source_path"],
                    changed_paths=changed_paths,
                    previous_parsed_files=previous_parsed_files,
                )
            except (
                ValueError,
                OSError,
                RuntimeError,
                TypeError,
                KeyError,
            ):
                return await fail_ingestion(
                    db,
                    job,
                    "Cartograph repository indexing failed.",
                )
            scip_index_path = snapshot.get("scip_index_path")
            scip_index_error = snapshot.get("scip_index_error")
            if scip_index_error:
                index_result["scip_metadata"] = {
                    "status": "rejected",
                    "reason": str(scip_index_error)[:500],
                }
            elif scip_index_path:
                try:
                    index_result["scip_metadata"] = import_scip_index(
                        scip_index_path,
                        index_result["parsed_files"],
                    )
                except SCIPImportError as exc:
                    index_result["scip_metadata"] = {
                        "status": "rejected",
                        "reason": str(exc)[:500],
                    }
                if index_result["scip_metadata"]["status"] == "imported":
                    summary = index_result["summary"]
                    summary["symbols"] = sum(
                        file.get("symbol_count", len(file.get("symbols", [])))
                        for file in index_result["parsed_files"]
                    )
                    all_references = [
                        reference
                        for file in index_result["parsed_files"]
                        for reference in file.get("references", [])
                    ]
                    summary["symbol_references"] = len(all_references)
                    summary["resolved_symbol_references"] = sum(
                        reference.get("resolution_status") == "resolved"
                        for reference in all_references
                    )
            else:
                index_result["scip_metadata"] = {"status": "not_provided"}

            summary = index_result["summary"]
            job.current_stage = "generating_embeddings"
            job.progress = 70
            await db.commit()
            try:
                embeddings_by_file = await asyncio.to_thread(
                    generate_repository_embeddings,
                    index_result["changed_parsed_files"],
                )
            except (
                ValueError,
                RuntimeError,
                TypeError,
                OSError,
            ):
                return await fail_ingestion(
                    db,
                    job,
                    "Code embedding generation failed.",
                )
            embedding_count = sum(
                len(file_embeddings) for file_embeddings in embeddings_by_file.values()
            )
            job.current_stage = "persisting"
            job.progress = 85
            await db.commit()
            try:
                index_id = await persist_repository_index(
                    db=db,
                    repository_id=repository.id,
                    commit_sha=commit_sha,
                    index_result=index_result,
                    embeddings_by_file=embeddings_by_file,
                )
            except SQLAlchemyError:
                await db.rollback()
                return await fail_ingestion(
                    db,
                    job,
                    "Failed to persist Cartograph index into PostgreSQL.",
                )
            job.current_stage = "completed"
            job.progress = 100
            job.status = "partial" if summary["failed_files"] else "completed"
            job.completed_at = datetime.now(UTC)
            if summary["failed_files"]:
                job.error_message = (
                    f"Indexing completed with "
                    f"{summary['failed_files']} file(s) skipped."
                )
            else:
                job.error_message = None
            await db.commit()
            return {
                "status": job.status,
                "repository": repository.full_name,
                "commit_sha": commit_sha,
                "index_id": str(index_id),
                "summary": summary,
                "dependency_count": index_result["dependency_graph"]["edge_count"],
                "embedding_count": embedding_count,
                "incremental": (
                    changed_paths is not None and previous_parsed_files is not None
                ),
            }
    finally:
        if workspace is not None:
            await cleanup_repository_workspace(workspace)


class WorkerSettings:
    functions: ClassVar[list] = [
        health_check,
        process_repository,
        run_execution,
    ]
    redis_settings = RedisSettings.from_dsn(
        os.getenv("REDIS_URL", "redis://localhost:6379/0")
    )
    on_startup = startup
    on_shutdown = shutdown
    max_jobs = int(os.getenv("WORKER_MAX_JOBS", "5"))
    job_timeout = 1800
    keep_result = 3600
    max_tries = MAX_EXECUTION_ATTEMPTS
    retry_jobs = True