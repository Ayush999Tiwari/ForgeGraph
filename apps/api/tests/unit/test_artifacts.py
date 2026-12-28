import hashlib
import zipfile
from uuid import uuid4

import pytest

from forgegraph_api.core import artifacts


def test_collects_artifact_metadata_and_sha256(tmp_path):
    content = b"ForgeGraph artifact integrity"
    artifact_file = tmp_path / "result.txt"
    artifact_file.write_bytes(content)

    manifest = artifacts.collect_execution_artifacts(tmp_path)

    assert manifest["artifact_count"] == 1
    assert manifest["total_size_bytes"] == len(content)
    assert manifest["skipped_files"] == 0

    item = manifest["artifacts"][0]
    assert item["path"] == "result.txt"
    assert item["size_bytes"] == len(content)
    assert item["sha256"] == hashlib.sha256(content).hexdigest()
    assert item["mime_type"] == "text/plain"


def test_excludes_sensitive_files(tmp_path):
    (tmp_path / ".env").write_text("SECRET=value")
    (tmp_path / "credentials.json").write_text("{}")
    (tmp_path / "private.pem").write_text("private key")
    (tmp_path / "application.py").write_text("print('safe')")

    manifest = artifacts.collect_execution_artifacts(tmp_path)

    paths = {item["path"] for item in manifest["artifacts"]}

    assert paths == {"application.py"}
    assert manifest["skipped_files"] == 3


def test_skips_symlinked_files_and_directories(tmp_path):
    outside = tmp_path.parent / f"{tmp_path.name}-outside.txt"
    outside.write_text("outside workspace")

    linked_file = tmp_path / "linked.txt"
    linked_directory = tmp_path / "linked-directory"

    try:
        linked_file.symlink_to(outside)
        linked_directory.symlink_to(outside.parent, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("Symlink creation is unavailable on this system.")

    (tmp_path / "normal.txt").write_text("inside workspace")

    manifest = artifacts.collect_execution_artifacts(tmp_path)

    paths = {item["path"] for item in manifest["artifacts"]}

    assert paths == {"normal.txt"}
    assert manifest["skipped_files"] == 1


def test_rejects_non_directory_workspace(tmp_path):
    file_path = tmp_path / "not-a-directory"
    file_path.write_text("content")

    with pytest.raises(ValueError, match="must be a directory"):
        artifacts.collect_execution_artifacts(file_path)


def test_archive_contents_match_manifest_hashes(tmp_path, monkeypatch):
    (tmp_path / "main.py").write_text("print('ForgeGraph')")
    (tmp_path / "output.txt").write_text("execution completed")

    storage = tmp_path / "artifact-storage"
    monkeypatch.setenv("FORGEGRAPH_ARTIFACTS_DIR", str(storage))

    execution_id = uuid4()
    manifest = artifacts.create_execution_artifact_archive(
        tmp_path,
        execution_id,
    )

    archive_path = storage / f"{execution_id}.zip"

    assert archive_path.is_file()
    assert manifest["archive"]["format"] == "zip"
    assert manifest["archive"]["size_bytes"] == archive_path.stat().st_size

    with zipfile.ZipFile(archive_path) as archive:
        assert set(archive.namelist()) == {
            item["path"] for item in manifest["artifacts"]
        }

        for item in manifest["artifacts"]:
            archived_content = archive.read(item["path"])

            assert len(archived_content) == item["size_bytes"]
            assert hashlib.sha256(archived_content).hexdigest() == item["sha256"]


def test_rejects_artifact_path_outside_workspace(tmp_path, monkeypatch):
    outside = tmp_path.parent / f"{tmp_path.name}-outside.txt"
    outside.write_text("must not be archived")

    monkeypatch.setenv(
        "FORGEGRAPH_ARTIFACTS_DIR",
        str(tmp_path / "artifact-storage"),
    )

    malicious_manifest = {
        "artifact_count": 1,
        "total_size_bytes": outside.stat().st_size,
        "skipped_files": 0,
        "artifacts": [
            {
                "path": "../" + outside.name,
                "size_bytes": outside.stat().st_size,
                "sha256": "invalid",
                "mime_type": "text/plain",
            }
        ],
    }

    monkeypatch.setattr(
        artifacts,
        "collect_execution_artifacts",
        lambda workspace: malicious_manifest,
    )

    with pytest.raises(ValueError, match="Invalid artifact relative path"):
        artifacts.create_execution_artifact_archive(
            tmp_path,
            uuid4(),
        )

    storage = tmp_path / "artifact-storage"
    assert not list(storage.glob("*.zip")) if storage.exists() else True


def test_archive_does_not_include_sensitive_files(tmp_path, monkeypatch):
    (tmp_path / "safe.txt").write_text("safe")
    (tmp_path / ".env").write_text("SECRET=value")

    monkeypatch.setenv(
        "FORGEGRAPH_ARTIFACTS_DIR",
        str(tmp_path / "artifact-storage"),
    )

    execution_id = uuid4()
    manifest = artifacts.create_execution_artifact_archive(
        tmp_path,
        execution_id,
    )

    archive_path = tmp_path / "artifact-storage" / f"{execution_id}.zip"

    with zipfile.ZipFile(archive_path) as archive:
        names = set(archive.namelist())

    assert names == {"safe.txt"}
    assert all(item["path"] != ".env" for item in manifest["artifacts"])
