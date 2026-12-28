
from enum import StrEnum


class SandboxState(StrEnum):
    PROVISIONING = "provisioning"
    READY = "ready"
    RUNNING = "running"
    STOPPING = "stopping"
    STOPPED = "stopped"
    FAILED = "failed"
    CLEANUP_PENDING = "cleanup_pending"
    REMOVED = "removed"


class InvalidSandboxTransition(ValueError):
    """Raised when a sandbox lifecycle transition is invalid."""


ALLOWED_TRANSITIONS: dict[SandboxState, frozenset[SandboxState]] = {
    SandboxState.PROVISIONING: frozenset({
        SandboxState.READY,
        SandboxState.FAILED,
        SandboxState.CLEANUP_PENDING,
    }),
    SandboxState.READY: frozenset({
        SandboxState.RUNNING,
        SandboxState.STOPPING,
        SandboxState.FAILED,
        SandboxState.CLEANUP_PENDING,
    }),
    SandboxState.RUNNING: frozenset({
        SandboxState.READY,
        SandboxState.STOPPING,
        SandboxState.FAILED,
    }),
    SandboxState.STOPPING: frozenset({
        SandboxState.STOPPED,
        SandboxState.FAILED,
    }),
    SandboxState.STOPPED: frozenset({
        SandboxState.CLEANUP_PENDING,
    }),
    SandboxState.FAILED: frozenset({
        SandboxState.CLEANUP_PENDING,
    }),
    SandboxState.CLEANUP_PENDING: frozenset({
        SandboxState.REMOVED,
    }),
    SandboxState.REMOVED: frozenset(),
}


def can_transition(
    current: SandboxState | str,
    target: SandboxState | str,
) -> bool:
    try:
        current_state = SandboxState(current)
        target_state = SandboxState(target)
    except ValueError:
        return False

    return target_state in ALLOWED_TRANSITIONS[current_state]


def transition_sandbox_state(
    current: SandboxState | str,
    target: SandboxState | str,
) -> SandboxState:
    try:
        current_state = SandboxState(current)
        target_state = SandboxState(target)
    except ValueError as exc:
        raise InvalidSandboxTransition(
            f"Unknown sandbox state: {exc}"
        ) from exc

    if current_state == target_state:
        return current_state

    if not can_transition(current_state, target_state):
        raise InvalidSandboxTransition(
            f"Invalid sandbox transition: "
            f"{current_state.value} -> {target_state.value}"
        )

    return target_state


def validate_sandbox_transition(
    current: SandboxState | str,
    target: SandboxState | str,
) -> None:
    transition_sandbox_state(current, target)
