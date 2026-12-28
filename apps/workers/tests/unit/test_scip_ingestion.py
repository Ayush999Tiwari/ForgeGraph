import io
import tarfile

import pytest

from forgegraph_worker.repository_ingestion import (
    RepositoryIngestionError,
    _extract_scip_index,
)


def create_archive(path, entries: dict[str, bytes]) -> None:
    with tarfile.open(path, mode="w:gz") as archive:
        for name, content in entries.items():
            info = tarfile.TarInfo(name=name)
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))


def test_extracts_only_explicit_scip_sidecar(tmp_path) -> None:
    archive_path = tmp_path / "repository.tar.gz"
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    create_archive(
        archive_path,
        {
            "repo/.forgegraph/scip/index.scip.json": b'{"documents":[]}',
            "repo/src/app.py": b"print('hello')",
        },
    )

    result = _extract_scip_index(archive_path, workspace)

    assert result is not None
    assert (workspace / "scip-index.json").read_bytes() == b'{"documents":[]}'


def test_missing_scip_sidecar_returns_none(tmp_path) -> None:
    archive_path = tmp_path / "repository.tar.gz"
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    create_archive(
        archive_path,
        {"repo/src/app.py": b"print('hello')"},
    )

    assert _extract_scip_index(archive_path, workspace) is None


def test_multiple_scip_sidecars_are_rejected(tmp_path) -> None:
    archive_path = tmp_path / "repository.tar.gz"
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    create_archive(
        archive_path,
        {
            "repo/.forgegraph/scip/index.scip.json": b'{"documents":[]}',
            "repo/.scip/index.scip.json": b'{"documents":[]}',
        },
    )

    with pytest.raises(
        RepositoryIngestionError,
        match="multiple SCIP index sidecars",
    ):
        _extract_scip_index(archive_path, workspace)
