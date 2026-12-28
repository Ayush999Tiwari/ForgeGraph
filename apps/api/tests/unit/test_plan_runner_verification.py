import pytest

from forgegraph_api.core.plan_runner import validate_verification_output


def make_report(commands):
    return {
        "verification_passed": True,
        "commands_executed": commands,
        "tests_passed": True,
        "build_passed": True,
        "acceptance_criteria_results": [],
        "summary": "All checks passed.",
    }


def observation(command, exit_code=0):
    return {
        "command": command,
        "result": {
            "exit_code": exit_code,
            "stdout": "passed",
            "stderr": "",
        },
    }


def reported(command, exit_code=0):
    return {
        "command": command,
        "exit_code": exit_code,
    }


def test_accepts_matching_successful_commands():
    commands = [["python", "-m", "pytest"]]

    validate_verification_output(
        make_report([reported("python -m pytest")]),
        [observation(commands[0])],
    )


def test_rejects_fabricated_command():
    with pytest.raises(RuntimeError, match="do not exactly match"):
        validate_verification_output(
            make_report([reported("python -m pytest")]),
            [observation(["python", "-m", "ruff"])],
        )


def test_rejects_missing_exit_code():
    with pytest.raises(RuntimeError, match="Actual command failed"):
        validate_verification_output(
            make_report([reported("python -m pytest")]),
            [
                {
                    "command": ["python", "-m", "pytest"],
                    "result": {"stdout": "passed", "stderr": ""},
                }
            ],
        )


def test_rejects_failed_actual_command():
    with pytest.raises(RuntimeError, match="Actual command failed"):
        validate_verification_output(
            make_report([reported("python -m pytest")]),
            [observation(["python", "-m", "pytest"], exit_code=1)],
        )


def test_rejects_failed_reported_command():
    with pytest.raises(RuntimeError, match="did not pass"):
        validate_verification_output(
            make_report([reported("python -m pytest", exit_code=1)]),
            [observation(["python", "-m", "pytest"])],
        )


def test_rejects_command_order_mismatch():
    actual = [
        observation(["python", "-m", "pytest"]),
        observation(["python", "-m", "ruff"]),
    ]
    reported_commands = [
        reported("python -m ruff"),
        reported("python -m pytest"),
    ]

    with pytest.raises(RuntimeError, match="do not exactly match"):
        validate_verification_output(
            make_report(reported_commands),
            actual,
        )


def test_accepts_duplicate_commands_when_actually_executed():
    actual = [
        observation(["python", "-m", "pytest"]),
        observation(["python", "-m", "pytest"]),
    ]
    reported_commands = [
        reported("python -m pytest"),
        reported("python -m pytest"),
    ]

    validate_verification_output(
        make_report(reported_commands),
        actual,
    )


def test_rejects_command_execution_error():
    actual = [
        {
            "command": ["python", "-m", "pytest"],
            "result": None,
            "error": "Sandbox unavailable",
        }
    ]

    with pytest.raises(RuntimeError, match="Sandbox command failed"):
        validate_verification_output(
            make_report([reported("python -m pytest")]),
            actual,
        )


def test_rejects_empty_actual_observations_for_code_mode():
    with pytest.raises(RuntimeError, match="no actual sandbox"):
        validate_verification_output(
            make_report([reported("python -m pytest")]),
            [],
        )


def test_rejects_non_explicit_verification_success():
    report = make_report([reported("python -m pytest")])
    report["verification_passed"] = False

    with pytest.raises(RuntimeError):
        validate_verification_output(
            report,
            [observation(["python", "-m", "pytest"])],
        )


def test_accepts_artifact_verification_without_commands():
    validate_verification_output(
        make_report([]),
        [],
        verification_mode="artifact",
    )


def test_rejects_artifact_verification_without_explicit_success():
    report = make_report([])
    report["verification_passed"] = False

    with pytest.raises(RuntimeError):
        validate_verification_output(
            report,
            [],
            verification_mode="artifact",
        )


def test_artifact_mode_still_validates_reported_commands():
    with pytest.raises(RuntimeError, match="no actual sandbox"):
        validate_verification_output(
            make_report([reported("python -m pytest")]),
            [],
            verification_mode="artifact",
        )


def test_artifact_mode_rejects_fabricated_commands():
    with pytest.raises(RuntimeError, match="do not exactly match"):
        validate_verification_output(
            make_report([reported("python -m pytest")]),
            [observation(["python", "-m", "ruff"])],
            verification_mode="artifact",
        )


def test_code_verification_still_requires_commands():
    with pytest.raises(RuntimeError, match="requires executed commands"):
        validate_verification_output(
            make_report([]),
            [],
            verification_mode="code",
        )


def test_rejects_unknown_verification_mode():
    with pytest.raises(ValueError, match="Unsupported verification mode"):
        validate_verification_output(
            make_report([]),
            [],
            verification_mode="unknown",
        )