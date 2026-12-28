import asyncio
import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

import docker
from docker.errors import DockerException, ImageNotFound, NotFound
from docker.models.containers import Container
from sqlalchemy import select

from forgegraph_api.core.config import settings
from forgegraph_api.core.database import SessionLocal
from forgegraph_api.core.sandbox_lifecycle import (
    SandboxState,
    transition_sandbox_state,
)
from forgegraph_api.models.sandbox import Sandbox

logger = logging.getLogger(__name__)

SANDBOX_WORKSPACE = "/workspace"
IDLE_COMMAND = ["sh", "-c", "while true; do sleep 3600; done"]

RUNTIME_IMAGES = {
    "python": "python:3.12-slim",
    "node": "node:22-bookworm-slim",
    "java": "eclipse-temurin:21-jdk",
    "go": "golang:1.24",
    "rust": "rust:1.85-slim",
}


class SandboxError(Exception):
    """Base exception for sandbox operations."""


class SandboxInfrastructureError(SandboxError):
    """Raised when Docker infrastructure operations fail."""


class SandboxTimeoutError(SandboxError):
    """Raised when a sandbox command exceeds its timeout."""


@dataclass(frozen=True, slots=True)
class SandboxHandle:
    container_id: str
    execution_id: uuid.UUID
    claim_generation: int
    runtime_profile: str = "python"


class SandboxProvider(Protocol):
    async def create(
        self,
        execution_id: uuid.UUID,
        workspace: Path,
        claim_generation: int,
        runtime_profile: str = "python",
    ) -> SandboxHandle: ...

    async def execute(
        self,
        sandbox_id: str,
        command: list[str],
        *,
        timeout_seconds: int = 60,
    ) -> dict[str, object]: ...

    async def stop_execution(
        self,
        execution_id: uuid.UUID,
        claim_generation: int,
    ) -> None: ...

    async def destroy(self, sandbox_id: str) -> None: ...

    async def transition(
        self,
        sandbox_id: str,
        target: SandboxState,
    ) -> SandboxState: ...

    async def restore_states(self) -> int: ...

    def get_state(self, sandbox_id: str) -> SandboxState | None: ...


class DockerSandboxProvider:
    RUNTIME_IMAGES = RUNTIME_IMAGES

    def __init__(
        self,
        *,
        image: str = "python:3.12-slim",
        memory_limit: str = "512m",
        nano_cpus: int = 1_000_000_000,
        pids_limit: int = 128,
        tmpfs_size: str = "64m",
        max_output_bytes: int = 1_000_000,
    ) -> None:
        self.image = image
        # Python runs in the prebuilt image (pytest and dependencies baked in),
        # because the sandbox has no network at run time.
        self.RUNTIME_IMAGES = {**RUNTIME_IMAGES, "python": image}
        self.memory_limit = memory_limit
        self.nano_cpus = nano_cpus
        self.pids_limit = pids_limit
        self.tmpfs_size = tmpfs_size
        self.max_output_bytes = max_output_bytes
        self._client: docker.DockerClient | None = None
        self._states: dict[str, SandboxState] = {}

    @property
    def client(self) -> docker.DockerClient:
        if self._client is None:
            self._client = docker.from_env()
        return self._client

    def get_state(self, sandbox_id: str) -> SandboxState | None:
        return self._states.get(sandbox_id)

    async def restore_states(self) -> int:
        async with SessionLocal() as session:
            result = await session.execute(
                select(Sandbox).where(
                    Sandbox.container_id.is_not(None),
                    Sandbox.status != SandboxState.REMOVED.value,
                )
            )

            sandboxes = result.scalars().all()
            restored = 0

            for sandbox in sandboxes:
                try:
                    state = SandboxState(sandbox.status)
                except ValueError:
                    logger.error(
                        "Invalid persisted sandbox state | "
                        "sandbox_id=%s | status=%s",
                        sandbox.id,
                        sandbox.status,
                    )
                    continue

                if sandbox.container_id is None:
                    continue

                self._states[sandbox.container_id] = state
                restored += 1

        logger.info(
            "SANDBOX STATE RESTORATION COMPLETED | restored=%s",
            restored,
        )
        return restored

    async def _create_sandbox_record(
        self,
        execution_id: uuid.UUID,
        claim_generation: int,
    ) -> uuid.UUID:
        async with SessionLocal() as session:
            sandbox = Sandbox(
                execution_id=execution_id,
                claim_generation=claim_generation,
                status=SandboxState.PROVISIONING.value,
            )
            session.add(sandbox)
            await session.commit()
            await session.refresh(sandbox)
            return sandbox.id

    async def _update_sandbox_record(
        self,
        record_id: uuid.UUID,
        *,
        container_id: str | None = None,
        status: SandboxState | None = None,
        error_message: str | None = None,
    ) -> None:
        async with SessionLocal() as session:
            sandbox = await session.get(Sandbox, record_id)

            if sandbox is None:
                raise SandboxError(
                    f"Sandbox database record not found: {record_id}"
                )

            if container_id is not None:
                sandbox.container_id = container_id

            if status is not None:
                sandbox.status = status.value

            if error_message is not None:
                sandbox.error_message = error_message[:2000]

            if status == SandboxState.REMOVED:
                sandbox.removed_at = datetime.now(UTC)

            await session.commit()

    async def transition(
        self,
        sandbox_id: str,
        target: SandboxState,
    ) -> SandboxState:
        async with SessionLocal() as session:
            result = await session.execute(
                select(Sandbox).where(
                    Sandbox.container_id == sandbox_id
                )
            )
            sandbox = result.scalar_one_or_none()

            if sandbox is None:
                raise SandboxError(
                    f"Unknown sandbox lifecycle: {sandbox_id}"
                )

            current = SandboxState(sandbox.status)
            new_state = transition_sandbox_state(current, target)
            sandbox.status = new_state.value

            if new_state == SandboxState.REMOVED:
                sandbox.removed_at = datetime.now(UTC)

            await session.commit()

        self._states[sandbox_id] = new_state

        if new_state != current:
            logger.info(
                "SANDBOX LIFECYCLE TRANSITION | sandbox=%s | %s -> %s",
                sandbox_id[:12],
                current.value,
                new_state.value,
            )

        return new_state

    def _ensure_image(self, image: str) -> None:
        try:
            self.client.images.get(image)
        except ImageNotFound:
            if image.startswith("forgegraph-"):
                raise SandboxError(
                    f"Sandbox image {image} is not built. Run: docker build "
                    f"-f infra/sandbox/python.Dockerfile -t {image} infra/sandbox"
                ) from None

            logger.info("Pulling sandbox image: %s", image)
            self.client.images.pull(image)

    async def create(
        self,
        execution_id: uuid.UUID,
        workspace: Path,
        claim_generation: int,
        runtime_profile: str = "python",
    ) -> SandboxHandle:
        if claim_generation < 1:
            raise ValueError("Claim generation must be positive.")

        runtime_profile = runtime_profile.strip().lower()

        if runtime_profile not in self.RUNTIME_IMAGES:
            raise ValueError(
                f"Unsupported runtime profile: {runtime_profile}. "
                f"Supported profiles: {', '.join(self.RUNTIME_IMAGES)}"
            )

        image = self.RUNTIME_IMAGES[runtime_profile]
        workspace = workspace.resolve()

        if not workspace.is_dir():
            raise SandboxError("Execution workspace does not exist.")

        record_id = await self._create_sandbox_record(
            execution_id,
            claim_generation,
        )

        logger.info(
            "SANDBOX PROVISIONING | execution=%s | generation=%s | "
            "runtime=%s | image=%s",
            execution_id,
            claim_generation,
            runtime_profile,
            image,
        )

        handle: SandboxHandle | None = None

        try:
            handle = await asyncio.to_thread(
                self._create_container,
                execution_id,
                workspace,
                claim_generation,
                runtime_profile,
                image,
            )

            self._states[handle.container_id] = SandboxState.PROVISIONING

            await self._update_sandbox_record(
                record_id,
                container_id=handle.container_id,
            )

            await self.transition(
                handle.container_id,
                SandboxState.READY,
            )

            return handle

        except Exception as exc:
            try:
                await self._update_sandbox_record(
                    record_id,
                    container_id=(
                        handle.container_id if handle is not None else None
                    ),
                    status=SandboxState.FAILED,
                    error_message=str(exc),
                )
            except Exception:
                logger.exception(
                    "Failed to persist sandbox provisioning failure | "
                    "execution_id=%s | generation=%s",
                    execution_id,
                    claim_generation,
                )

            if handle is not None:
                self._states[handle.container_id] = SandboxState.FAILED

            if isinstance(exc, DockerException):
                logger.exception(
                    "Sandbox provisioning failed | execution_id=%s | "
                    "generation=%s",
                    execution_id,
                    claim_generation,
                )
                raise SandboxInfrastructureError(
                    f"Could not create Docker sandbox: {exc}"
                ) from exc

            raise

    def _create_container(
        self,
        execution_id: uuid.UUID,
        workspace: Path,
        claim_generation: int,
        runtime_profile: str,
        image: str,
    ) -> SandboxHandle:
        self._ensure_image(image)

        container: Container = self.client.containers.run(
            image=image,
            command=IDLE_COMMAND,
            name=f"forgegraph-{execution_id.hex}-g{claim_generation}",
            detach=True,
            init=True,
            working_dir=SANDBOX_WORKSPACE,
            volumes={
                str(workspace): {
                    "bind": SANDBOX_WORKSPACE,
                    "mode": "rw",
                }
            },
            network_disabled=True,
            read_only=True,
            tmpfs={
                "/tmp": f"rw,noexec,nosuid,size={self.tmpfs_size}",
            },
            mem_limit=self.memory_limit,
            nano_cpus=self.nano_cpus,
            pids_limit=self.pids_limit,
            cap_drop=["ALL"],
            security_opt=["no-new-privileges:true"],
            labels={
                "forgegraph.execution_id": str(execution_id),
                "forgegraph.claim_generation": str(claim_generation),
                "forgegraph.runtime_profile": runtime_profile,
                "forgegraph.managed": "true",
            },
        )

        logger.info(
            "Created sandbox container %s | execution=%s | "
            "runtime=%s | generation=%s",
            container.short_id,
            execution_id,
            runtime_profile,
            claim_generation,
        )

        return SandboxHandle(
            container_id=container.id,
            execution_id=execution_id,
            claim_generation=claim_generation,
            runtime_profile=runtime_profile,
        )

    async def execute(
        self,
        sandbox_id: str,
        command: list[str],
        *,
        timeout_seconds: int = 60,
    ) -> dict[str, object]:
        if not command or not all(
            isinstance(part, str) and part and "\x00" not in part
            for part in command
        ):
            raise ValueError("Command must be a non-empty list of strings.")

        if not 1 <= timeout_seconds <= 300:
            raise ValueError("Timeout must be between 1 and 300 seconds.")

        await self.transition(sandbox_id, SandboxState.RUNNING)

        try:
            result = await asyncio.wait_for(
                asyncio.to_thread(
                    self._execute_command,
                    sandbox_id,
                    command,
                ),
                timeout=timeout_seconds,
            )

            await self.transition(sandbox_id, SandboxState.READY)
            return result

        except TimeoutError as exc:
            logger.warning("Sandbox command timed out: %s", sandbox_id)
            await self.transition(sandbox_id, SandboxState.STOPPING)

            try:
                await self._stop_container(sandbox_id)
            except DockerException:
                logger.exception(
                    "Failed to stop timed-out sandbox: %s",
                    sandbox_id,
                )
                await self.transition(sandbox_id, SandboxState.FAILED)
                raise

            await self.transition(sandbox_id, SandboxState.STOPPED)

            raise SandboxTimeoutError(
                f"Command exceeded {timeout_seconds} seconds."
            ) from exc

        except DockerException as exc:
            await self.transition(sandbox_id, SandboxState.FAILED)
            raise SandboxInfrastructureError(
                f"Docker command execution failed: {exc}"
            ) from exc

        except Exception:
            current = self.get_state(sandbox_id)

            if current == SandboxState.RUNNING:
                await self.transition(
                    sandbox_id,
                    SandboxState.FAILED,
                )
            raise

    def _execute_command(
        self,
        sandbox_id: str,
        command: list[str],
    ) -> dict[str, object]:
        container = self.client.containers.get(sandbox_id)

        result = container.exec_run(
            cmd=command,
            workdir=SANDBOX_WORKSPACE,
            stdout=True,
            stderr=True,
            demux=True,
        )

        stdout, stderr = result.output or (None, None)

        stdout_text = stdout.decode(
            "utf-8", errors="replace"
        ) if stdout else ""

        stderr_text = stderr.decode(
            "utf-8", errors="replace"
        ) if stderr else ""

        stdout_truncated = len(stdout_text.encode("utf-8")) > self.max_output_bytes
        stderr_truncated = len(stderr_text.encode("utf-8")) > self.max_output_bytes

        stdout_text = stdout_text.encode("utf-8")[
            :self.max_output_bytes
        ].decode("utf-8", errors="ignore")

        stderr_text = stderr_text.encode("utf-8")[
            :self.max_output_bytes
        ].decode("utf-8", errors="ignore")

        return {
            "exit_code": result.exit_code,
            "stdout": stdout_text,
            "stderr": stderr_text,
            "stdout_truncated": stdout_truncated,
            "stderr_truncated": stderr_truncated,
        }

    async def _stop_container(self, sandbox_id: str) -> None:
        try:
            await asyncio.to_thread(
                self._stop_container_sync,
                sandbox_id,
            )
        except NotFound:
            logger.info("Sandbox container already removed: %s", sandbox_id)
        except DockerException:
            logger.exception(
                "Failed to stop sandbox container %s",
                sandbox_id,
            )
            raise

    def _stop_container_sync(self, sandbox_id: str) -> None:
        container = self.client.containers.get(sandbox_id)

        if container.status == "running":
            container.stop(timeout=5)

    async def stop_execution(
        self,
        execution_id: uuid.UUID,
        claim_generation: int,
    ) -> None:
        try:
            await asyncio.to_thread(
                self._stop_execution_sync,
                execution_id,
                claim_generation,
            )
        except DockerException as exc:
            raise SandboxInfrastructureError(
                f"Could not stop execution sandbox: {exc}"
            ) from exc

    def _stop_execution_sync(
        self,
        execution_id: uuid.UUID,
        claim_generation: int,
    ) -> None:
        containers = self.client.containers.list(
            all=True,
            filters={
                "label": [
                    f"forgegraph.execution_id={execution_id}",
                    f"forgegraph.claim_generation={claim_generation}",
                    "forgegraph.managed=true",
                ]
            },
        )

        for container in containers:
            if container.status == "running":
                container.stop(timeout=5)

            logger.info(
                "Stopped sandbox for execution %s | generation=%s | "
                "container=%s",
                execution_id,
                claim_generation,
                container.short_id,
            )

    async def destroy(self, sandbox_id: str) -> None:
        try:
            await asyncio.to_thread(
                self._destroy_container,
                sandbox_id,
            )
        except NotFound:
            logger.info(
                "Sandbox container already removed: %s",
                sandbox_id,
            )
        except DockerException as exc:
            raise SandboxInfrastructureError(
                f"Could not destroy sandbox: {exc}"
            ) from exc

    def _destroy_container(self, sandbox_id: str) -> None:
        container = self.client.containers.get(sandbox_id)

        if container.status == "running":
            container.stop(timeout=5)

        container.remove(force=True)
        logger.info("Destroyed sandbox container %s", sandbox_id)


docker_sandbox_provider = DockerSandboxProvider(
    image=settings.sandbox_image,
    memory_limit=settings.sandbox_memory_limit,
    nano_cpus=settings.sandbox_nano_cpus,
    pids_limit=settings.sandbox_pids_limit,
    tmpfs_size=settings.sandbox_tmpfs_size,
)