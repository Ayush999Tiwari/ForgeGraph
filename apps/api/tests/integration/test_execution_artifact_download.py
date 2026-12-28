import hashlib
import json
import zipfile
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import HTTPException

from forgegraph_api.models.conversation import Conversation
from forgegraph_api.models.execution import Execution
from forgegraph_api.models.user import User
from forgegraph_api.v1.endpoints.executions import (
    download_execution_artifacts,
)


async def create_execution(db_session, status="completed"):
    user = User(
        email=f"{uuid4().hex}@example.com",
        password_hash="test-hash",
        is_active=True,
    )
    db_session.add(user)
    await db_session.flush()

    conversation = Conversation(
        user_id=user.id,
        title="Artifact download test",
    )
    db_session.add(conversation)
    await db_session.flush()

    execution = Execution(
        conversation_id=conversation.id,
        status=status,
        input="Generate a test artifact",
        runtime_profile="python",
    )
    db_session.add(execution)
    await db_session.flush()

    return user, execution


def create_archive_metadata(
    execution: Execution,
    archive_path: Path,
    content: bytes = b"ForgeGraph artifact",
) -> Path:
    """Create a valid ZIP archive and persist its integrity manifest."""
    artifact_name = "result.txt"

    with zipfile.ZipFile(
        archive_path,
        mode="w",
        compression=zipfile.ZIP_DEFLATED,
    ) as archive:
        archive.writestr(artifact_name, content)

    execution.output = json.dumps(
        {
            "artifacts": {
                "artifact_count": 1,
                "total_size_bytes": len(content),
                "skipped_files": 0,
                "artifacts": [
                    {
                        "path": artifact_name,
                        "size_bytes": len(content),
                        "sha256": hashlib.sha256(content).hexdigest(),
                        "mime_type": "text/plain",
                    }
                ],
                "archive": {
                    "filename": archive_path.name,
                    "size_bytes": archive_path.stat().st_size,
                    "sha256": hashlib.sha256(archive_path.read_bytes()).hexdigest(),
                    "format": "zip",
                },
            }
        }
    )

    return archive_path


def set_missing_archive_metadata(
    execution: Execution,
    archive_path: Path,
    content: bytes = b"ForgeGraph artifact",
) -> None:
    """Persist valid-looking metadata without creating the archive."""
    execution.output = json.dumps(
        {
            "artifacts": {
                "artifact_count": 1,
                "total_size_bytes": len(content),
                "skipped_files": 0,
                "artifacts": [
                    {
                        "path": "result.txt",
                        "size_bytes": len(content),
                        "sha256": hashlib.sha256(content).hexdigest(),
                        "mime_type": "text/plain",
                    }
                ],
                "archive": {
                    "filename": archive_path.name,
                    "size_bytes": 0,
                    "sha256": hashlib.sha256(b"").hexdigest(),
                    "format": "zip",
                },
            }
        }
    )


@pytest.mark.asyncio
async def test_owner_can_download_completed_artifacts(
    db_session,
    tmp_path,
    monkeypatch,
):
    user, execution = await create_execution(db_session)

    storage = tmp_path / "artifacts"
    storage.mkdir()

    archive_path = storage / f"{execution.id}.zip"
    create_archive_metadata(execution, archive_path)

    monkeypatch.setenv("FORGEGRAPH_ARTIFACTS_DIR", str(storage))

    response = await download_execution_artifacts(
        execution.id,
        user,
        db_session,
    )

    assert Path(response.path) == archive_path
    assert response.media_type == "application/zip"
    assert response.filename == f"forgegraph-{execution.id}.zip"


@pytest.mark.asyncio
async def test_another_user_cannot_download_execution_artifacts(
    db_session,
    tmp_path,
    monkeypatch,
):
    _, execution = await create_execution(db_session)
    other_user, _ = await create_execution(db_session)

    storage = tmp_path / "artifacts"
    storage.mkdir()

    archive_path = storage / f"{execution.id}.zip"
    create_archive_metadata(execution, archive_path)

    monkeypatch.setenv("FORGEGRAPH_ARTIFACTS_DIR", str(storage))

    with pytest.raises(HTTPException) as exc:
        await download_execution_artifacts(
            execution.id,
            other_user,
            db_session,
        )

    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_incomplete_execution_cannot_be_downloaded(
    db_session,
    tmp_path,
    monkeypatch,
):
    user, execution = await create_execution(
        db_session,
        status="running",
    )

    storage = tmp_path / "artifacts"
    storage.mkdir()

    archive_path = storage / f"{execution.id}.zip"
    create_archive_metadata(execution, archive_path)

    monkeypatch.setenv("FORGEGRAPH_ARTIFACTS_DIR", str(storage))

    with pytest.raises(HTTPException) as exc:
        await download_execution_artifacts(
            execution.id,
            user,
            db_session,
        )

    assert exc.value.status_code == 409


@pytest.mark.asyncio
async def test_missing_archive_returns_404(
    db_session,
    tmp_path,
    monkeypatch,
):
    user, execution = await create_execution(db_session)

    storage = tmp_path / "artifacts"
    storage.mkdir()

    archive_path = storage / f"{execution.id}.zip"
    set_missing_archive_metadata(execution, archive_path)

    monkeypatch.setenv("FORGEGRAPH_ARTIFACTS_DIR", str(storage))

    with pytest.raises(HTTPException) as exc:
        await download_execution_artifacts(
            execution.id,
            user,
            db_session,
        )

    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_archive_symlink_cannot_escape_storage(
    db_session,
    tmp_path,
    monkeypatch,
):
    user, execution = await create_execution(db_session)

    storage = tmp_path / "artifacts"
    storage.mkdir()

    archive_path = storage / f"{execution.id}.zip"
    set_missing_archive_metadata(execution, archive_path)

    outside = tmp_path / "outside.zip"
    outside.write_bytes(b"outside artifact")

    try:
        archive_path.symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("Symlink creation is unavailable on this system.")

    monkeypatch.setenv("FORGEGRAPH_ARTIFACTS_DIR", str(storage))

    with pytest.raises(HTTPException) as exc:
        await download_execution_artifacts(
            execution.id,
            user,
            db_session,
        )

    assert exc.value.status_code == 400
    assert exc.value.detail == "Invalid artifact path."


@pytest.mark.asyncio
async def test_corrupted_archive_is_rejected(
    db_session,
    tmp_path,
    monkeypatch,
):
    user, execution = await create_execution(db_session)

    storage = tmp_path / "artifacts"
    storage.mkdir()

    archive_path = storage / f"{execution.id}.zip"
    create_archive_metadata(execution, archive_path)
    archive_path.write_bytes(b"not a valid ZIP")

    monkeypatch.setenv("FORGEGRAPH_ARTIFACTS_DIR", str(storage))

    with pytest.raises(HTTPException) as exc:
        await download_execution_artifacts(
            execution.id,
            user,
            db_session,
        )

    assert exc.value.status_code == 409


@pytest.mark.asyncio
async def test_archive_checksum_mismatch_is_rejected(
    db_session,
    tmp_path,
    monkeypatch,
):
    user, execution = await create_execution(db_session)

    storage = tmp_path / "artifacts"
    storage.mkdir()

    archive_path = storage / f"{execution.id}.zip"
    create_archive_metadata(execution, archive_path)
    archive_path.write_bytes(b"tampered archive")

    monkeypatch.setenv("FORGEGRAPH_ARTIFACTS_DIR", str(storage))

    with pytest.raises(HTTPException) as exc:
        await download_execution_artifacts(
            execution.id,
            user,
            db_session,
        )

    assert exc.value.status_code == 409


@pytest.mark.asyncio
async def test_missing_integrity_metadata_is_rejected(
    db_session,
    tmp_path,
    monkeypatch,
):
    user, execution = await create_execution(db_session)

    storage = tmp_path / "artifacts"
    storage.mkdir()

    archive_path = storage / f"{execution.id}.zip"

    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("result.txt", "test")

    execution.output = json.dumps({"artifacts": {"artifacts": []}})

    monkeypatch.setenv("FORGEGRAPH_ARTIFACTS_DIR", str(storage))

    with pytest.raises(HTTPException) as exc:
        await download_execution_artifacts(
            execution.id,
            user,
            db_session,
        )

    assert exc.value.status_code == 409
