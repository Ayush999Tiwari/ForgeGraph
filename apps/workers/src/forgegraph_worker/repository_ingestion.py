import asyncio
import shutil
import tarfile
import tempfile
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

import httpx

from forgegraph_worker.cartograph.language_registry import (
    get_supported_extensions,
)

GITHUB_API = "https://api.github.com"

MAX_ARCHIVE_SIZE = 100 * 1024 * 1024  # 100 MB
MAX_EXTRACTED_SIZE = 200 * 1024 * 1024  # 200 MB
MAX_FILE_SIZE = 5 * 1024 * 1024  # 5 MB
MAX_SOURCE_FILES = 10_000
MAX_SCIP_INDEX_SIZE = 50 * 1024 * 1024
SCIP_INDEX_PATHS = {
    ('.forgegraph', 'scip', 'index.scip.json'),
    ('.scip', 'index.scip.json'),
}


SUPPORTED_EXTENSIONS = get_supported_extensions()


IGNORED_DIRECTORIES = {
    ".git",
    ".next",
    ".venv",
    "venv",
    "__pycache__",
    "node_modules",
    "dist",
    "build",
    "coverage",
    ".turbo",
    ".cache",
    ".forgegraph",
    ".forgegraph-artifacts",
    "forgegraph-artifacts",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    ".tox",
    ".nox",
    ".hypothesis",
}


class RepositoryIngestionError(Exception):
    """Raised when repository snapshot ingestion fails."""


async def download_repository_snapshot(
    full_name: str,
    default_branch: str,
    access_token: str,
    commit_sha: str | None = None,
    include_all_files: bool = False,
) -> dict:
    workspace = Path(tempfile.mkdtemp(prefix="forgegraph-ingestion-"))

    archive_path = workspace / "repository.tar.gz"
    source_path = workspace / "source"
    source_path.mkdir()

    headers = {
        "Authorization": f"Bearer {access_token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }

    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(60.0, connect=15.0),
            follow_redirects=True,
        ) as client:
            if commit_sha is None:
                commit_response = await client.get(
                    f"{GITHUB_API}/repos/{full_name}/commits/{default_branch}",
                    headers=headers,
                )

                if commit_response.status_code != 200:
                    raise RepositoryIngestionError(
                        "Unable to resolve repository commit."
                    )

                commit_sha = commit_response.json().get("sha")

                if not commit_sha:
                    raise RepositoryIngestionError(
                        "GitHub returned an invalid commit response."
                    )

            if (
                not isinstance(commit_sha, str)
                or len(commit_sha) not in {40, 64}
                or any(char not in "0123456789abcdef" for char in commit_sha.lower())
            ):
                raise RepositoryIngestionError("Invalid repository commit SHA.")

            downloaded_size = 0
            print(
                "FORGEGRAPH_ARCHIVE_REQUEST",
                f"url={GITHUB_API}/repos/{full_name}/tarball/{commit_sha}",
                f"repository={full_name}",
                f"commit={commit_sha}",
                flush=True,
            )

            try:
                async with client.stream(
                    "GET",
                    f"{GITHUB_API}/repos/{full_name}/tarball/{commit_sha}",
                    headers=headers,
                ) as response:
                    if response.status_code != 200:
                        raise RepositoryIngestionError(
                            "Unable to download repository snapshot."
                        )

                    content_length = response.headers.get("content-length")

                    if content_length:
                        try:
                            if int(content_length) > MAX_ARCHIVE_SIZE:
                                raise RepositoryIngestionError(
                                    "Repository archive exceeds the download limit."
                                )
                        except ValueError as exc:
                            raise RepositoryIngestionError(
                                "GitHub returned an invalid archive size."
                            ) from exc

                    with archive_path.open("wb") as archive_file:
                        async for chunk in response.aiter_bytes():
                            downloaded_size += len(chunk)

                            if downloaded_size > MAX_ARCHIVE_SIZE:
                                raise RepositoryIngestionError(
                                    "Repository archive exceeds the download limit."
                                )

                            await asyncio.to_thread(
                                archive_file.write,
                                chunk,
                            )

            except httpx.ConnectTimeout as exc:
                failed_url = str(exc.request.url) if exc.request else ""
                failed_host = urlsplit(failed_url).hostname or "unknown"

                print(
                    f"FORGEGRAPH_CONNECT_TIMEOUT host={failed_host}",
                    flush=True,
                )
                raise

        files = await asyncio.to_thread(
            _extract_source_files,
            archive_path,
            source_path,
            include_all_files,
        )
        scip_index_path = await asyncio.to_thread(
            _extract_scip_index,
            archive_path,
            workspace,
        )

        archive_path.unlink(missing_ok=True)

        if not files:
            raise RepositoryIngestionError(
                "No usable files found in repository snapshot."
            )

        return {
            "workspace": str(workspace),
            "source_path": str(source_path),
            "commit_sha": commit_sha,
            "file_count": len(files),
            "files": files,
            "scip_index_path": scip_index_path,
            "archive_size": downloaded_size,
        }

    except Exception:
        await asyncio.to_thread(shutil.rmtree, workspace, True)
        raise

def _extract_scip_index(
    archive_path: Path,
    workspace: Path,
) -> str | None:
    """Extract only an explicitly placed SCIP JSON sidecar from the archive."""
    matches = []

    try:
        with tarfile.open(archive_path, mode="r:gz") as archive:
            for member in archive:
                if not member.isfile():
                    continue

                parts = PurePosixPath(member.name).parts
                if len(parts) < 2:
                    continue

                relative_parts = parts[1:]
                if tuple(relative_parts) not in SCIP_INDEX_PATHS:
                    continue

                if member.size <= 0 or member.size > MAX_SCIP_INDEX_SIZE:
                    raise RepositoryIngestionError(
                        "SCIP index exceeds the 50 MB import limit."
                    )
                matches.append(member)

            if len(matches) > 1:
                raise RepositoryIngestionError(
                    "Repository contains multiple SCIP index sidecars."
                )
            if not matches:
                return None

            source_file = archive.extractfile(matches[0])
            if source_file is None:
                raise RepositoryIngestionError(
                    "Unable to read the SCIP index sidecar."
                )

            destination = (workspace / "scip-index.json").resolve()
            if not destination.is_relative_to(workspace.resolve()):
                raise RepositoryIngestionError("Unsafe SCIP index destination.")

            with source_file, destination.open("xb") as output_file:
                copied = 0
                while chunk := source_file.read(1024 * 1024):
                    copied += len(chunk)
                    if copied > MAX_SCIP_INDEX_SIZE:
                        raise RepositoryIngestionError(
                            "SCIP index exceeds the 50 MB import limit."
                        )
                    output_file.write(chunk)

            return str(destination)

    except RepositoryIngestionError:
        raise
    except (tarfile.TarError, OSError) as exc:
        raise RepositoryIngestionError(
            "Unable to safely extract SCIP index sidecar."
        ) from exc


def _extract_source_files(
    archive_path: Path,
    source_path: Path,
    include_all_files: bool = False,
) -> list[str]:
    extracted_files = []
    total_extracted_size = 0
    seen_paths = set()
    source_root = source_path.resolve()

    try:
        with tarfile.open(archive_path, mode="r:gz") as archive:
            for member in archive:
                if not member.isfile():
                    continue

                archive_parts = PurePosixPath(member.name).parts

                if len(archive_parts) < 2:
                    continue

                relative_parts = archive_parts[1:]

                if not relative_parts or any(
                    part in {"", ".", ".."} for part in relative_parts
                ):
                    continue

                if any(
                    part in IGNORED_DIRECTORIES
                    for part in relative_parts[:-1]
                ):
                    continue

                relative_path = Path(*relative_parts)

                if (
                    not include_all_files
                    and relative_path.suffix.lower() not in SUPPORTED_EXTENSIONS
                ):
                    continue

                if member.size < 0 or member.size > MAX_FILE_SIZE:
                    continue

                total_extracted_size += member.size

                if total_extracted_size > MAX_EXTRACTED_SIZE:
                    raise RepositoryIngestionError(
                        "Repository extracted content exceeds the size limit."
                    )

                if len(extracted_files) >= MAX_SOURCE_FILES:
                    raise RepositoryIngestionError(
                        "Repository contains too many files."
                    )

                destination = (source_root / relative_path).resolve()

                if not destination.is_relative_to(source_root):
                    raise RepositoryIngestionError(
                        "Unsafe archive file path detected."
                    )

                relative_string = relative_path.as_posix()

                if relative_string in seen_paths:
                    raise RepositoryIngestionError(
                        "Duplicate archive file path detected."
                    )

                seen_paths.add(relative_string)

                destination.parent.mkdir(parents=True, exist_ok=True)

                source_file = archive.extractfile(member)

                if source_file is None:
                    continue

                with source_file, destination.open("xb") as output_file:
                    shutil.copyfileobj(source_file, output_file)

                extracted_files.append(relative_string)

    except RepositoryIngestionError:
        raise
    except (tarfile.TarError, OSError) as exc:
        raise RepositoryIngestionError(
            "Unable to safely extract repository archive."
        ) from exc

    return extracted_files


async def cleanup_repository_workspace(
    workspace: str,
) -> None:
    await asyncio.to_thread(
        shutil.rmtree,
        workspace,
        True,
    )

async def get_changed_repository_files(
    full_name: str,
    base_commit: str,
    head_commit: str,
    access_token: str,
) -> dict:
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }

    changed_files = {
        "added": [],
        "modified": [],
        "removed": [],
        "renamed": [],
    }

    async with httpx.AsyncClient(
        timeout=httpx.Timeout(60.0, connect=15.0),
        follow_redirects=True,
    ) as client:
        response = await client.get(
            f"{GITHUB_API}/repos/{full_name}/compare/{base_commit}...{head_commit}",
            headers=headers,
            params={"per_page": 100},
        )

        if response.status_code != 200:
            raise RepositoryIngestionError(
                "Unable to compare repository commits."
            )

        try:
            data = response.json()
        except ValueError as exc:
            raise RepositoryIngestionError(
                "GitHub returned an invalid comparison response."
            ) from exc

        files = data.get("files")

        if not isinstance(files, list):
            raise RepositoryIngestionError(
                "GitHub returned an invalid changed-files list."
            )

        if len(files) >= 300:
            raise RepositoryIngestionError(
                "Changed-file limit reached. Full repository indexing required."
            )

        for file in files:
            filename = file.get("filename")
            previous_filename = file.get("previous_filename")
            status_value = file.get("status")

            if not filename:
                continue

            if status_value == "added":
                changed_files["added"].append(filename)

            elif status_value == "modified":
                changed_files["modified"].append(filename)

            elif status_value == "removed":
                changed_files["removed"].append(filename)

            elif status_value == "renamed":
                if previous_filename:
                    changed_files["removed"].append(previous_filename)

                changed_files["renamed"].append(filename)

    return changed_files