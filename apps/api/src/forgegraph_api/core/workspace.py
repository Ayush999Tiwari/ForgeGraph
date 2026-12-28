import os
import uuid
from pathlib import Path, PureWindowsPath
from typing import Any

IGNORED_DIRECTORIES = {
    ".git",
    ".next",
    ".turbo",
    ".venv",
    "__pycache__",
    "build",
    "dist",
    "node_modules",
    "venv",
}

MAX_LISTED_FILES = 200
MAX_READ_BYTES = 100_000
MAX_READ_LINES = 200
MAX_READ_CHARS = 8_000


class WorkspaceError(Exception):
    """Raised when a workspace operation is invalid or unsafe."""


def get_workspace_root() -> Path:
    configured_root = os.getenv("FORGEGRAPH_WORKSPACE_ROOT")

    if configured_root:
        return Path(configured_root).expanduser().resolve()

    # workspace.py -> core -> forgegraph_api -> src -> api -> apps -> repo
    repository_root = Path(__file__).resolve().parents[5]
    return (repository_root / ".forgegraph" / "workspaces").resolve()


def create_execution_workspace(
    execution_id: uuid.UUID,
    claim_generation: int | None = None,
) -> Path:
    root = get_workspace_root()
    root.mkdir(parents=True, exist_ok=True)

    execution_root = (root / str(execution_id)).resolve()

    try:
        execution_root.relative_to(root)
    except ValueError as exc:
        raise WorkspaceError("Invalid execution workspace") from exc

    execution_root.mkdir(parents=True, exist_ok=True)

    if claim_generation is None:
        workspace = execution_root
    else:
        if claim_generation < 1:
            raise WorkspaceError("Invalid execution claim generation")

        workspace = execution_root / f"generation-{claim_generation}"

    workspace = workspace.resolve()

    try:
        workspace.relative_to(execution_root)
    except ValueError as exc:
        raise WorkspaceError("Invalid execution generation workspace") from exc

    workspace.mkdir(parents=True, exist_ok=True)
    return workspace


def resolve_workspace_path(
    workspace: Path,
    relative_path: str,
) -> Path:
    if not relative_path or "\x00" in relative_path:
        raise WorkspaceError("A valid relative file path is required")

    supplied_path = Path(relative_path)

    if supplied_path.is_absolute() or PureWindowsPath(relative_path).is_absolute():
        raise WorkspaceError("Absolute paths are not allowed")

    if ".." in supplied_path.parts or ".." in PureWindowsPath(relative_path).parts:
        raise WorkspaceError("Path traversal is not allowed")

    workspace_root = workspace.resolve()
    target = (workspace_root / supplied_path).resolve()

    try:
        target.relative_to(workspace_root)
    except ValueError as exc:
        raise WorkspaceError("Path is outside the execution workspace") from exc

    return target


def list_workspace_files(workspace: Path) -> list[dict[str, Any]]:
    workspace_root = workspace.resolve()

    if not workspace_root.is_dir():
        raise WorkspaceError("Execution workspace does not exist")

    results: list[dict[str, Any]] = []

    for current_root, directories, filenames in os.walk(
        workspace_root,
        followlinks=False,
    ):
        current_path = Path(current_root)

        directories[:] = [
            name
            for name in directories
            if name not in IGNORED_DIRECTORIES
            and not (current_path / name).is_symlink()
        ]

        for filename in filenames:
            file_path = current_path / filename

            if file_path.is_symlink() or not file_path.is_file():
                continue

            results.append(
                {
                    "path": file_path.relative_to(workspace_root).as_posix(),
                    "size_bytes": file_path.stat().st_size,
                }
            )

            if len(results) >= MAX_LISTED_FILES:
                return results

    return results


def read_workspace_file(
    workspace: Path,
    relative_path: str,
    start_line: int = 1,
    end_line: int | None = None,
) -> dict[str, Any]:
    file_path = resolve_workspace_path(workspace, relative_path)

    if not file_path.is_file():
        raise WorkspaceError("File does not exist in the execution workspace")

    file_size = file_path.stat().st_size

    if file_size > MAX_READ_BYTES:
        raise WorkspaceError(
            f"File exceeds the {MAX_READ_BYTES}-byte read limit"
        )

    try:
        content = file_path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise WorkspaceError("File is not valid UTF-8 text") from exc

    if "\x00" in content:
        raise WorkspaceError("Binary files cannot be read as text")

    lines = content.splitlines(keepends=True)
    total_lines = len(lines)

    if start_line < 1 or start_line > max(total_lines, 1):
        raise WorkspaceError(f"start_line must be between 1 and {total_lines}")

    if end_line is not None and end_line < start_line:
        raise WorkspaceError("end_line cannot be before start_line")

    last = min(end_line or total_lines, total_lines, start_line + MAX_READ_LINES - 1)
    page: list[str] = []
    size = 0
    line_truncated = False

    for line in lines[start_line - 1 : last]:
        if size + len(line) > MAX_READ_CHARS:
            if not page:
                page.append(line[:MAX_READ_CHARS])
                line_truncated = True
            break

        page.append(line)
        size += len(line)

    returned_end = start_line + len(page) - 1

    return {
        "path": file_path.relative_to(workspace.resolve()).as_posix(),
        "content": "".join(page),
        "size_bytes": file_size,
        "start_line": start_line,
        "end_line": returned_end,
        "total_lines": total_lines,
        "next_start_line": returned_end + 1 if returned_end < total_lines else None,
        "line_truncated": line_truncated,
    }

def write_workspace_file(
    workspace: Path,
    relative_path: str,
    content: str,
) -> dict[str, Any]:
    """Create or update a UTF-8 text file inside an execution workspace."""

    if not isinstance(content, str):
        raise TypeError("File content must be a string.")

    if "\x00" in content:
        raise WorkspaceError("Null bytes are not allowed in text files.")

    encoded_content = content.encode("utf-8")

    if len(encoded_content) > MAX_READ_BYTES:
        raise WorkspaceError(
            f"File exceeds the {MAX_READ_BYTES}-byte write limit."
        )

    file_path = resolve_workspace_path(workspace, relative_path)

    if file_path.is_symlink():
        raise WorkspaceError("Symbolic links are not allowed.")

    parent = file_path.parent
    parent.mkdir(parents=True, exist_ok=True)

    # Re-resolve after directory creation to guard against path changes.
    file_path = resolve_workspace_path(workspace, relative_path)

    if file_path.is_symlink():
        raise WorkspaceError("Symbolic links are not allowed.")

    if file_path.exists() and not file_path.is_file():
        raise WorkspaceError("Target path is not a regular file.")

    file_path.write_bytes(encoded_content)

    return {
        "path": file_path.relative_to(workspace.resolve()).as_posix(),
        "size_bytes": len(encoded_content),
        "success": True,
    }


def replace_in_workspace_file(
    workspace: Path,
    relative_path: str,
    old_text: str,
    new_text: str,
) -> dict[str, Any]:
    """Replace one exact, unique block of text without rewriting via the LLM."""

    file_path = resolve_workspace_path(workspace, relative_path)

    if not file_path.is_file():
        raise WorkspaceError("File does not exist in the execution workspace")

    if file_path.stat().st_size > MAX_READ_BYTES:
        raise WorkspaceError(f"File exceeds the {MAX_READ_BYTES}-byte limit")

    try:
        content = file_path.read_bytes().decode("utf-8")
    except UnicodeDecodeError as exc:
        raise WorkspaceError("File is not valid UTF-8 text") from exc

    # Keep the file's own line endings.
    newline = "\r\n" if "\r\n" in content else "\n"
    old_text = old_text.replace("\r\n", "\n").replace("\n", newline)
    new_text = new_text.replace("\r\n", "\n").replace("\n", newline)

    if not old_text:
        raise WorkspaceError("old_text cannot be empty")

    matches = content.count(old_text)

    if matches != 1:
        raise WorkspaceError(f"old_text must match exactly once; found {matches}")

    return write_workspace_file(
        workspace,
        relative_path,
        content.replace(old_text, new_text, 1),
    )