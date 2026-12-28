import pytest

from forgegraph_api.core.sandbox_lifecycle import (
    InvalidSandboxTransition,
    SandboxState,
    can_transition,
    transition_sandbox_state,
    validate_sandbox_transition,
)


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (SandboxState.PROVISIONING, SandboxState.READY),
        (SandboxState.PROVISIONING, SandboxState.FAILED),
        (SandboxState.READY, SandboxState.RUNNING),
        (SandboxState.RUNNING, SandboxState.READY),
        (SandboxState.RUNNING, SandboxState.STOPPING),
        (SandboxState.STOPPING, SandboxState.STOPPED),
        (SandboxState.STOPPED, SandboxState.CLEANUP_PENDING),
        (SandboxState.FAILED, SandboxState.CLEANUP_PENDING),
        (SandboxState.CLEANUP_PENDING, SandboxState.REMOVED),
    ],
)
def test_allowed_transitions(current, target):
    assert can_transition(current, target)
    assert transition_sandbox_state(current, target) == target
    assert validate_sandbox_transition(current, target) is None


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (SandboxState.PROVISIONING, SandboxState.RUNNING),
        (SandboxState.RUNNING, SandboxState.REMOVED),
        (SandboxState.STOPPED, SandboxState.READY),
        (SandboxState.REMOVED, SandboxState.PROVISIONING),
        (SandboxState.FAILED, SandboxState.RUNNING),
    ],
)
def test_invalid_transitions(current, target):
    assert not can_transition(current, target)

    with pytest.raises(InvalidSandboxTransition):
        transition_sandbox_state(current, target)


def test_same_state_transition_is_allowed():
    assert (
        transition_sandbox_state(
            SandboxState.READY,
            SandboxState.READY,
        )
        == SandboxState.READY
    )


@pytest.mark.parametrize("state", ["unknown", "", "invalid"])
def test_unknown_states_return_false(state):
    assert not can_transition(state, SandboxState.READY)


def test_unknown_state_raises_domain_exception():
    with pytest.raises(InvalidSandboxTransition):
        transition_sandbox_state("unknown", SandboxState.READY)
