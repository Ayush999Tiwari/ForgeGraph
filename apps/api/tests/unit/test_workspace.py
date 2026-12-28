import uuid

import pytest

from forgegraph_api.core.workspace import (
    MAX_READ_BYTES,
    WorkspaceError,
    create_execution_workspace,
    list_workspace_files,
    read_workspace_file,
    resolve_workspace_path,
    write_workspace_file,
)


@pytest.fixture
def workspace(tmp_path):
    return tmp_path


def test_create_execution_workspace(workspace, monkeypatch):
    monkeypatch.setenv("FORGEGRAPH_WORKSPACE_ROOT", str(workspace))

    execution_id = uuid.uuid4()
    result = create_execution_workspace(execution_id)

    assert result.is_dir()
    assert result.name == str(execution_id)


def test_create_generation_workspace(workspace, monkeypatch):
    monkeypatch.setenv("FORGEGRAPH_WORKSPACE_ROOT", str(workspace))

    result = create_execution_workspace(uuid.uuid4(), 2)

    assert result.is_dir()
    assert result.name == "generation-2"


@pytest.mark.parametrize("generation", [0, -1])
def test_invalid_generation_rejected(workspace, monkeypatch, generation):
    monkeypatch.setenv("FORGEGRAPH_WORKSPACE_ROOT", str(workspace))

    with pytest.raises(WorkspaceError):
        create_execution_workspace(uuid.uuid4(), generation)


@pytest.mark.parametrize(
    "path",
    [
        "",
        "../secret.txt",
        "folder/../../secret.txt",
        "/etc/passwd",
        "C:\\Windows\\system.ini",
        "..\\secret.txt",
        "folder\\..\\secret.txt",
        "bad\x00name.txt",
    ],
)
def test_unsafe_workspace_paths_rejected(workspace, path):
    with pytest.raises(WorkspaceError):
        resolve_workspace_path(workspace, path)


def test_resolve_valid_relative_path(workspace):
    result = resolve_workspace_path(workspace, "src/main.py")

    assert result == (workspace / "src" / "main.py").resolve()


def test_write_and_read_file(workspace):
    written = write_workspace_file(
        workspace,
        "src/main.py",
        "print('ForgeGraph')",
    )

    assert written["success"] is True
    assert written["path"] == "src/main.py"
    assert written["size_bytes"] == len(b"print('ForgeGraph')")

    read = read_workspace_file(workspace, "src/main.py")

    assert read["content"] == "print('ForgeGraph')"
    assert read["path"] == "src/main.py"


def test_write_updates_existing_file(workspace):
    write_workspace_file(workspace, "app.py", "old")
    write_workspace_file(workspace, "app.py", "new")

    assert read_workspace_file(workspace, "app.py")["content"] == "new"


def test_write_rejects_non_string_content(workspace):
    with pytest.raises(TypeError):
        write_workspace_file(workspace, "app.py", 123)


def test_write_rejects_null_bytes(workspace):
    with pytest.raises(WorkspaceError):
        write_workspace_file(workspace, "app.py", "hello\x00world")


def test_write_rejects_oversized_content(workspace):
    content = "x" * (MAX_READ_BYTES + 1)

    with pytest.raises(WorkspaceError):
        write_workspace_file(workspace, "large.txt", content)


def test_read_rejects_oversized_file(workspace):
    (workspace / "large.txt").write_bytes(b"x" * (MAX_READ_BYTES + 1))

    with pytest.raises(WorkspaceError):
        read_workspace_file(workspace, "large.txt")


def test_read_rejects_missing_file(workspace):
    with pytest.raises(WorkspaceError):
        read_workspace_file(workspace, "missing.txt")


def test_read_rejects_binary_file(workspace):
    (workspace / "binary.dat").write_bytes(b"\xff\xfe\xfd")

    with pytest.raises(WorkspaceError):
        read_workspace_file(workspace, "binary.dat")


def test_list_workspace_files_ignores_build_directories(workspace):
    (workspace / "app.py").write_text("print('ok')", encoding="utf-8")

    ignored = workspace / "node_modules"
    ignored.mkdir()
    (ignored / "dependency.js").write_text("ignored", encoding="utf-8")

    files = list_workspace_files(workspace)

    assert [item["path"] for item in files] == ["app.py"]


def test_list_requires_existing_workspace(tmp_path):
    with pytest.raises(WorkspaceError):
        list_workspace_files(tmp_path / "missing")
