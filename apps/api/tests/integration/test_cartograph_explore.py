from datetime import UTC, datetime
from uuid import uuid4

import pytest

from forgegraph_api.core.tool_registry import tool_registry
from forgegraph_api.models.cartograph import (
    CodeEmbedding,
    IndexedFile,
    IndexedSymbol,
    RepositoryIndex,
)
from forgegraph_api.models.project import Project
from forgegraph_api.models.repository import Repository
from forgegraph_api.models.user import User


@pytest.mark.asyncio
async def test_cartograph_explore_reads_project_index_through_tool_registry(
    db_session,
) -> None:
    user = User(
        email=f"{uuid4()}@cartograph-tool.local",
        password_hash="test-hash",
    )
    db_session.add(user)
    await db_session.flush()

    project = Project(
        user_id=user.id,
        name="Cartograph tool integration",
        slug=f"cartograph-{uuid4().hex[:12]}",
    )
    db_session.add(project)
    await db_session.flush()

    repository = Repository(
        project_id=project.id,
        provider="github",
        external_id=f"cartograph-{uuid4().hex[:12]}",
        name="cartograph-fixture",
        full_name=f"fixture/cartograph-{uuid4().hex[:12]}",
        clone_url="https://github.com/fixture/cartograph-fixture.git",
        default_branch="main",
    )
    db_session.add(repository)
    await db_session.flush()

    index = RepositoryIndex(
        repository_id=repository.id,
        commit_sha="b" * 40,
        status="completed",
        file_count=1,
        symbol_count=1,
        dependency_count=0,
        indexed_at=datetime.now(UTC),
        metadata_json={},
    )
    db_session.add(index)
    await db_session.flush()

    indexed_file = IndexedFile(
        index_id=index.id,
        file_path="src/service.py",
        language="python",
        has_syntax_errors=False,
        symbol_count=1,
        import_count=0,
        imports_json=[],
    )
    db_session.add(indexed_file)
    await db_session.flush()

    db_session.add_all(
        [
            IndexedSymbol(
                indexed_file_id=indexed_file.id,
                name="create_user",
                kind="function",
                language="python",
                qualified_name="create_user",
                parent=None,
                start_line=1,
                end_line=2,
                start_byte=0,
                end_byte=42,
            ),
            CodeEmbedding(
                indexed_file_id=indexed_file.id,
                chunk_index=0,
                content=(
                    "def create_user(name: str):\n"
                    "    return User(name=name)\n"
                ),
                embedding=[0.0] * 384,
                model_name="BAAI/bge-small-en-v1.5",
                start_line=1,
                end_line=2,
            ),
        ]
    )
    await db_session.commit()

    result = await tool_registry.execute(
        "cartograph_explore",
        {
            "focus_files": ["src/service.py"],
            "max_results": 2,
            "token_budget": 200,
        },
        context={
            "db": db_session,
            "project_id": project.id,
        },
    )

    assert result["status"] == "ok"
    assert len(result["repositories"]) == 1

    repository_result = result["repositories"][0]
    assert repository_result["repository"] == repository.full_name
    assert repository_result["index_id"] == str(index.id)
    assert repository_result["impact"]["available"] is True
    assert repository_result["source_chunks"]
    assert repository_result["source_chunks"][0]["file_path"] == "src/service.py"
    assert "create_user" in repository_result["source_chunks"][0]["content"]
