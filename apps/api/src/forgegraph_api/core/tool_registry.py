import ast
import inspect
import json
import math
import operator
import re
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, ClassVar

from forgegraph_api.cartograph.explore import cartograph_explore
from forgegraph_api.core.sandbox import docker_sandbox_provider
from forgegraph_api.core.workspace import (
    list_workspace_files,
    read_workspace_file,
    replace_in_workspace_file,
    write_workspace_file,
)

ToolHandler = Callable[..., Any]

# These tools remain registered for trusted internal Harness workflows, but
# are deliberately not exposed to the LLM. Repository facts must come from
# Cartograph rather than workspace discovery.
MODEL_HIDDEN_TOOLS = frozenset(
    {"list_files", "read_file", "detect_project", "plan_build"}
)

_DISCOVERY_EXECUTABLES = frozenset(
    {
        "ls", "dir", "find", "tree", "grep", "egrep", "fgrep", "rg",
        "cat", "tac", "head", "tail", "more", "less", "sed", "awk",
        "cut", "sort", "uniq", "wc", "file", "stat", "du", "df",
        "where", "which", "get-childitem", "select-string", "get-content",
        "git",
    }
)

_DISCOVERY_ARGUMENT_PATTERNS = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"(?:^|\s)(?:-c|--command|--eval|--print|--execute)(?:\s|$)",
        r"(?:^|\s)(?:-e|--eval)(?:\s|$)",
        r"(?:^|\s)(?:-enc|--encodedcommand)(?:\s|$)",
        r"(?:^|\s)(?:-file)(?:\s|$)",
        r"(?:^|\s)(?:-)(?:\s|$)",
        r"(?:^|\s)(?:git\s+(?:ls-files|grep|show|status|diff|log))\b",
        r"(?:^|\s)(?:python|python3|node)\s+[^\s]+\.(?:py|js|mjs|cjs)\b",
        r"(?:^|\s)(?:npm|npx)\s+exec\b",
    )
)


def _validate_repository_safe_command(
    command: list[str],
    runtime_profile: str,
) -> None:
    """Reject command forms commonly used to rediscover repository facts.

    Build, test, lint, type-check, and dependency-install commands remain
    available. Arbitrary inline scripts, shell composition, and file/git
    inventory commands are not exposed as a repository-inspection channel.
    """
    executable = Path(command[0]).name.lower()
    normalized_parts = [part.strip() for part in command]
    lowered = " ".join(normalized_parts).lower()

    if executable in _DISCOVERY_EXECUTABLES:
        raise ValueError(
            "Repository discovery commands are disabled. Request repository "
            "facts through Cartograph; run_command is reserved for build, "
            "test, lint, type-check, and dependency-install operations."
        )

    shell_tokens = (";", "|", "&&", "||", "`", "$(", "\n", "\r")
    if any(
        token in part
        for part in normalized_parts
        for token in shell_tokens
    ):
        raise ValueError(
            "Shell composition is not allowed. Pass one executable command "
            "as an argument array."
        )

    for pattern in _DISCOVERY_ARGUMENT_PATTERNS:
        if pattern.search(lowered):
            raise ValueError(
                "Inline scripts and workspace-discovery command forms are "
                "disabled. Use Cartograph for repository information."
            )

    if executable in {"python", "python3"}:
        allowed_modules = {
            "pytest", "unittest", "ruff", "mypy", "compileall", "pip"
        }
        if len(command) >= 3 and command[1] == "-m":
            module = command[2].split(".", 1)[0].lower()
            if module not in allowed_modules:
                raise ValueError(
                    f"Python module execution is not allowed: {module}."
                )
        elif len(command) > 1 and command[1] not in {"--version", "-V"}:
            raise ValueError(
                "Direct Python script execution is disabled. Use approved "
                "test, lint, type-check, compile, or pip commands."
            )

    if executable in {"node", "jshell"} and (
        len(command) > 1 and command[1] not in {"--version", "-v"}
    ):
        raise ValueError(
            "Direct script/REPL execution is disabled. Use approved "
            "build and verification commands instead."
        )

    if executable == "java" and (
        len(command) > 1 and command[1] not in {"--version", "-version"}
    ):    
        raise ValueError("Direct Java application execution is disabled.")

    if executable == "javac" and (
        len(command) < 2
        or not all(
            source.lower().endswith(".java")
            for source in command[1:]
            if not source.startswith("-")
        )
    ):
        raise ValueError(
            "javac may only compile explicit Java source files."
        )

    if executable in {"npm", "npx"}:
        if len(command) < 2:
            raise ValueError("An npm/npx operation is required.")
        operation = command[1].lower()
        if executable == "npm" and operation not in {
            "install",
            "ci",
            "test",
            "run",
            "build",
            "audit",
            "version",
        }:
            raise ValueError(f"npm operation is not allowed: {operation}.")
    if executable == "npm" and operation == "run" and (
        len(command) < 3
        or command[2].lower()
        not in {
            "test",
            "build",
            "lint",
            "typecheck",
            "type-check",
            "check",
        }
    ):
        raise ValueError(
            "Only declared npm test/build/lint/type-check "
            "scripts are allowed."
        )

    if executable == "npx" and operation not in {
        "tsc",
        "eslint",
        "prettier",
        "vitest",
        "jest",
    }:
        raise ValueError(f"npx executable is not allowed: {operation}.")

    if runtime_profile == "go" and executable == "go":
        allowed = {"test", "build", "vet", "fmt", "version"}
        if len(command) < 2 or command[1] not in allowed:
            raise ValueError("Only Go test/build/vet/fmt commands are allowed.")

    if runtime_profile == "rust" and executable == "cargo":
        allowed = {
            "test", "build", "check", "clippy", "fmt", "--version"
        }
        if len(command) < 2 or command[1] not in allowed:
            raise ValueError(
                "Only Cargo test/build/check/clippy/fmt commands are allowed."
            )

    if runtime_profile == "java" and executable in {"mvn", "gradle"}:
        allowed = {
            "test", "verify", "package", "compile", "build", "check",
            "tasks", "--version",
        }
        if not any(part.lower() in allowed for part in command[1:]):
            raise ValueError("Only Java build/test/verification commands are allowed.")


def record_command_observation(
    context: dict[str, Any],
    arguments: dict[str, Any],
    *,
    result: Any = None,
    error: str | None = None,
) -> None:
    """Record the actual result of a sandbox command invocation."""
    observations = context.setdefault("command_observations", [])

    if not isinstance(observations, list):
        raise TypeError("command_observations must be a list.")

    observation: dict[str, Any] = {
        "command": arguments.get("command"),
        "timeout_seconds": arguments.get("timeout_seconds", 60),
        "result": result,
    }

    if error is not None:
        observation["error"] = error

    observations.append(observation)


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, dict[str, Any]] = {}

    def register(
        self,
        *,
        name: str,
        description: str,
        parameters: dict[str, Any],
        handler: ToolHandler,
        context_aware: bool = False,
    ) -> None:
        if name in self._tools:
            raise ValueError(f"Tool already registered: {name}")

        self._tools[name] = {
            "description": description,
            "parameters": parameters,
            "handler": handler,
            "context_aware": context_aware,
        }

    def get_definitions(self) -> list[dict[str, Any]]:
        return [
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": tool["description"],
                    "parameters": tool["parameters"],
                },
            }
            for name, tool in self._tools.items()
            if name not in MODEL_HIDDEN_TOOLS
        ]

    async def execute(
        self,
        name: str,
        arguments: dict[str, Any],
        *,
        context: dict[str, Any] | None = None,
    ) -> Any:
        tool = self._tools.get(name)

        if tool is None:
            return {"error": f"Unknown tool: {name}"}

        if not isinstance(arguments, dict):
            return {"error": "Tool arguments must be a JSON object."}

        execution_context = context if context is not None else {}

        # Hidden discovery tools stay registered only for compatibility with
        # trusted Harness internals. They are never callable through the LLM
        # tool-execution path, even if a model fabricates their names.
        if name in MODEL_HIDDEN_TOOLS:
            return {
                "error": (
                    f"Tool '{name}' is disabled for model execution. "
                    "Repository information must be requested from Cartograph."
                )
            }

        try:
            handler = tool["handler"]

            if tool["context_aware"]:
                result = handler(
                    **arguments,
                    context=execution_context,
                )
            else:
                result = handler(**arguments)

            if inspect.isawaitable(result):
                result = await result

            if name == "run_command":
                record_command_observation(
                    execution_context,
                    arguments,
                    result=result,
                )

            return result

        except Exception as exc:  # noqa: BLE001
            error_message = f"{type(exc).__name__}: {exc}"

            if name == "run_command":
                record_command_observation(
                    execution_context,
                    arguments,
                    error=error_message,
                )

            return {
                "error": error_message,
            }


class ArithmeticEvaluator(ast.NodeVisitor):
    OPERATORS: ClassVar[dict[type[ast.operator], Any]] = {
        ast.Add: operator.add,
        ast.Sub: operator.sub,
        ast.Mult: operator.mul,
        ast.Div: operator.truediv,
        ast.FloorDiv: operator.floordiv,
        ast.Mod: operator.mod,
        ast.Pow: operator.pow,
    }

    UNARY_OPERATORS: ClassVar[dict[type[ast.unaryop], Any]] = {
        ast.UAdd: operator.pos,
        ast.USub: operator.neg,
    }

    def visit_Expression(self, node: ast.Expression) -> int | float:
        return self.visit(node.body)

    def visit_Constant(self, node: ast.Constant) -> int | float:
        if isinstance(node.value, bool) or not isinstance(
            node.value,
            (int, float),
        ):
            raise TypeError("Only numeric values are allowed.")

        return node.value

    def visit_BinOp(self, node: ast.BinOp) -> int | float:
        operation = self.OPERATORS.get(type(node.op))

        if operation is None:
            raise ValueError("Unsupported arithmetic operator.")

        left = self.visit(node.left)
        right = self.visit(node.right)

        if isinstance(node.op, ast.Pow) and abs(right) > 10:
            raise ValueError("Exponent magnitude cannot exceed 10.")

        result = operation(left, right)

        if (
            not isinstance(result, (int, float))
            or not math.isfinite(result)
        ):
            raise ValueError("Calculation produced an invalid result.")

        if abs(result) > 1e100:
            raise ValueError("Calculation result is too large.")

        return result

    def visit_UnaryOp(self, node: ast.UnaryOp) -> int | float:
        operation = self.UNARY_OPERATORS.get(type(node.op))

        if operation is None:
            raise ValueError("Unsupported unary operator.")

        return operation(self.visit(node.operand))

    def generic_visit(self, node: ast.AST) -> Any:
        raise ValueError("Expression contains an unsupported operation.")


def calculate(expression: str) -> int | float:
    if not expression or len(expression) > 200:
        raise ValueError("Expression must contain 1-200 characters.")

    parsed = ast.parse(expression, mode="eval")
    return ArithmeticEvaluator().visit(parsed)


def get_current_datetime() -> dict[str, str]:
    return {
        "datetime": datetime.now(UTC).isoformat(),
        "timezone": "UTC",
    }


def get_workspace(context: dict[str, Any]) -> Path:
    workspace = context.get("workspace")

    if not isinstance(workspace, Path):
        raise TypeError("Execution workspace is unavailable.")

    workspace = workspace.resolve()

    if not workspace.is_dir():
        raise ValueError("Execution workspace does not exist.")

    return workspace


def list_files(*, context: dict[str, Any]) -> dict[str, Any]:
    workspace = get_workspace(context)
    files = list_workspace_files(workspace)

    return {
        "files": files,
        "count": len(files),
    }


def read_file(
    path: str,
    start_line: int = 1,
    end_line: int | None = None,
    *,
    context: dict[str, Any],
) -> dict[str, Any]:
    return read_workspace_file(get_workspace(context), path, start_line, end_line)


def replace_in_file(
    path: str,
    old_text: str,
    new_text: str,
    *,
    context: dict[str, Any],
) -> dict[str, Any]:
    return replace_in_workspace_file(
        get_workspace(context),
        path,
        old_text,
        new_text,
    )


def write_file(
    path: str,
    content: str,
    *,
    context: dict[str, Any],
) -> dict[str, Any]:
    return write_workspace_file(
        get_workspace(context),
        path,
        content,
    )


# ---------------------------------------------------------
# PROJECT DETECTION AND BUILD PLANNING
# ---------------------------------------------------------

IGNORED_PROJECT_DIRECTORIES = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".next",
    "dist",
    "build",
    "target",
    ".gradle",
    ".idea",
    ".tox",
    ".mypy_cache",
    ".pytest_cache",
}

PROJECT_MANIFESTS = {
    "pyproject.toml",
    "requirements.txt",
    "Pipfile",
    "package.json",
    "pom.xml",
    "build.gradle",
    "build.gradle.kts",
    "go.mod",
    "Cargo.toml",
}

MANIFEST_RUNTIME = {
    "pyproject.toml": "python",
    "requirements.txt": "python",
    "Pipfile": "python",
    "package.json": "node",
    "pom.xml": "java",
    "build.gradle": "java",
    "build.gradle.kts": "java",
    "go.mod": "go",
    "Cargo.toml": "rust",
}

MAX_PROJECT_MANIFESTS = 100
MAX_MANIFEST_SIZE = 1024 * 1024

RUNTIME_EXECUTABLES = {
    "python": {"python", "python3"},
    "node": {"node", "npm", "npx"},
    "java": {"java", "javac", "jshell", "mvn", "gradle"},
    "go": {"go"},
    "rust": {"cargo", "rustc"},
}


def discover_project_manifests(workspace: Path) -> list[Path]:
    manifests: list[Path] = []

    for path in workspace.rglob("*"):
        relative = path.relative_to(workspace)

        if any(
            part.lower() in IGNORED_PROJECT_DIRECTORIES
            for part in relative.parts
        ):
            continue

        if not path.is_file():
            continue

        if path.name not in PROJECT_MANIFESTS:
            continue

        try:
            if path.stat().st_size > MAX_MANIFEST_SIZE:
                continue
        except OSError:
            continue

        manifests.append(path)

        if len(manifests) >= MAX_PROJECT_MANIFESTS:
            break

    return sorted(manifests)


def detect_project(
    *,
    context: dict[str, Any],
) -> dict[str, Any]:
    workspace = get_workspace(context)
    manifests = discover_project_manifests(workspace)

    projects: list[dict[str, Any]] = []

    for manifest in manifests:
        relative_path = manifest.relative_to(
            workspace
        ).as_posix()

        runtime = MANIFEST_RUNTIME.get(manifest.name)

        if runtime is None:
            continue

        projects.append({
            "runtime": runtime,
            "manifest": relative_path,
            "project_directory": (
                manifest.parent.relative_to(workspace).as_posix()
                or "."
            ),
        })

    runtimes = sorted({
        project["runtime"]
        for project in projects
    })

    return {
        "detected": bool(projects),
        "runtimes": runtimes,
        "project_count": len(projects),
        "projects": projects,
        "manifest_count": len(manifests),
    }


def detect_node_scripts(
    workspace: Path,
    manifest_path: str,
) -> dict[str, Any]:
    package_file = workspace / manifest_path

    try:
        package_data = json.loads(
            package_file.read_text(encoding="utf-8")
        )
    except (
        OSError,
        UnicodeDecodeError,
        json.JSONDecodeError,
    ):
        return {}

    if not isinstance(package_data, dict):
        return {}

    scripts = package_data.get("scripts", {})

    return scripts if isinstance(scripts, dict) else {}


def plan_build(
    *,
    context: dict[str, Any],
) -> dict[str, Any]:
    workspace = get_workspace(context)
    detection = detect_project(context=context)

    if not detection["detected"]:
        return {
            "success": False,
            "message": "No supported project manifest was found.",
            "commands": [],
            "detection": detection,
        }

    commands: list[dict[str, Any]] = []

    def add_command(
        *,
        project: dict[str, Any],
        purpose: str,
        command: list[str],
        note: str,
    ) -> None:
        commands.append({
            "runtime": project["runtime"],
            "project_directory": project["project_directory"],
            "purpose": purpose,
            "command": command,
            "dependencies_ready": False,
            "note": note,
        })

    for project in detection["projects"]:
        runtime = project["runtime"]
        manifest = project["manifest"]
        directory = project["project_directory"]

        if runtime == "python":
            add_command(
                project=project,
                purpose="syntax_check",
                command=[
                    "python",
                    "-m",
                    "compileall",
                    "-q",
                    ".",
                ],
                note=(
                    "Checks Python syntax. "
                    "Does not install project dependencies."
                ),
            )

            project_dir = workspace / directory

            has_tests = (
                (project_dir / "tests").is_dir()
                or any(project_dir.glob("test_*.py"))
                or any(project_dir.glob("*_test.py"))
            )

            if has_tests:
                add_command(
                    project=project,
                    purpose="test",
                    command=[
                        "python",
                        "-m",
                        "pytest",
                        "-q",
                    ],
                    note=(
                        "Requires pytest and project test dependencies."
                    ),
                )

        elif runtime == "node":
            scripts = detect_node_scripts(
                workspace,
                manifest,
            )

            if "test" in scripts:
                add_command(
                    project=project,
                    purpose="test",
                    command=["npm", "test"],
                    note=(
                        "Requires Node dependencies "
                        "to be available offline."
                    ),
                )

            if "build" in scripts:
                add_command(
                    project=project,
                    purpose="build",
                    command=["npm", "run", "build"],
                    note=(
                        "Uses the project's declared build script."
                    ),
                )

            if not scripts:
                add_command(
                    project=project,
                    purpose="inspect",
                    command=["node", "--version"],
                    note="No npm scripts were declared.",
                )

        elif runtime == "java":
            if manifest == "pom.xml":
                add_command(
                    project=project,
                    purpose="test",
                    command=["mvn", "-B", "test"],
                    note=(
                        "Requires Maven dependencies "
                        "in the local cache."
                    ),
                )
            else:
                add_command(
                    project=project,
                    purpose="test",
                    command=[
                        "gradle",
                        "test",
                        "--offline",
                    ],
                    note=(
                        "Requires Gradle dependencies "
                        "in the local cache."
                    ),
                )

        elif runtime == "go":
            add_command(
                project=project,
                purpose="test",
                command=[
                    "go",
                    "test",
                    "./...",
                ],
                note=(
                    "Requires Go modules to be available offline."
                ),
            )

        elif runtime == "rust":
            add_command(
                project=project,
                purpose="test",
                command=[
                    "cargo",
                    "test",
                    "--offline",
                ],
                note=(
                    "Requires Rust crates to be available locally."
                ),
            )

    return {
        "success": True,
        "detection": detection,
        "command_count": len(commands),
        "commands": commands,
        "execution_policy": (
            "Planning only. Commands are not executed. "
            "A matching sandbox runtime and dependencies "
            "must be available before execution."
        ),
    }


# ---------------------------------------------------------
# SANDBOX COMMAND EXECUTION
# ---------------------------------------------------------

async def run_command(
    command: list[str],
    timeout_seconds: int = 60,
    *,
    context: dict[str, Any],
) -> dict[str, object]:
    sandbox_id = context.get("sandbox_id")
    runtime_profile = context.get("runtime_profile", "python")

    if not isinstance(sandbox_id, str):
        raise TypeError("Execution sandbox is unavailable.")

    if runtime_profile not in RUNTIME_EXECUTABLES:
        raise ValueError("Unsupported execution runtime.")

    if not isinstance(command, list) or not command:
        raise ValueError("Command must be a non-empty list.")

    if len(command) > 100:
        raise ValueError(
            "Command cannot contain more than 100 arguments."
        )

    if not all(
        isinstance(part, str)
        and part
        and "\x00" not in part
        and len(part) <= 4096
        for part in command
    ):
        raise ValueError("Invalid command arguments.")

    if command[0] not in RUNTIME_EXECUTABLES[runtime_profile]:
        raise ValueError(
            f"Executable '{command[0]}' is not allowed "
            f"for runtime '{runtime_profile}'."
        )

    _validate_repository_safe_command(command, runtime_profile)

    if not 1 <= timeout_seconds <= 300:
        raise ValueError(
            "Timeout must be between 1 and 300 seconds."
        )

    return await docker_sandbox_provider.execute(
        sandbox_id,
        command,
        timeout_seconds=timeout_seconds,
    )


# ---------------------------------------------------------
# TOOL REGISTRATION
# ---------------------------------------------------------

tool_registry = ToolRegistry()

tool_registry.register(
    name="calculate",
    description=(
        "Evaluate a mathematical expression. "
        "Supports addition, subtraction, multiplication, "
        "division, floor division, modulo and powers."
    ),
    parameters={
        "type": "object",
        "properties": {
            "expression": {
                "type": "string",
                "description": (
                    "Arithmetic expression, e.g. (25 * 4) + 10."
                ),
            },
        },
        "required": ["expression"],
        "additionalProperties": False,
    },
    handler=calculate,
)

tool_registry.register(
    name="get_current_datetime",
    description="Get the current date and time in UTC.",
    parameters={
        "type": "object",
        "properties": {},
        "additionalProperties": False,
    },
    handler=get_current_datetime,
)

tool_registry.register(
    name="list_files",
    description=(
        "List files available inside the current execution workspace. "
        "Returns relative file paths and file sizes."
    ),
    parameters={
        "type": "object",
        "properties": {},
        "additionalProperties": False,
    },
    handler=list_files,
    context_aware=True,
)

tool_registry.register(
    name="read_file",
    description=(
        "Read a UTF-8 text file from the current execution workspace. "
        "Provide its relative path. Absolute paths and path traversal "
        "are not allowed. Returns at most 200 lines per call; pass "
        "start_line=next_start_line to continue."
    ),
    parameters={
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Relative path of the file to read.",
            },
            "start_line": {"type": "integer", "minimum": 1},
            "end_line": {"type": "integer", "minimum": 1},
        },
        "required": ["path"],
        "additionalProperties": False,
    },
    handler=read_file,
    context_aware=True,
)

tool_registry.register(
    name="replace_in_file",
    description=(
        "Edit an existing file by replacing old_text with new_text. "
        "old_text must match exactly once. Prefer this over write_file."
    ),
    parameters={
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "old_text": {"type": "string"},
            "new_text": {"type": "string"},
        },
        "required": ["path", "old_text", "new_text"],
        "additionalProperties": False,
    },
    handler=replace_in_file,
    context_aware=True,
)


tool_registry.register(
    name="write_file",
    description=(
        "Create or update a UTF-8 text file inside the current execution "
        "workspace. Requires a relative path and file content. "
        "Absolute paths and path traversal are not allowed."
    ),
    parameters={
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Relative path of the file to create or update.",
            },
            "content": {
                "type": "string",
                "description": "Complete UTF-8 text content to write.",
            },
        },
        "required": ["path", "content"],
        "additionalProperties": False,
    },
    handler=write_file,
    context_aware=True,
)

tool_registry.register(
    name="run_command",
    description=(
        "Execute approved build, test, lint, type-check, compile, or "
        "dependency-install commands inside the isolated Docker sandbox. "
        "Repository discovery, file listing, git inspection, inline scripts, "
        "shell composition, and direct script execution are blocked. "
        "Commands must use an argument array."
    ),
    parameters={
        "type": "object",
        "properties": {
            "command": {
                "type": "array",
                "items": {"type": "string"},
                "minItems": 1,
                "description": (
                    "Executable and its arguments, "
                    "for example ['python', '--version']."
                ),
            },
            "timeout_seconds": {
                "type": "integer",
                "minimum": 1,
                "maximum": 300,
                "default": 60,
            },
        },
        "required": ["command"],
        "additionalProperties": False,
    },
    handler=run_command,
    context_aware=True,
)

tool_registry.register(
    name="detect_project",
    description=(
        "Inspect the execution workspace and detect Python, Node.js, "
        "Java, Go and Rust projects using their project manifests. "
        "Supports monorepositories containing multiple runtimes."
    ),
    parameters={
        "type": "object",
        "properties": {},
        "additionalProperties": False,
    },
    handler=detect_project,
    context_aware=True,
)

tool_registry.register(
    name="plan_build",
    description=(
        "Analyze project manifests and generate build and test "
        "command plans. This tool only plans commands; it never "
        "executes them or installs dependencies."
    ),
    parameters={
        "type": "object",
        "properties": {},
        "additionalProperties": False,
    },
    handler=plan_build,
    context_aware=True,
)

tool_registry.register(
    name="cartograph_explore",
    description=(
        "Explore an existing repository through Cartograph in one bounded call. "
        "Use this instead of workspace inspection or repeated file-reading calls. "
        "Returns hybrid semantic/symbol/identifier matches, exact indexed source "
        "chunks, transitive impact relationships, and relevant regression tests. "
        "Provide a query, focus_files, or focus_symbols. Source is taken only from "
        "the indexed repository snapshot; warnings identify missing evidence."
    ),
    parameters={
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "default": "",
                "description": (
                    "Natural-language or code identifier query. May be empty "
                    "when focus_files or focus_symbols are supplied."
                ),
            },
            "focus_files": {
                "type": "array",
                "items": {"type": "string"},
                "maxItems": 20,
                "description": "Indexed repository-relative files to inspect and trace.",
            },
            "focus_symbols": {
                "type": "array",
                "items": {"type": "string"},
                "maxItems": 20,
                "description": "Symbol names or qualified names to trace through callers.",
            },
            "max_results": {
                "type": "integer",
                "minimum": 1,
                "maximum": 12,
                "default": 8,
            },
            "token_budget": {
                "type": "integer",
                "minimum": 200,
                "maximum": 1200,
                "default": 1000,
                "description": (
                    "Approximate source-context token budget for the combined result."
                ),
            },
        },
        "additionalProperties": False,
    },
    handler=cartograph_explore,
    context_aware=True,
)
