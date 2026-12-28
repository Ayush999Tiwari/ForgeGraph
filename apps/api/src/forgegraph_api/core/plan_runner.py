
import asyncio
import json
import shlex
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from forgegraph_api.core.plan_execution import (
    NonRetryableStepError,
    claim_next_plan_step,
    complete_plan_step,
    fail_plan_step,
    get_dependency_outputs,
    persist_execution_plan,
    recover_stale_plan_steps,
)
from forgegraph_api.models.agent_plan import (
    ExecutionPlan,
    ExecutionPlanStep,
)

StepExecutor = Callable[
    [dict[str, Any]],
    Awaitable[dict[str, Any] | None],
]

MAX_VERIFICATION_COMMANDS = 100
MAX_STEP_ATTEMPTS = 3
VERIFICATION_MODES = {"artifact", "code"}

MAX_DEPENDENCY_CONTEXT_CHARS = 8_000
MAX_DEPENDENCY_SUMMARY_CHARS = 600
MAX_DEPENDENCY_PATHS = 40
MAX_DEPENDENCY_COMMANDS = 20


class ExecutionCancelled(Exception):
    """Raised when an execution is no longer running."""


async def update_plan_status(
    db: AsyncSession,
    plan_id: UUID,
) -> dict[str, Any]:
    async with db.begin():
        plan_result = await db.execute(
            select(ExecutionPlan)
            .where(ExecutionPlan.id == plan_id)
            .with_for_update()
        )
        plan = plan_result.scalar_one_or_none()

        if plan is None:
            raise ValueError("Execution plan not found.")

        result = await db.execute(
            select(ExecutionPlanStep.status).where(
                ExecutionPlanStep.plan_id == plan_id
            )
        )
        statuses = result.scalars().all()

        completed = statuses.count("completed")
        failed = statuses.count("failed")
        blocked = statuses.count("blocked")
        running = statuses.count("running")
        pending = statuses.count("pending")

        plan.total_steps = len(statuses)
        plan.completed_steps = completed

        if statuses and completed == len(statuses):
            plan.status = "completed"
        elif failed or blocked:
            plan.status = "failed"
        elif running or pending:
            plan.status = "running"
        else:
            plan.status = "failed"

        return {
            "plan_id": str(plan.id),
            "status": plan.status,
            "total_steps": len(statuses),
            "completed_steps": completed,
            "failed_steps": failed,
            "blocked_steps": blocked,
            "running_steps": running,
            "pending_steps": pending,
        }


async def get_failed_step_details(
    db: AsyncSession,
    plan_id: UUID,
) -> list[dict[str, Any]]:
    """
    Retrieve persisted errors for failed plan steps.

    This preserves the actual step-level exception instead of exposing
    only the generic plan status.
    """
    result = await db.execute(
        select(
            ExecutionPlanStep.step_key,
            ExecutionPlanStep.status,
            ExecutionPlanStep.attempt_count,
            ExecutionPlanStep.error_message,
        ).where(
            ExecutionPlanStep.plan_id == plan_id,
            ExecutionPlanStep.status == "failed",
        )
    )

    rows = result.mappings().all()

    return [
        {
            "step_key": row["step_key"],
            "status": row["status"],
            "attempt_count": row["attempt_count"],
            "error_message": row["error_message"],
        }
        for row in rows
    ]


def _build_code_verification_instructions() -> str:
    return """
MANDATORY CODE VERIFICATION REQUIREMENTS:

REPOSITORY INTELLIGENCE:
1. Cartograph is the sole authoritative source of repository information.
2. Use only the Cartograph evidence and project metadata supplied in the
   current execution context and completed dependency outputs.
3. Never inspect, discover, enumerate, or read repository files or manifests.
4. Never attempt to obtain repository information through workspace tools,
   shell commands, or alternative discovery mechanisms.
5. Do not infer the runtime, framework, package manager, test framework,
   build system, or project commands.
6. If required Cartograph evidence or project metadata is missing, report
   the exact missing information and fail verification.

COMMAND SELECTION:
7. Select verification commands only from commands explicitly supplied by
   Cartograph or established by completed dependency outputs.
8. Do not invent commands or guess project-specific command names.
9. Execute applicable commands using run_command.
10. Do not use run_command to inspect repository structure, manifests,
    configuration files, source files, or project metadata.
11. Run only checks supported by the supplied project metadata and
    permitted by the sandbox command policy.

RESULT VALIDATION:
12. Record every executed command and its actual exit code.
13. A command passes only when its observed exit code is zero.
14. Do not claim tests or builds passed without executing them.
15. If no applicable tests exist, explicitly report that, provided the
    supplied Cartograph metadata establishes that no applicable tests exist.
16. Return verification_passed=true only when all applicable checks pass.
17. Return verification_passed=false if an applicable check fails,
    cannot execute, or its result cannot be established.
18. Never fabricate command results.

For final verification, evaluate EVERY global acceptance criterion.

Return acceptance_criteria_results as a list containing:
- criterion: exact original criterion text
- passed: true only when supported by actual evidence
- evidence: concrete evidence supporting the result
- source_step_keys: completed dependency step keys supporting the evidence

REQUIRED VERIFICATION OUTPUT:
{
    "verification_passed": true,
    "commands_executed": [
        {
            "command": "pytest -q",
            "exit_code": 0
        }
    ],
    "tests_passed": true,
    "build_passed": true,
    "acceptance_criteria_results": [
        {
            "criterion": "Example criterion",
            "passed": true,
            "evidence": "Observed test output",
            "source_step_keys": ["step_test"]
        }
    ],
    "summary": "Verification results"
}

For failure, include:
{
    "verification_passed": false,
    "verification_error": "Explanation",
    "commands_executed": []
}

Do not mark a criterion passed based only on your own assertion.
""".strip()


def _build_artifact_verification_instructions() -> str:
    return """
MANDATORY ARTIFACT VERIFICATION REQUIREMENTS:

1. This is artifact/source-evidence verification, not code-test verification.
2. Use only the outputs of completed dependency steps and Cartograph evidence
   supplied in the execution context.
3. Evaluate generated reports, documentation, deliverables, and other
   explicitly supplied artifacts using their available evidence.
4. Do not independently inspect repository files, directories, manifests,
   source code, or workspace contents.
5. Do not use workspace tools or shell commands to discover repository facts.
6. Cartograph is the sole authoritative source for repository information.
7. Use actual source references, file paths, symbols, line references,
   report sections, or completed dependency outputs only when supplied.
8. Do not invent source references, line numbers, findings, or evidence.
9. Do not modify repository files during a read-only audit.
10. Do not execute tests or builds merely to satisfy this verification step.
11. If required evidence is missing, identify the exact evidence gap.
12. If a criterion cannot be established, set passed=false and explain why.
13. Return verification_passed=true only when all required criteria pass.
14. If you voluntarily execute a command, report it accurately. The runner
    will require its report to match actual sandbox command observations.

For final verification, evaluate EVERY global acceptance criterion.

Return acceptance_criteria_results as a list containing:
- criterion: exact original criterion text
- passed: true only when supported by evidence
- evidence: concrete source or dependency-output evidence
- source_step_keys: completed dependency step keys supporting the evidence

REQUIRED VERIFICATION OUTPUT:
{
    "verification_passed": true,
    "commands_executed": [],
    "acceptance_criteria_results": [
        {
            "criterion": "Example criterion",
            "passed": true,
            "evidence": "Finding documented in the audit report and supported by supplied evidence.",
            "source_step_keys": ["step_inspect"]
        }
    ],
    "summary": "Artifact verification results"
}

For failure, include:
{
    "verification_passed": false,
    "verification_error": "Explanation",
    "commands_executed": []
}

Do not mark a criterion passed based only on your own assertion.
""".strip()


def compact_dependency_outputs(
    dependency_outputs: dict[str, Any],
) -> dict[str, Any]:
    """
    Keep compact execution evidence from completed dependencies.

    Repository facts must come from Cartograph. This function deliberately
    does not propagate file-reading or directory-listing tool history.
    """
    compacted: dict[str, Any] = {}
    total_paths = 0
    total_commands = 0

    for step_key, output in dependency_outputs.items():
        if not isinstance(output, dict):
            continue

        changed_files: list[str] = []
        commands: list[dict[str, Any]] = []

        for tool in output.get("tools") or []:
            if not isinstance(tool, dict):
                continue

            name = tool.get("name")
            result = tool.get("result")

            if not isinstance(result, dict) or "error" in result:
                continue

            path = result.get("path")

            if name in {"write_file", "replace_in_file"} and path:
                if path not in changed_files:
                    changed_files.append(path)

            elif name == "run_command":
                if total_commands >= MAX_DEPENDENCY_COMMANDS:
                    continue

                commands.append(
                    {
                        "command": str(tool.get("command", ""))[:160],
                        "exit_code": result.get("exit_code"),
                    }
                )
                total_commands += 1

            # File-reading and directory-listing history is intentionally
            # excluded. Cartograph supplies repository intelligence.

        available_paths = max(
            0,
            MAX_DEPENDENCY_PATHS - total_paths,
        )

        kept_changed = changed_files[:available_paths]
        total_paths += len(kept_changed)

        item = {
            "summary": str(output.get("summary", ""))[
                :MAX_DEPENDENCY_SUMMARY_CHARS
            ],
            "changed_files": kept_changed,
            "commands": commands,
        }

        if "verification_passed" in output:
            item["verification_passed"] = output["verification_passed"]

        if "verification_evidence" in output:
            item["verification_evidence"] = output["verification_evidence"]

        if "acceptance_criteria_evidence" in output:
            item["acceptance_criteria_evidence"] = (
                output["acceptance_criteria_evidence"]
            )

        compacted[step_key] = item

    def serialized_size() -> int:
        return len(
            json.dumps(
                compacted,
                ensure_ascii=False,
                default=str,
            )
        )

    while serialized_size() > MAX_DEPENDENCY_CONTEXT_CHARS:
        summaries = [
            item
            for item in compacted.values()
            if item.get("summary")
        ]

        if summaries:
            for item in summaries:
                item["summary"] = item["summary"][
                    : len(item["summary"]) // 2
                ]
            continue

        removed_something = False

        # Preserve changed-file evidence before less important command history.
        for item in compacted.values():
            if item.get("commands"):
                item["commands"].pop()
                removed_something = True
                break

        if not removed_something:
            for item in compacted.values():
                if item.get("changed_files"):
                    item["changed_files"].pop()
                    removed_something = True
                    break

        if not removed_something:
            break

    return compacted


def build_step_instruction(
    step_data: dict[str, Any],
) -> str:
    dependencies = json.dumps(
        compact_dependency_outputs(
            step_data.get("dependency_outputs", {})
        ),
        ensure_ascii=False,
        separators=(",", ":"),
    )

    acceptance_criteria = json.dumps(
        step_data.get("acceptance_criteria", []),
        ensure_ascii=False,
        indent=2,
    )

    expected_files = json.dumps(
        step_data.get("expected_files", []),
        ensure_ascii=False,
        separators=(",", ":"),
    )

    previous_error = step_data.get("previous_error")

    repair_instructions = ""

    if previous_error:
        repair_instructions = f"""
REPAIR RETRY — ATTEMPT {step_data["attempt_count"]}:

Your previous attempt failed with this error:

{previous_error}

MANDATORY REPAIR PROCEDURE:
1. Analyze the previous failure and its available execution evidence.
2. Identify the most likely root cause using supplied Cartograph context,
   previous errors, and completed dependency outputs.
3. Do not inspect or discover repository files.
4. Do not call unavailable or hidden workspace tools.
5. If the failure reveals missing repository information, report the
   precise Cartograph evidence required instead of inspecting the workspace.
6. Correct the underlying issue using the supplied evidence.
7. Preserve existing functionality.
8. Run relevant checks again when required by this step, using only
   commands established by Cartograph metadata or dependency outputs.
9. Report actual command results and exit codes.
10. Never claim success without supporting evidence.
""".strip()

    verification_instructions = ""

    if step_data["type"] == "verify":
        verification_mode = step_data.get(
            "verification_mode",
            "code",
        )

        if verification_mode == "artifact":
            verification_instructions = (
                _build_artifact_verification_instructions()
            )
        elif verification_mode == "code":
            verification_instructions = (
                _build_code_verification_instructions()
            )
        else:
            raise ValueError(
                f"Unsupported verification mode: {verification_mode}"
            )

    return f"""
You are executing one step of a larger software engineering plan.

STEP ID: {step_data["step_key"]}
STEP TYPE: {step_data["type"]}
TITLE: {step_data["title"]}

VERIFICATION MODE:
{step_data.get("verification_mode") or "not_applicable"}

DESCRIPTION:
{step_data["description"]}

DEPENDENCIES:
{json.dumps(step_data.get("depends_on", []))}

EXPECTED FILES:
{expected_files}

OUTPUTS FROM COMPLETED DEPENDENCIES:
{dependencies}

GLOBAL ACCEPTANCE CRITERIA:
{acceptance_criteria}

MANDATORY ARCHITECTURAL RULES:

1. CARTOGRAPH IS THE SOLE SOURCE OF REPOSITORY INTELLIGENCE.

   Cartograph owns repository discovery and repository facts, including:
   - Repository structure and file inventory.
   - Frameworks, languages, runtimes, and dependencies.
   - Project configuration and manifests.
   - Entry points, modules, symbols, and imports.
   - Existing implementations and source-code context.
   - Test locations, test frameworks, and project verification metadata.
   - Dependency relationships and code impact information.

2. NEVER independently discover repository information.

   Do not:
   - Enumerate or list repository files or directories.
   - Read repository files to discover their contents.
   - Inspect project manifests or configuration files.
   - Discover runtimes, frameworks, dependencies, or test commands.
   - Use shell commands as a substitute for Cartograph.
   - Attempt to call unavailable or hidden workspace tools.

3. USE ONLY SUPPLIED EVIDENCE.

   Use Cartograph context, the current step description, expected files,
   and completed dependency outputs.

   Do not treat missing information as permission to inspect the workspace.

4. HANDLE MISSING EVIDENCE EXPLICITLY.

   If required repository information is absent:
   - Identify the exact missing fact or source evidence.
   - Explain why it is required for this step.
   - Do not guess or independently retrieve it.
   - Report the Cartograph context gap.

5. IMPLEMENT ONLY THE CURRENT STEP.

   Use supplied source context and the available editing tools.
   Preserve existing behavior and avoid unrelated changes.

6. VERIFICATION COMMANDS.

   Execute checks only when their commands are established by supplied
   Cartograph project metadata or completed dependency outputs.
   Do not infer commands from guessed runtimes or manifests.
   Report actual command results and exit codes.

7. EVIDENCE AND REPORTING.

   Never invent files, source references, symbols, test results,
   command outputs, or implementation details.
   Report changed files, commands executed, and actual results.
   If the step cannot be completed, explain the precise blocker.

{repair_instructions}

{verification_instructions}

Return a structured summary of your work.
""".strip()


def latest_observations(
    observations: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Keep the last run of each command, in first-run order."""
    latest: dict[str, Any] = {}

    for observation in observations:
        key = (
            json.dumps(observation.get("command"), default=str)
            if isinstance(observation, dict)
            else repr(observation)
        )
        latest[key] = observation

    return list(latest.values())


def validate_verification_output(
    output: dict[str, Any] | None,
    command_observations: list[dict[str, Any]] | None,
    verification_mode: str = "code",
) -> None:
    if verification_mode not in VERIFICATION_MODES:
        raise ValueError(
            f"Unsupported verification mode: {verification_mode}"
        )

    if not isinstance(output, dict):
        raise TypeError(
            "Verification failed: no structured verification report returned."
        )

    if output.get("verification_passed") is not True:
        raise RuntimeError(
            str(
                output.get(
                    "verification_error",
                    "Verification did not explicitly confirm success.",
                )
            )
        )

    reported_commands = output.get("commands_executed")

    if not isinstance(reported_commands, list):
        raise TypeError(
            "Verification failed: commands_executed must be a list."
        )

    if len(reported_commands) > MAX_VERIFICATION_COMMANDS:
        raise RuntimeError(
            "Verification failed: too many reported commands."
        )

    observations = command_observations

    if observations is None:
        observations = []

    if not isinstance(observations, list):
        raise TypeError("Invalid sandbox command observations.")

    if len(observations) > MAX_VERIFICATION_COMMANDS:
        raise RuntimeError(
            "Verification failed: too many actual sandbox commands."
        )

    # Artifact verification may legitimately have no commands.
    if not observations:
        if verification_mode == "artifact" and not reported_commands:
            return

        if verification_mode == "code":
            raise RuntimeError(
                "Verification failed: code verification requires executed "
                "commands; no actual sandbox command evidence exists."
            )

        raise RuntimeError(
            "Verification failed: no actual sandbox command evidence exists."
        )

    if not reported_commands:
        if verification_mode == "code":
            raise RuntimeError(
                "Verification failed: code verification requires executed "
                "commands."
            )

        raise RuntimeError(
            "Verification failed: reported commands and actual sandbox "
            "observations do not match."
        )

    actual_commands: list[tuple[str, ...]] = []

    for observation in latest_observations(observations):
        if not isinstance(observation, dict):
            raise TypeError("Invalid sandbox command observation.")

        if observation.get("error"):
            raise RuntimeError(
                f"Sandbox command failed: {observation['error']}"
            )

        command = observation.get("command")
        result = observation.get("result")

        if (
            not isinstance(command, list)
            or not command
            or not all(
                isinstance(part, str) and part
                for part in command
            )
        ):
            raise RuntimeError("Invalid actual command arguments.")

        if not isinstance(result, dict):
            raise TypeError("Missing actual sandbox result.")

        exit_code = result.get("exit_code")

        if (
            isinstance(exit_code, bool)
            or not isinstance(exit_code, int)
            or exit_code != 0
        ):
            raise RuntimeError(
                f"Actual command failed: {' '.join(command)} "
                f"(exit code: {exit_code})"
            )

        actual_commands.append(tuple(command))

    reported_args: list[tuple[str, ...]] = []

    latest_reported = {
        (
            str(item.get("command"))
            if isinstance(item, dict)
            else repr(item)
        ): item
        for item in reported_commands
    }

    for item in latest_reported.values():
        if not isinstance(item, dict):
            raise TypeError("Invalid reported command result.")

        command = item.get("command")
        exit_code = item.get("exit_code")

        if not isinstance(command, str) or not command.strip():
            raise TypeError("Reported command name is missing.")

        if (
            isinstance(exit_code, bool)
            or not isinstance(exit_code, int)
            or exit_code != 0
        ):
            raise RuntimeError(
                f"Reported command did not pass: {command}"
            )

        try:
            parsed = tuple(shlex.split(command))
        except ValueError as exc:
            raise RuntimeError(
                f"Malformed reported command: {command}"
            ) from exc

        if not parsed:
            raise RuntimeError("Empty reported command.")

        reported_args.append(parsed)

    if list(dict.fromkeys(reported_args)) != actual_commands:
        raise RuntimeError(
            "Verification failed: reported commands do not exactly match "
            "the actual sandbox command sequence."
        )


def validate_acceptance_criteria(
    criteria: list[str],
    output: dict[str, Any],
) -> None:
    if not criteria:
        raise RuntimeError(
            "Final verification requires global acceptance criteria."
        )

    results = output.get("acceptance_criteria_results")

    if not isinstance(results, list):
        raise TypeError(
            "Final verification must return acceptance_criteria_results."
        )

    if len(results) != len(criteria):
        raise RuntimeError(
            "Final verification did not evaluate every acceptance criterion."
        )

    result_map: dict[str, dict[str, Any]] = {}

    for item in results:
        if not isinstance(item, dict):
            raise TypeError("Invalid acceptance criterion result.")

        criterion = item.get("criterion")

        if not isinstance(criterion, str) or criterion in result_map:
            raise TypeError("Invalid or duplicate acceptance criterion.")

        result_map[criterion] = item

    if len(result_map) != len(criteria):
        raise RuntimeError(
            "Acceptance criterion results contain duplicates or missing items."
        )

    for criterion in criteria:
        result = result_map.get(criterion)

        if result is None:
            raise RuntimeError(
                f"Acceptance criterion was not evaluated: {criterion}"
            )

        if result.get("passed") is not True:
            raise RuntimeError(
                f"Acceptance criterion failed: {criterion}"
            )

        evidence = result.get("evidence")

        if not isinstance(evidence, str) or not evidence.strip():
            raise RuntimeError(
                f"Acceptance criterion has no evidence: {criterion}"
            )

        source_step_keys = result.get("source_step_keys")

        if (
            not isinstance(source_step_keys, list)
            or not source_step_keys
            or not all(
                isinstance(key, str) and key.strip()
                for key in source_step_keys
            )
        ):
            raise RuntimeError(
                f"Acceptance criterion has no valid source_step_keys: "
                f"{criterion}"
            )


def _build_verification_evidence(
    command_observations: list[dict[str, Any]],
) -> dict[str, Any]:
    commands = []

    for observation in command_observations:
        result = observation["result"]

        commands.append(
            {
                "argv": observation["command"],
                "exit_code": result["exit_code"],
                "stdout_truncated": result.get(
                    "stdout_truncated",
                    False,
                ),
                "stderr_truncated": result.get(
                    "stderr_truncated",
                    False,
                ),
            }
        )

    return {
        "verified": True,
        "command_count": len(commands),
        "commands": commands,
    }


async def run_execution_plan(
    db: AsyncSession,
    execution_id: UUID,
    plan_data: dict[str, Any],
    execute_step: StepExecutor,
    max_steps: int = 100,
) -> dict[str, Any]:
    if not 1 <= max_steps <= 500:
        raise ValueError("max_steps must be between 1 and 500.")

    plan = await persist_execution_plan(
        db=db,
        execution_id=execution_id,
        plan=plan_data,
    )

    plan_id = plan.id

    recovery = await recover_stale_plan_steps(
        db=db,
        plan_id=plan_id,
        stale_after_seconds=900,
        max_attempts=MAX_STEP_ATTEMPTS,
    )

    executed_steps = 0

    max_attempts_in_run = max_steps * MAX_STEP_ATTEMPTS

    while executed_steps < max_attempts_in_run:
        step = await claim_next_plan_step(db, plan_id)

        if step is None:
            break

        dependencies = step.dependencies or []

        dependency_outputs = await get_dependency_outputs(
            db=db,
            plan_id=plan_id,
            dependencies=dependencies,
        )

        is_final_verification = (
            step.step_key == "forgegraph-final-verification"
        )

        step_json = step.step_json or {}

        verification_mode = None

        if step.step_type == "verify":
            verification_mode = step_json.get(
                "verification_mode",
                "code",
            )

            if verification_mode not in VERIFICATION_MODES:
                raise RuntimeError(
                    f"Invalid persisted verification mode: "
                    f"{verification_mode}"
                )

        step_acceptance_criteria = (
            plan_data.get("acceptance_criteria", [])
            if is_final_verification
            else step_json.get("acceptance_criteria", [])
        )

        step_data = {
            "id": str(step.id),
            "step_key": step.step_key,
            "type": step.step_type,
            "title": step.title,
            "description": step.description,
            "depends_on": dependencies,
            "dependency_outputs": dependency_outputs,
            "attempt_count": step.attempt_count,
            "previous_error": step.error_message,
            "verification_mode": verification_mode,
            "acceptance_criteria": step_acceptance_criteria,
            "expected_files": step_json.get("expected_files", []),
        }

        step_data["instruction"] = build_step_instruction(step_data)

        step_id = step.id
        executed_steps += 1

        try:
            if (
                is_final_verification
                and not step_data["acceptance_criteria"]
            ):
                raise RuntimeError(
                    "Final verification requires global acceptance criteria."
                )

            output = await execute_step(step_data)

            if output is not None and not isinstance(output, dict):
                raise TypeError(
                    "Step executor must return a dictionary or None."
                )

            command_observations = []

            if isinstance(output, dict):
                command_observations = output.pop(
                    "_command_observations",
                    [],
                )

            if step_data["type"] == "verify":
                validate_verification_output(
                    output,
                    command_observations,
                    verification_mode=verification_mode or "code",
                )

                if is_final_verification:
                    criteria = step_data["acceptance_criteria"]

                    validate_acceptance_criteria(criteria, output)

                    completed_dependency_keys = set(dependency_outputs)

                    for result in output["acceptance_criteria_results"]:
                        invalid_sources = (
                            set(result["source_step_keys"])
                            - completed_dependency_keys
                        )

                        if invalid_sources:
                            raise RuntimeError(
                                "Acceptance criterion references unknown "
                                "or incomplete dependency steps: "
                                f"{sorted(invalid_sources)}"
                            )

                    output["acceptance_criteria_evidence"] = {
                        "total": len(criteria),
                        "passed": len(criteria),
                        "results": output.get(
                            "acceptance_criteria_results",
                            [],
                        ),
                    }

                output["verification_evidence"] = (
                    _build_verification_evidence(
                        latest_observations(command_observations)
                    )
                )

            await complete_plan_step(
                db=db,
                step_id=step_id,
                output=output,
            )

        except asyncio.CancelledError:
            raise

        except ExecutionCancelled:
            raise

        except (
            ValueError,
            TypeError,
            RuntimeError,
            OSError,
            TimeoutError,
            KeyError,
            SQLAlchemyError,
        ) as exc:
            await db.rollback()

            await fail_plan_step(
                db=db,
                step_id=step_id,
                error_message=f"{type(exc).__name__}: {exc}",
                max_attempts=MAX_STEP_ATTEMPTS,
                retryable=not isinstance(exc, NonRetryableStepError),
            )

    summary = await update_plan_status(db, plan_id)

    if summary["status"] != "completed":
        failed_step_details = await get_failed_step_details(
            db=db,
            plan_id=plan_id,
        )

        error_details = json.dumps(
            failed_step_details,
            ensure_ascii=False,
            indent=2,
            default=str,
        )

        raise RuntimeError(
            "Execution plan did not complete successfully: "
            f"status={summary['status']}, "
            f"pending={summary['pending_steps']}, "
            f"failed={summary['failed_steps']}, "
            f"blocked={summary['blocked_steps']}, "
            f"running={summary['running_steps']}. "
            f"Failed step details: {error_details}"
        )

    return {
        **summary,
        "recovery": recovery,
        "executed_in_this_run": executed_steps,
        "execution_id": str(execution_id),
    }
