import asyncio
import logging
import shlex
from pathlib import PurePosixPath, PureWindowsPath
from typing import Any

from forgegraph_api.core.sandbox import docker_sandbox_provider

logger = logging.getLogger(__name__)

MAX_TEST_COMMANDS = 30
MAX_TEST_TIMEOUT = 300
MAX_OUTPUT_BYTES = 100_000

TEST_COMMANDS = {
    "pytest": ["python", "-m", "pytest"],
    "jest": ["npm", "test", "--", "--runInBand"],
    "vitest": ["npx", "vitest", "run"],
    "maven": ["mvn", "test"],
    "gradle": ["gradle", "test"],
    "go": ["go", "test", "./..."],
    "cargo": ["cargo", "test"],
}


def _safe_relative_path(value: str) -> str:
    path = PurePosixPath(value.replace("\\", "/"))

    windows_path = PureWindowsPath(value)

    if (
        path.is_absolute()
        or windows_path.is_absolute()
        or bool(windows_path.drive)
        or not path.parts
        or ".." in path.parts
        or any(part in {"", "."} for part in path.parts)
    ):
        raise ValueError(f"Unsafe test path: {value}")

    return path.as_posix()


def _bounded(value: str | None) -> str:
    if not value:
        return ""

    encoded = value.encode("utf-8", errors="replace")

    if len(encoded) <= MAX_OUTPUT_BYTES:
        return value

    return (
        encoded[:MAX_OUTPUT_BYTES].decode("utf-8", errors="replace")
        + "\n[OUTPUT TRUNCATED]"
    )


def _classify_failure(
    exit_code: int,
    stdout: str,
    stderr: str,
) -> str:
    combined = f"{stdout}\n{stderr}".lower()

    if exit_code == 0:
        return "passed"

    if "no module named" in combined or "module not found" in combined:
        return "dependency_error"

    if "command not found" in combined or "not recognized" in combined:
        return "runtime_error"

    if "syntaxerror" in combined or "syntax error" in combined:
        return "syntax_error"

    if "assertionerror" in combined or "assertion failed" in combined:
        return "assertion_failure"

    if "timeout" in combined or "timed out" in combined:
        return "timeout"

    if "permission denied" in combined:
        return "permission_error"

    return "test_failure"


def _build_command(
    framework: str,
    test_path: str | None,
) -> list[str]:
    if framework not in TEST_COMMANDS:
        raise ValueError(f"Unsupported test framework: {framework}")

    command = list(TEST_COMMANDS[framework])

    if test_path:
        safe_path = _safe_relative_path(test_path)

        if framework == "go":
            # Go test accepts package paths, not arbitrary source files.
            if safe_path.endswith(".go"):
                raise ValueError("Go test requires a package path, not a .go file.")
            command.append(safe_path)

        elif framework == "cargo":
            raise ValueError(
                "Cargo tests are package-wide; individual test-file "
                "selection is not supported."
            )

        elif framework == "maven":
            raise ValueError(
                "Maven test selection requires configured test class names."
            )

        elif framework == "gradle":
            raise ValueError("Gradle test selection requires configured test filters.")

        else:
            command.append(safe_path)

    return command


async def run_verification(
    *,
    execution_id: str,
    claim_generation: int,
    sandbox_id: str,
    framework: str,
    test_paths: list[str] | None = None,
    timeout_seconds: int = 120,
) -> dict[str, Any]:
    """
    Execute regression tests in an existing execution sandbox.

    The sandbox must already belong to this execution and generation.
    Commands are constructed from a fixed framework allowlist.
    """

    if not 1 <= timeout_seconds <= MAX_TEST_TIMEOUT:
        raise ValueError(f"timeout_seconds must be between 1 and {MAX_TEST_TIMEOUT}")

    test_paths = list(dict.fromkeys(test_paths or []))

    if len(test_paths) > MAX_TEST_COMMANDS:
        raise ValueError(f"Maximum {MAX_TEST_COMMANDS} test paths allowed.")

    if framework not in TEST_COMMANDS:
        raise ValueError(f"Unsupported test framework: {framework}")

    if not test_paths:
        commands = [_build_command(framework, None)]
    else:
        commands = [_build_command(framework, path) for path in test_paths]

    results = []

    for command in commands:
        try:
            result = await asyncio.wait_for(
                docker_sandbox_provider.execute(
                    execution_id=execution_id,
                    claim_generation=claim_generation,
                    sandbox_id=sandbox_id,
                    command=command,
                    timeout_seconds=timeout_seconds,
                ),
                timeout=timeout_seconds + 10,
            )

            stdout = _bounded(result.get("stdout", ""))
            stderr = _bounded(result.get("stderr", ""))
            exit_code = result.get("exit_code")

            if not isinstance(exit_code, int):
                raise TypeError("Sandbox returned an invalid exit code.")

            results.append(
                {
                    "command": shlex.join(command),
                    "exit_code": exit_code,
                    "status": ("passed" if exit_code == 0 else "failed"),
                    "failure_type": _classify_failure(
                        exit_code,
                        stdout,
                        stderr,
                    ),
                    "stdout": stdout,
                    "stderr": stderr,
                }
            )

        except TimeoutError:
            results.append(
                {
                    "command": shlex.join(command),
                    "exit_code": None,
                    "status": "failed",
                    "failure_type": "timeout",
                    "stdout": "",
                    "stderr": "Verification exceeded its timeout.",
                }
            )

        except Exception:
            logger.exception(
                "Verification command failed for execution %s",
                execution_id,
            )
            raise

    passed = sum(item["status"] == "passed" for item in results)

    failed = len(results) - passed

    return {
        "status": ("passed" if failed == 0 else "failed"),
        "total": len(results),
        "passed": passed,
        "failed": failed,
        "results": results,
        "repair_required": failed > 0,
    }