from unittest.mock import AsyncMock

import pytest

from forgegraph_api.core import verification


@pytest.mark.parametrize(
    ("framework", "expected"),
    [
        ("pytest", ["python", "-m", "pytest"]),
        ("jest", ["npm", "test", "--", "--runInBand"]),
        ("vitest", ["npx", "vitest", "run"]),
        ("maven", ["mvn", "test"]),
        ("gradle", ["gradle", "test"]),
        ("go", ["go", "test", "./..."]),
        ("cargo", ["cargo", "test"]),
    ],
)
def test_build_command(framework, expected):
    assert verification._build_command(framework, None) == expected


@pytest.mark.parametrize(
    "path",
    [
        "../secret.py",
        "/etc/passwd",
        "C:\\Windows\\system.ini",
        "src\\..\\secret.py",
    ],
)
def test_build_command_rejects_unsafe_paths(path):
    with pytest.raises(ValueError):
        verification._build_command("pytest", path)


def test_go_rejects_individual_source_file():
    with pytest.raises(ValueError, match="package path"):
        verification._build_command("go", "main.go")


@pytest.mark.parametrize("framework", ["cargo", "maven", "gradle"])
def test_unsupported_individual_test_selection(framework):
    with pytest.raises(ValueError):
        verification._build_command(framework, "tests/example")


def test_unsupported_framework_rejected():
    with pytest.raises(ValueError):
        verification._build_command("unknown", None)


@pytest.mark.parametrize(
    ("exit_code", "stdout", "stderr", "expected"),
    [
        (0, "", "", "passed"),
        (1, "No module named requests", "", "dependency_error"),
        (1, "", "Module not found", "dependency_error"),
        (1, "", "command not found", "runtime_error"),
        (1, "", "SyntaxError", "syntax_error"),
        (1, "AssertionError", "", "assertion_failure"),
        (1, "", "timed out", "timeout"),
        (1, "", "Permission denied", "permission_error"),
        (1, "Some test failed", "", "test_failure"),
    ],
)
def test_classify_failure(exit_code, stdout, stderr, expected):
    assert (
        verification._classify_failure(
            exit_code,
            stdout,
            stderr,
        )
        == expected
    )


def test_bounded_output_truncates():
    value = "x" * (verification.MAX_OUTPUT_BYTES + 100)

    result = verification._bounded(value)

    assert len(result.encode("utf-8")) > verification.MAX_OUTPUT_BYTES
    assert result.endswith("[OUTPUT TRUNCATED]")
    truncated_payload = result.split("[OUTPUT TRUNCATED]")[0].rstrip("\n")
    assert len(truncated_payload.encode("utf-8")) == (verification.MAX_OUTPUT_BYTES)


def test_bounded_none_returns_empty():
    assert verification._bounded(None) == ""


@pytest.mark.asyncio
async def test_run_verification_passes(monkeypatch):
    execute = AsyncMock(
        return_value={
            "stdout": "2 passed",
            "stderr": "",
            "exit_code": 0,
        }
    )
    monkeypatch.setattr(
        verification.docker_sandbox_provider,
        "execute",
        execute,
    )

    result = await verification.run_verification(
        execution_id="execution-1",
        claim_generation=1,
        sandbox_id="sandbox-1",
        framework="pytest",
    )

    assert result["status"] == "passed"
    assert result["total"] == 1
    assert result["passed"] == 1
    assert result["failed"] == 0
    assert result["repair_required"] is False
    assert result["results"][0]["failure_type"] == "passed"

    execute.assert_awaited_once()


@pytest.mark.asyncio
async def test_run_verification_reports_test_failure(monkeypatch):
    monkeypatch.setattr(
        verification.docker_sandbox_provider,
        "execute",
        AsyncMock(
            return_value={
                "stdout": "AssertionError",
                "stderr": "",
                "exit_code": 1,
            }
        ),
    )

    result = await verification.run_verification(
        execution_id="execution-1",
        claim_generation=1,
        sandbox_id="sandbox-1",
        framework="pytest",
    )

    assert result["status"] == "failed"
    assert result["failed"] == 1
    assert result["repair_required"] is True
    assert result["results"][0]["failure_type"] == "assertion_failure"


@pytest.mark.asyncio
async def test_run_verification_handles_timeout(monkeypatch):
    async def timeout_execute(**kwargs):
        raise TimeoutError

    monkeypatch.setattr(
        verification.docker_sandbox_provider,
        "execute",
        timeout_execute,
    )

    result = await verification.run_verification(
        execution_id="execution-1",
        claim_generation=1,
        sandbox_id="sandbox-1",
        framework="pytest",
    )

    assert result["status"] == "failed"
    assert result["results"][0]["failure_type"] == "timeout"
    assert result["results"][0]["exit_code"] is None


@pytest.mark.asyncio
async def test_run_verification_rejects_invalid_timeout():
    with pytest.raises(ValueError):
        await verification.run_verification(
            execution_id="execution-1",
            claim_generation=1,
            sandbox_id="sandbox-1",
            framework="pytest",
            timeout_seconds=0,
        )


@pytest.mark.asyncio
async def test_run_verification_rejects_too_many_paths():
    paths = [f"tests/test_{index}.py" for index in range(31)]

    with pytest.raises(ValueError, match="Maximum"):
        await verification.run_verification(
            execution_id="execution-1",
            claim_generation=1,
            sandbox_id="sandbox-1",
            framework="pytest",
            test_paths=paths,
        )


@pytest.mark.asyncio
async def test_run_verification_deduplicates_test_paths(monkeypatch):
    execute = AsyncMock(
        return_value={
            "stdout": "passed",
            "stderr": "",
            "exit_code": 0,
        }
    )
    monkeypatch.setattr(
        verification.docker_sandbox_provider,
        "execute",
        execute,
    )

    result = await verification.run_verification(
        execution_id="execution-1",
        claim_generation=1,
        sandbox_id="sandbox-1",
        framework="pytest",
        test_paths=["tests/test_a.py", "tests/test_a.py"],
    )

    assert result["total"] == 1
    execute.assert_awaited_once()
