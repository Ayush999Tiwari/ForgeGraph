import json
import logging
import re
from typing import Any
from uuid import uuid4

logger = logging.getLogger(__name__)

MAX_STEPS = 30
MAX_DEPENDENCIES_PER_STEP = 15
MAX_FILES_PER_STEP = 50
MAX_ACCEPTANCE_CRITERIA = 20
MAX_TEXT_LENGTH = 2000
MAX_STEP_ID_LENGTH = 100

STEP_ID_PATTERN = re.compile(r"^[a-zA-Z0-9_-]+$")

ALLOWED_STEP_TYPES = {
    "inspect",
    "design",
    "implement",
    "modify",
    "test",
    "verify",
    "document",
    "review",
}

ALLOWED_RISK_LEVELS = {"low", "medium", "high", "critical"}
VERIFICATION_MODES = {"artifact", "code"}
CODE_WORK_STEP_TYPES = {"implement", "modify", "test"}


class PlanValidationError(ValueError):
    """Raised when an AI-generated execution plan is invalid."""


def _text(value: Any, field: str) -> str:
    if not isinstance(value, str):
        raise PlanValidationError(f"{field} must be a string.")

    value = value.strip()

    if not value or len(value) > MAX_TEXT_LENGTH:
        raise PlanValidationError(
            f"{field} must contain 1-{MAX_TEXT_LENGTH} characters."
        )

    return value


STEP_TYPE_SYNONYMS = {
    "analysis": "inspect",
    "analyze": "inspect",
    "analyse": "inspect",
    "inspection": "inspect",
    "implementation": "implement",
    "modification": "modify",
    "testing": "test",
    "verification": "verify",
    "documentation": "document",
}

# First match wins, looking at the words of the step ID, then the description.
STEP_TYPE_KEYWORDS = {
    "verify": {"verify", "verification", "validate", "confirm"},
    "test": {"test", "tests", "testing"},
    "inspect": {
        "inspect", "analyze", "analyse", "read", "locate", "identify",
        "explore", "examine", "investigate", "find", "audit",
    },
    "review": {"review"},
    "design": {"design", "plan"},
    "document": {"document", "documentation", "readme"},
    "modify": {"modify", "update", "fix", "refactor", "change", "remove"},
    "implement": {"implement", "add", "create", "build", "write"},
}


def _step_type(raw_step: dict[str, Any]) -> Any:
    """Read a step's type, filling it in when the model left it out."""
    value = raw_step.get("type") or raw_step.get("step_type")

    if isinstance(value, str):
        value = value.strip().lower()
        return STEP_TYPE_SYNONYMS.get(value, value)

    if value is not None:
        return value

    for field in ("id", "title", "description"):
        words = re.findall(r"[a-z]+", str(raw_step.get(field) or "").lower())

        # Leading words carry the action: "fix the login test" is a fix.
        for word in words[:4]:
            for step_type, keywords in STEP_TYPE_KEYWORDS.items():
                if word in keywords:
                    logger.warning("Plan step had no type; using %s", step_type)
                    return step_type

    # Unknown work is treated as code work, which demands real verification.
    logger.warning("Plan step had no type; using implement")
    return "implement"


def _text(value: Any, field: str) -> str:
    if not isinstance(value, str):
        raise PlanValidationError(f"{field} must be a string.")

    value = value.strip()

    if not value or len(value) > MAX_TEXT_LENGTH:
        raise PlanValidationError(
            f"{field} must contain 1-{MAX_TEXT_LENGTH} characters."
        )

    return value


def _boolean(value: Any, field: str, default: bool) -> bool:
    if value is None:
        return default

    if not isinstance(value, bool):
        raise PlanValidationError(f"{field} must be a boolean.")

    return value


def _step_id(value: Any, position: int) -> str:
    if value is None:
        value = f"step_{position}"

    if not isinstance(value, str):
        raise PlanValidationError(f"Step {position} ID must be a string.")

    value = value.strip()

    if (
        not value
        or len(value) > MAX_STEP_ID_LENGTH
        or not STEP_ID_PATTERN.fullmatch(value)
    ):
        raise PlanValidationError(f"Step {position} has an invalid ID.")

    return value


def _string_list(
    value: Any,
    field: str,
    maximum: int,
) -> list[str]:
    if not isinstance(value, list) or len(value) > maximum:
        raise PlanValidationError(
            f"{field} must be a list with at most {maximum} items."
        )

    return list(dict.fromkeys(_text(item, field) for item in value))


def _acceptance_list(value: Any, field: str) -> list[str]:
    """Like _string_list, but trims extra criteria instead of failing the plan."""
    if isinstance(value, list) and len(value) > MAX_ACCEPTANCE_CRITERIA:
        logger.warning(
            "%s had %s items; keeping the first %s",
            field,
            len(value),
            MAX_ACCEPTANCE_CRITERIA,
        )
        value = value[:MAX_ACCEPTANCE_CRITERIA]

    return _string_list(value, field, MAX_ACCEPTANCE_CRITERIA)


def validate_dependency_graph(
    steps: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Validate dependencies and return steps in topological order."""

    step_ids = {step["id"] for step in steps}

    for step in steps:
        dependencies = step["depends_on"]

        unknown_dependencies = [
            dependency
            for dependency in dependencies
            if dependency not in step_ids
        ]

        if unknown_dependencies:
            raise PlanValidationError(
                f"Step {step['id']} has unknown dependencies: "
                f"{unknown_dependencies}"
            )

        if step["id"] in dependencies:
            raise PlanValidationError(
                f"Step {step['id']} cannot depend on itself."
            )

    completed: set[str] = set()
    ordered: list[dict[str, Any]] = []

    while len(completed) < len(steps):
        ready = [
            step
            for step in steps
            if step["id"] not in completed
            and set(step["depends_on"]).issubset(completed)
        ]

        if not ready:
            raise PlanValidationError("Plan contains a dependency cycle.")

        for step in ready:
            ordered.append(step)
            completed.add(step["id"])

    return ordered


def validate_plan(
    raw_plan: dict[str, Any],
    *,
    available_files: set[str] | None = None,
) -> dict[str, Any]:
    """Normalize and validate an AI-generated execution plan."""

    if not isinstance(raw_plan, dict):
        raise PlanValidationError("Plan must be a JSON object.")

    raw_steps = raw_plan.get("steps")

    if not isinstance(raw_steps, list) or not raw_steps:
        raise PlanValidationError("Plan must contain at least one step.")

    if len(raw_steps) > MAX_STEPS:
        raise PlanValidationError(
            f"Plan cannot contain more than {MAX_STEPS} steps."
        )

    step_types = [
        _step_type(step) if isinstance(step, dict) else None for step in raw_steps
    ]

    has_code_work = any(
        isinstance(step_type, str) and step_type in CODE_WORK_STEP_TYPES
        for step_type in step_types
    )

    default_verification_mode = "code" if has_code_work else "artifact"

    plan_id = str(uuid4())
    normalized_steps: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for position, raw_step in enumerate(raw_steps, start=1):
        if not isinstance(raw_step, dict):
            raise PlanValidationError(f"Step {position} must be an object.")

        step_id = _step_id(raw_step.get("id"), position)

        if step_id in seen_ids:
            raise PlanValidationError(f"Duplicate step ID: {step_id}")

        seen_ids.add(step_id)

        step_type = step_types[position - 1]

        if (
            not isinstance(step_type, str)
            or step_type not in ALLOWED_STEP_TYPES
        ):
            raise PlanValidationError(f"Unsupported step type: {step_type}")

        dependencies = _string_list(
            raw_step.get("depends_on") or [],
            f"step {step_id}.depends_on",
            MAX_DEPENDENCIES_PER_STEP,
        )

        files = _string_list(
            raw_step.get("expected_files") or [],
            f"step {step_id}.expected_files",
            MAX_FILES_PER_STEP,
        )

        if (
            available_files is not None
            and step_type in {"modify", "test", "verify", "review"}
        ):
            unknown = [
                path for path in files if path not in available_files
            ]

            if unknown:
                logger.info(
                    "Plan references files not present in snapshot: %s",
                    unknown,
                )

        description = _text(
            raw_step.get("description") or raw_step.get("title"),
            f"step {step_id}.description",
        )

        # Small models often omit criteria; the description is then the goal.
        acceptance = _acceptance_list(
            raw_step.get("acceptance_criteria") or [description],
            f"step {step_id}.acceptance_criteria",
        )

        if not acceptance:
            raise PlanValidationError(
                f"Step {step_id} must have at least one acceptance criterion."
            )

        verification_mode = None

        if step_type == "verify":
            verification_mode = raw_step.get(
                "verification_mode",
                default_verification_mode,
            )

            if (
                not isinstance(verification_mode, str)
                or verification_mode not in VERIFICATION_MODES
            ):
                raise PlanValidationError(
                    f"Step {step_id} has an invalid verification_mode. "
                    "Expected 'artifact' or 'code'."
                )

        normalized_steps.append(
            {
                "id": step_id,
                "position": position,
                "type": step_type,
                "description": description,
                "depends_on": dependencies,
                "expected_files": files,
                "acceptance_criteria": acceptance,
                "requires_approval": _boolean(
                    raw_step.get("requires_approval"),
                    f"step {step_id}.requires_approval",
                    False,
                ),
                "verification_required": _boolean(
                    raw_step.get("verification_required"),
                    f"step {step_id}.verification_required",
                    True,
                ),
                "verification_mode": verification_mode,
            }
        )

    ordered_steps = validate_dependency_graph(normalized_steps)

    risk_level = raw_plan.get("risk_level") or "medium"

    if isinstance(risk_level, str):
        risk_level = risk_level.strip().lower()

    if (
        not isinstance(risk_level, str)
        or risk_level not in ALLOWED_RISK_LEVELS
    ):
        raise PlanValidationError("Invalid risk_level.")

    global_acceptance_criteria = _acceptance_list(
        raw_plan.get("acceptance_criteria")
        or [step["acceptance_criteria"][0] for step in ordered_steps][
            :MAX_ACCEPTANCE_CRITERIA
        ],
        "acceptance_criteria",
    )

    if not global_acceptance_criteria:
        raise PlanValidationError(
            "Plan must contain at least one global acceptance criterion."
        )

    return {
        "plan_id": plan_id,
        "status": "validated",
        "goal": _text(raw_plan.get("goal"), "goal"),
        "risk_level": risk_level,
        "steps": ordered_steps,
        "step_count": len(ordered_steps),
        "acceptance_criteria": global_acceptance_criteria,
        "requires_human_approval": _boolean(
            raw_plan.get("requires_human_approval"),
            "requires_human_approval",
            False,
        ),
    }


def build_planning_prompt(
    *,
    user_request: str,
    project_context: dict[str, Any] | None = None,
    impact_report: dict[str, Any] | None = None,
) -> list[dict[str, str]]:
    """Build the LLM messages used to generate an execution plan."""

    instructions = """
You are the planning engine of ForgeGraph, an AI software engineering platform.

Convert the engineering request into a dependency-aware execution plan.

Rules:
1. Cartograph is the authoritative source of repository structure and code context.
2. Use only the supplied Cartograph context for repository discovery.
3. Never create inspect steps to discover files, frameworks, dependencies, configs,
   entrypoints, symbols, imports, callers, or tests; Cartograph supplies these facts.
4. Never plan shell commands or workspace listing to rediscover repository facts.
5. If Cartograph reports missing or partial coverage, state the precise context gap;
   do not invent repository facts or replace Cartograph with independent discovery.
6. Never assume a file exists unless Cartograph context confirms it.
7. Separate implementation, testing, verification and documentation.
8. Each step must have measurable acceptance criteria.
9. Add dependencies using IDs of other steps.
10. Do not invent shell commands or claim that tests have passed.
11. Identify risky changes and human approval requirements.
12. Prefer small, independently verifiable implementation steps.
13. Include rollback considerations for destructive changes.
14. Keep the plan focused on the user's actual engineering request.
15. Do not include unrelated or repetitive repository-inspection steps.
16. Use unique IDs containing only letters, numbers, underscores or hyphens.
17. Limit the plan to 30 steps.
18. Return valid JSON only. Do not use Markdown fences.
19. Global acceptance_criteria must contain at least one measurable criterion.
20. Every step must contain at least one measurable acceptance criterion.
21. Criteria must describe observable outcomes, not vague statements.
    Give 1-5 criteria per step and never more than 10 in any list.
22. Verification steps must define how success will be established.

VERIFICATION MODES:
23. Every verify step must have verification_mode set to "artifact" or "code".
24. Use "artifact" for read-only audits, repository analysis, reports,
    documentation checks, and other work verified through source evidence
    or completed dependency outputs. Artifact verification does not require
    sandbox commands.
25. Use "code" for implementation, modification, and regression verification
    that requires actual test, build, or runtime command execution.
26. Never choose "artifact" merely to avoid a failing test or build.
27. Never choose "code" for a read-only audit that has no code changes
    and whose acceptance criteria are established through source evidence.
28. A plan containing implementation, modification, or test work should
    normally use "code" for its final verification.

FINAL VERIFICATION:
29. Final verification must evaluate every global acceptance criterion.
30. Every result must contain criterion, passed, evidence, and source_step_keys.
31. source_step_keys must reference actual completed dependency step keys.
32. Never cite a step absent from the supplied dependency outputs.
33. Evidence must describe observable output from the cited steps.
34. For artifact verification, evidence must identify source files, symbols,
    lines, reports, or completed dependency outputs where available.
35. For code verification, evidence must include actual observed command results.

Return only a JSON object with this schema:

{
  "goal": "string",
  "risk_level": "low|medium|high|critical",
  "requires_human_approval": false,
  "acceptance_criteria": ["string"],
  "steps": [
    {
      "id": "step_1",
      "type": "inspect|design|implement|modify|test|verify|document|review",
      "description": "string",
      "depends_on": [],
      "expected_files": [],
      "acceptance_criteria": ["string"],
      "requires_approval": false,
      "verification_required": true,
      "verification_mode": "artifact|code"
    }
  ]
}

Only verify steps need verification_mode. For other step types, omit it.
"""

    context = {
        "user_request": user_request,
        "project_context": project_context or {},
        "impact_report": impact_report or {},
    }

    return [
        {
            "role": "system",
            "content": instructions,
        },
        {
            "role": "user",
            "content": json.dumps(context, default=str),
        },
    ]


def append_final_verification_step(
    plan: dict[str, Any],
) -> dict[str, Any]:
    """Append a mandatory final verification step after every plan branch."""

    steps = plan.get("steps")

    if not isinstance(steps, list) or not steps:
        raise PlanValidationError("Cannot verify an empty execution plan.")

    step_ids = {
        str(step["id"])
        for step in steps
        if isinstance(step, dict) and step.get("id")
    }

    if len(step_ids) != len(steps):
        raise PlanValidationError("Every plan step must have a unique ID.")

    dependencies = {
        str(dependency)
        for step in steps
        for dependency in step.get("depends_on", [])
    }

    terminal_steps = sorted(step_ids - dependencies)

    if not terminal_steps:
        raise PlanValidationError("Execution plan has no terminal steps.")

    if len(terminal_steps) > MAX_DEPENDENCIES_PER_STEP:
        raise PlanValidationError(
            "Plan has too many independent terminal steps for final verification. "
            f"Maximum supported: {MAX_DEPENDENCIES_PER_STEP}."
        )

    verification_id = "forgegraph-final-verification"

    if verification_id in step_ids:
        raise PlanValidationError(
            "Reserved final verification step ID already exists."
        )

    has_code_work = any(
        step.get("type") in CODE_WORK_STEP_TYPES
        for step in steps
        if isinstance(step, dict)
    )

    verification_mode = "code" if has_code_work else "artifact"

    if verification_mode == "code":
        description = (
            "Verify the completed implementation in the actual execution "
            "workspace. Take changed files from completed step outputs and "
            "test and build commands from Cartograph context. Do not call "
            "list_files, read_file or detect_project. Execute applicable "
            "commands using run_command. Record actual "
            "commands and exit codes. A check passes only when its observed "
            "exit code is zero. Report failures and remaining limitations. "
            "Do not modify unrelated files."
        )

        acceptance_criteria = [
            "Changed files are identified from completed step outputs.",
            "Relevant tests were actually executed where available.",
            "Build or syntax checks were actually executed where supported.",
            "Every reported command result matches observed sandbox output.",
            "Unverified checks are explicitly marked as unverified.",
        ]
    else:
        description = (
            "Verify the completed read-only analysis and its deliverables. "
            "Inspect the outputs of completed dependency steps and the "
            "resulting audit report or documentation. Check every global "
            "acceptance criterion against concrete source evidence and "
            "completed step outputs. Identify source files, symbols, line "
            "references, or report sections where available. Do not modify "
            "the repository. Do not require sandbox test or build commands. "
            "Do not invent evidence or claim checks that were not performed."
        )

        acceptance_criteria = [
            "The requested audit or analysis deliverable was produced.",
            (
                "Findings are supported by completed dependency outputs "
                "or source evidence."
            ),
            "Every global acceptance criterion was evaluated.",
            "Evidence and limitations are clearly reported.",
            "No repository files were modified during the read-only audit.",
        ]

    steps.append(
        {
            "id": verification_id,
            "type": "verify",
            "verification_mode": verification_mode,
            "title": "Final verification",
            "description": description,
            "depends_on": terminal_steps,
            "expected_files": [],
            "acceptance_criteria": acceptance_criteria,
            "requires_approval": False,
            "verification_required": True,
        }
    )

    return plan