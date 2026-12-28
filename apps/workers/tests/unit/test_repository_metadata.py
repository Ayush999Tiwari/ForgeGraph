from pathlib import Path

from forgegraph_worker.cartograph.indexer import (
    collect_repository_metadata,
    discover_source_files,
)


def test_collect_repository_metadata_includes_inventory_and_redacted_manifests(
    tmp_path: Path,
) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "private_uploads").mkdir()
    (tmp_path / "node_modules" / "example").mkdir(parents=True)

    (tmp_path / "src" / "main.py").write_text("print('hello')", encoding="utf-8")
    (tmp_path / "package.json").write_text(
        '{"name":"sample","scripts":{"test":"vitest"},"API_KEY":"do-not-leak"}',
        encoding="utf-8",
    )
    (tmp_path / ".env").write_text("API_KEY=top-secret", encoding="utf-8")
    (tmp_path / "private_uploads" / "document.pdf").write_bytes(b"private")
    (tmp_path / "node_modules" / "example" / "index.js").write_text(
        "module.exports = true",
        encoding="utf-8",
    )

    result = collect_repository_metadata(tmp_path)

    assert "src/main.py" in result["file_paths"]
    assert "package.json" in result["file_paths"]
    assert ".env" not in result["file_paths"]
    assert "private_uploads/document.pdf" not in result["file_paths"]
    assert "node_modules/example/index.js" not in result["file_paths"]

    manifest = next(
        item for item in result["manifest_files"]
        if item["file_path"] == "package.json"
    )
    assert "do-not-leak" not in manifest["content"]
    assert "[REDACTED]" in manifest["content"]


def test_collect_repository_metadata_redacts_credential_urls(
    tmp_path: Path,
) -> None:
    (tmp_path / "requirements.txt").write_text(
        "package @ https://user:password@example.com/private.git\n",
        encoding="utf-8",
    )

    result = collect_repository_metadata(tmp_path)
    manifest = result["manifest_files"][0]

    assert "user:password@" not in manifest["content"]
    assert "https://[REDACTED]@" in manifest["content"]


def test_discover_source_files_excludes_forgegraph_runtime_directories(
    tmp_path: Path,
) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / ".forgegraph" / "workspaces" / "run").mkdir(parents=True)
    (tmp_path / ".forgegraph-artifacts").mkdir()

    (tmp_path / "src" / "main.py").write_text(
        "print('source')",
        encoding="utf-8",
    )
    (tmp_path / ".forgegraph" / "workspaces" / "run" / "generated.py").write_text(
        "print('runtime')",
        encoding="utf-8",
    )
    (tmp_path / ".forgegraph-artifacts" / "generated.py").write_text(
        "print('artifact')",
        encoding="utf-8",
    )

    assert discover_source_files(tmp_path) == ["src/main.py"]
