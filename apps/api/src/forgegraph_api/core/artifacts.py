import hashlib
import mimetypes
import os
import zipfile
from pathlib import Path
from typing import Any
from uuid import UUID

MAX_ARTIFACT_FILES = 5000
MAX_ARTIFACT_FILE_BYTES = 50 * 1024 * 1024
MAX_ARTIFACT_TOTAL_BYTES = 500 * 1024 * 1024

IGNORED_DIRECTORIES = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    "node_modules",
    ".next",
    ".turbo",
    ".cache",
    "dist",
    "build",
    "coverage",
    ".pytest_cache",
    ".mypy_cache",
}

IGNORED_FILES = {
    ".env",
    ".env.local",
    ".env.production",
    ".env.development",
    "id_rsa",
    "id_ed25519",
    "credentials.json",
    "service-account.json",
}

IGNORED_SUFFIXES = {".pyc", ".pyo", ".log"}


def _is_sensitive_file(path: Path) -> bool:
    name = path.name.lower()

    return (
        name in IGNORED_FILES
        or name.startswith(".env.")
        or name.endswith((".pem", ".key", ".p12", ".pfx"))
        or path.suffix.lower() in IGNORED_SUFFIXES
    )


def _calculate_sha256(path: Path) -> str:
    digest = hashlib.sha256()

    with path.open("rb") as file:
        while chunk := file.read(1024 * 1024):
            digest.update(chunk)

    return digest.hexdigest()


def _is_valid_sha256(value: Any) -> bool:
    if not isinstance(value, str) or len(value) != 64:
        return False

    try:
        int(value, 16)
    except ValueError:
        return False

    return True


def collect_execution_artifacts(workspace: Path) -> dict[str, Any]:
    root = workspace.resolve(strict=True)

    if not root.is_dir():
        raise ValueError("Execution workspace must be a directory.")

    artifacts: list[dict[str, Any]] = []
    total_bytes = 0
    skipped_files = 0

    for current_dir, directories, filenames in os.walk(
        root,
        followlinks=False,
    ):
        current_path = Path(current_dir)

        directories[:] = [
            name
            for name in directories
            if name not in IGNORED_DIRECTORIES
            and not (current_path / name).is_symlink()
        ]

        for filename in filenames:
            path = current_path / filename

            if path.is_symlink() or not path.is_file():
                skipped_files += 1
                continue

            if _is_sensitive_file(path):
                skipped_files += 1
                continue

            if len(artifacts) >= MAX_ARTIFACT_FILES:
                skipped_files += 1
                continue

            try:
                size = path.stat().st_size

                if size > MAX_ARTIFACT_FILE_BYTES:
                    skipped_files += 1
                    continue

                if total_bytes + size > MAX_ARTIFACT_TOTAL_BYTES:
                    skipped_files += 1
                    continue

                relative_path = path.relative_to(root).as_posix()

                artifact = {
                    "path": relative_path,
                    "size_bytes": size,
                    "sha256": _calculate_sha256(path),
                    "mime_type": (
                        mimetypes.guess_type(filename)[0] or "application/octet-stream"
                    ),
                }

                artifacts.append(artifact)
                total_bytes += size

            except (OSError, ValueError):
                skipped_files += 1

    return {
        "artifact_count": len(artifacts),
        "total_size_bytes": total_bytes,
        "skipped_files": skipped_files,
        "artifacts": artifacts,
    }


def create_execution_artifact_archive(
    workspace: Path,
    execution_id: UUID,
) -> dict[str, Any]:
    manifest = collect_execution_artifacts(workspace)
    root = workspace.resolve(strict=True)

    storage_root = Path(
        os.environ.get(
            "FORGEGRAPH_ARTIFACTS_DIR",
            str(Path.cwd() / ".forgegraph-artifacts"),
        )
    ).resolve()

    storage_root.mkdir(parents=True, exist_ok=True)

    archive_path = storage_root / f"{execution_id}.zip"
    temporary_path = storage_root / f"{execution_id}.tmp"

    try:
        with zipfile.ZipFile(
            temporary_path,
            mode="w",
            compression=zipfile.ZIP_DEFLATED,
            compresslevel=6,
        ) as archive:
            for artifact in manifest["artifacts"]:
                relative_path = Path(artifact["path"])

                if (
                    relative_path.is_absolute()
                    or ".." in relative_path.parts
                    or "\\" in artifact["path"]
                ):
                    raise ValueError("Invalid artifact relative path.")

                source_path = root / relative_path

                if source_path.is_symlink():
                    raise ValueError("Artifact source became a symlink.")

                resolved_source = source_path.resolve(strict=True)

                if not resolved_source.is_relative_to(root):
                    raise ValueError("Artifact path escaped execution workspace.")

                if resolved_source.is_symlink() or not resolved_source.is_file():
                    raise ValueError("Artifact source is not a regular file.")

                file_stat = resolved_source.stat()

                if file_stat.st_size != artifact["size_bytes"]:
                    raise ValueError(
                        f"Artifact changed after collection: {artifact['path']}"
                    )

                digest = hashlib.sha256()
                written_bytes = 0

                with (
                    resolved_source.open("rb") as source,
                    archive.open(
                        artifact["path"],
                        mode="w",
                    ) as destination,
                ):
                    while chunk := source.read(1024 * 1024):
                        written_bytes += len(chunk)

                        if written_bytes > MAX_ARTIFACT_FILE_BYTES:
                            raise ValueError("Artifact exceeded the maximum file size.")

                        digest.update(chunk)
                        destination.write(chunk)

                if written_bytes != artifact["size_bytes"]:
                    raise ValueError(
                        f"Artifact changed while archiving: {artifact['path']}"
                    )

                if digest.hexdigest() != artifact["sha256"]:
                    raise ValueError(f"Artifact checksum mismatch: {artifact['path']}")

        temporary_path.replace(archive_path)

    except Exception:
        temporary_path.unlink(missing_ok=True)
        raise

    return {
        **manifest,
        "archive": {
            "filename": archive_path.name,
            "size_bytes": archive_path.stat().st_size,
            "sha256": _calculate_sha256(archive_path),
            "format": "zip",
        },
    }


def verify_execution_artifact_archive(
    archive_path: Path,
    manifest: dict[str, Any],
) -> None:
    """Verify archive checksum, ZIP integrity, and every manifest entry."""
    if not isinstance(manifest, dict):
        raise TypeError("Artifact manifest must be a dictionary.")

    archive_metadata = manifest.get("archive")

    if not isinstance(archive_metadata, dict):
        raise TypeError("Artifact archive metadata must be a dictionary.")

    expected_archive_hash = archive_metadata.get("sha256")
    expected_archive_size = archive_metadata.get("size_bytes")

    if (
        not _is_valid_sha256(expected_archive_hash)
        or not isinstance(expected_archive_size, int)
        or isinstance(expected_archive_size, bool)
        or expected_archive_size < 0
    ):
        raise ValueError("Invalid artifact archive metadata.")

    if not archive_path.is_file() or archive_path.is_symlink():
        raise ValueError("Artifact archive is not a regular file.")

    if archive_path.stat().st_size != expected_archive_size:
        raise ValueError("Artifact archive size mismatch.")

    if _calculate_sha256(archive_path) != expected_archive_hash:
        raise ValueError("Artifact archive checksum mismatch.")

    expected_artifacts = manifest.get("artifacts")

    if not isinstance(expected_artifacts, list):
        raise TypeError("Artifact manifest entries must be a list.")

    if len(expected_artifacts) > MAX_ARTIFACT_FILES:
        raise ValueError("Artifact manifest exceeds the maximum file count.")

    expected_files: dict[str, dict[str, Any]] = {}
    expected_total_bytes = 0

    for item in expected_artifacts:
        if not isinstance(item, dict):
            raise TypeError("Artifact manifest entry must be a dictionary.")

        relative_path = item.get("path")
        size_bytes = item.get("size_bytes")
        sha256 = item.get("sha256")

        if not isinstance(relative_path, str) or not relative_path:
            raise ValueError("Invalid artifact manifest path.")

        relative = Path(relative_path)

        if (
            relative.is_absolute()
            or ".." in relative.parts
            or "\\" in relative_path
            or relative_path.startswith("/")
            or relative_path in expected_files
        ):
            raise ValueError("Invalid or duplicate artifact manifest path.")

        if (
            not isinstance(size_bytes, int)
            or isinstance(size_bytes, bool)
            or size_bytes < 0
            or size_bytes > MAX_ARTIFACT_FILE_BYTES
            or not _is_valid_sha256(sha256)
        ):
            raise ValueError("Invalid artifact manifest entry.")

        expected_total_bytes += size_bytes

        if expected_total_bytes > MAX_ARTIFACT_TOTAL_BYTES:
            raise ValueError("Artifact manifest exceeds the maximum total size.")

        expected_files[relative_path] = item

    if len(expected_files) != len(expected_artifacts):
        raise ValueError("Artifact manifest contains duplicate entries.")

    try:
        with zipfile.ZipFile(archive_path, "r") as archive:
            actual_names = archive.namelist()

            if (
                len(actual_names) != len(expected_files)
                or len(set(actual_names)) != len(actual_names)
                or set(actual_names) != set(expected_files)
            ):
                raise ValueError("Artifact archive contents do not match manifest.")

            actual_total_bytes = 0

            for name, item in expected_files.items():
                digest = hashlib.sha256()
                size = 0

                with archive.open(name, "r") as source:
                    while chunk := source.read(1024 * 1024):
                        size += len(chunk)

                        if size > MAX_ARTIFACT_FILE_BYTES:
                            raise ValueError(
                                f"Artifact exceeds maximum file size: {name}"
                            )

                        digest.update(chunk)

                if size != item["size_bytes"]:
                    raise ValueError(f"Artifact size mismatch: {name}")

                if digest.hexdigest() != item["sha256"]:
                    raise ValueError(f"Artifact checksum mismatch: {name}")

                actual_total_bytes += size

            if actual_total_bytes > MAX_ARTIFACT_TOTAL_BYTES:
                raise ValueError("Artifact archive exceeds maximum total size.")

    except (
        zipfile.BadZipFile,
        zipfile.LargeZipFile,
        RuntimeError,
        OSError,
    ) as exc:
        raise ValueError("Artifact archive is corrupted or unreadable.") from exc
