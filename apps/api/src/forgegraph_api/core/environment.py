import json
import tomllib
from pathlib import Path
from typing import Any

MAX_MANIFEST_BYTES = 1_000_000

MANIFESTS = {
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

LOCKFILES = {
    "uv.lock": ("python", "uv"),
    "poetry.lock": ("python", "poetry"),
    "Pipfile.lock": ("python", "pipenv"),
    "requirements.txt": ("python", "pip"),
    "pnpm-lock.yaml": ("node", "pnpm"),
    "yarn.lock": ("node", "yarn"),
    "package-lock.json": ("node", "npm"),
    "bun.lock": ("node", "bun"),
    "bun.lockb": ("node", "bun"),
    "gradle.lockfile": ("java", "gradle"),
    "go.sum": ("go", "go"),
    "Cargo.lock": ("rust", "cargo"),
}

IGNORED_DIRECTORIES = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    "dist",
    "build",
    "target",
}


def _safe_read(path: Path) -> str | None:
    try:
        if path.is_symlink() or not path.is_file():
            return None

        if path.stat().st_size > MAX_MANIFEST_BYTES:
            return None

        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None


def _discover_files(root: Path) -> list[Path]:
    results = []

    for path in root.rglob("*"):
        try:
            relative = path.relative_to(root)

            if any(part in IGNORED_DIRECTORIES for part in relative.parts):
                continue

            if path.is_symlink() or not path.is_file():
                continue

            if path.name in MANIFESTS or path.name in LOCKFILES:
                results.append(path)

        except (OSError, ValueError):
            continue

    return results


def _parse_package_json(path: Path) -> dict[str, Any]:
    content = _safe_read(path)

    if content is None:
        return {}

    try:
        data = json.loads(content)
        if not isinstance(data, dict):
            return {}

        return {
            "name": data.get("name"),
            "scripts": data.get("scripts", {}),
            "dependencies": list(data.get("dependencies", {}).keys()),
            "dev_dependencies": list(data.get("devDependencies", {}).keys()),
            "package_manager": data.get("packageManager"),
        }
    except (ValueError, TypeError):
        return {}


def _parse_pyproject(path: Path) -> dict[str, Any]:
    content = _safe_read(path)

    if content is None:
        return {}

    try:
        data = tomllib.loads(content)
        project = data.get("project", {})
        return {
            "name": project.get("name"),
            "dependencies": project.get("dependencies", []),
            "build_system": data.get("build-system", {}),
        }
    except (ValueError, TypeError):
        return {}


def _install_plan(
    runtime: str,
    manager: str | None,
    has_lockfile: bool,
    network_enabled: bool,
) -> dict[str, Any]:
    if not network_enabled:
        return {
            "status": "blocked",
            "reason": "sandbox_network_disabled",
            "command": None,
            "requires_network": True,
        }

    if runtime == "python":
        if manager == "uv" and has_lockfile:
            command = ["uv", "sync", "--frozen"]
        elif manager == "poetry" and has_lockfile:
            command = ["poetry", "install", "--sync"]
        elif manager == "pipenv" and has_lockfile:
            command = ["pipenv", "sync"]
        elif manager == "pip" and has_lockfile:
            command = [
                "python",
                "-m",
                "pip",
                "install",
                "-r",
                "requirements.txt",
            ]
        else:
            return {
                "status": "needs_configuration",
                "reason": "no_supported_reproducible_python_lockfile",
                "command": None,
            }

    elif runtime == "node":
        if manager == "pnpm" and has_lockfile:
            command = ["pnpm", "install", "--frozen-lockfile"]
        elif manager == "yarn" and has_lockfile:
            command = ["yarn", "install", "--immutable"]
        elif manager == "npm" and has_lockfile:
            command = ["npm", "ci"]
        elif manager == "bun" and has_lockfile:
            command = ["bun", "install", "--frozen-lockfile"]
        else:
            return {
                "status": "needs_configuration",
                "reason": "no_supported_node_lockfile",
                "command": None,
            }

    elif runtime == "java":
        if manager == "gradle":
            command = ["gradle", "build", "--no-daemon"]
        else:
            command = ["mvn", "-B", "verify"]

    elif runtime == "go":
        command = ["go", "mod", "download"]

    elif runtime == "rust":
        command = ["cargo", "fetch", "--locked"]

    else:
        return {
            "status": "unsupported",
            "reason": "unknown_runtime",
            "command": None,
        }

    return {
        "status": "planned",
        "command": command,
        "requires_network": True,
    }


async def prepare_environment(
    workspace: str | Path,
    *,
    network_enabled: bool = False,
) -> dict[str, Any]:
    """
    Inspect project manifests and produce deterministic environment plans.

    This function intentionally does not execute package-manager commands.
    """

    root = Path(workspace).resolve()

    if not root.exists() or not root.is_dir():
        raise ValueError("Workspace directory does not exist.")

    discovered = _discover_files(root)

    projects = []

    for manifest in discovered:
        if manifest.name not in MANIFESTS:
            continue

        runtime = MANIFESTS[manifest.name]
        relative_manifest = manifest.relative_to(root).as_posix()
        project_root = manifest.parent

        lockfiles = [
            path
            for path in discovered
            if path.parent == project_root
            and path.name in LOCKFILES
            and LOCKFILES[path.name][0] == runtime
        ]

        lockfile = min(lockfiles, key=lambda item: item.name) if lockfiles else None

        manager = LOCKFILES[lockfile.name][1] if lockfile else None

        if manifest.name == "package.json":
            metadata = _parse_package_json(manifest)
            declared_manager = metadata.get("package_manager")

            if declared_manager:
                manager_name = declared_manager.split("@", 1)[0]
                if manager and manager_name != manager:
                    projects.append(
                        {
                            "manifest": relative_manifest,
                            "runtime": runtime,
                            "status": "conflict",
                            "warnings": [
                                "packageManager declaration conflicts with lockfile."
                            ],
                        }
                    )
                    continue

                manager = manager_name

        elif manifest.name == "pyproject.toml":
            metadata = _parse_pyproject(manifest)
        else:
            metadata = {}

        plan = _install_plan(
            runtime,
            manager,
            lockfile is not None,
            network_enabled,
        )

        projects.append(
            {
                "manifest": relative_manifest,
                "project_directory": (project_root.relative_to(root).as_posix() or "."),
                "runtime": runtime,
                "package_manager": manager,
                "lockfile": (
                    lockfile.relative_to(root).as_posix() if lockfile else None
                ),
                "metadata": metadata,
                "environment_plan": plan,
                "warnings": ([] if lockfile else ["No recognized lockfile found."]),
            }
        )

    return {
        "workspace": str(root),
        "detected_project_count": len(projects),
        "network_enabled": network_enabled,
        "projects": projects,
        "execution_allowed": bool(projects)
        and all(
            project.get("environment_plan", {}).get("status")
            in {"planned", "blocked", "needs_configuration"}
            for project in projects
        ),
    }
