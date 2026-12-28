import io
import tarfile

from forgegraph_worker.repository_ingestion import _extract_scip_index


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

    result, error = _extract_scip_index(archive_path, workspace)

    assert result is not None
    assert error is None
    assert (workspace / "scip-index.json").read_bytes() == b'{"documents":[]}'


def test_missing_scip_sidecar_returns_none(tmp_path) -> None:
    archive_path = tmp_path / "repository.tar.gz"
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    create_archive(
        archive_path,
        {"repo/src/app.py": b"print('hello')"},
    )

    assert _extract_scip_index(archive_path, workspace) == (None, None)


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

    result, error = _extract_scip_index(archive_path, workspace)

    assert result is None
    assert error == "Repository contains multiple SCIP index sidecars."


def test_oversized_scip_sidecar_is_rejected_without_aborting_ingestion(
    tmp_path,
    monkeypatch,
) -> None:
    from forgegraph_worker import repository_ingestion

    archive_path = tmp_path / "repository.tar.gz"
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    create_archive(
        archive_path,
        {"repo/.forgegraph/scip/index.scip.json": b"0123456789"},
    )
    monkeypatch.setattr(repository_ingestion, "MAX_SCIP_INDEX_SIZE", 5)

    result, error = _extract_scip_index(archive_path, workspace)

    assert result is None
    assert error == "SCIP index exceeds the 50 MB import limit."
