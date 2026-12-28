import json
from uuid import uuid4

import pytest

from forgegraph_api.models.cartograph import (
    IndexedFile,
    RepositoryIndex,
    SymbolReference,
)
from forgegraph_api.models.project import Project
from forgegraph_api.models.repository import Repository
from forgegraph_api.models.user import User
from sqlalchemy import select

from forgegraph_worker.cartograph.persistence import persist_repository_index
from forgegraph_worker.cartograph.scip_importer import import_scip_index


def parsed_file(path: str, source: str, name: str) -> dict:
    return {
        "file_path": path,
        "language": "python",
        "source_code": source,
        "has_syntax_errors": False,
        "symbol_count": 1,
        "import_count": 0,
        "imports": [],
        "symbols": [
            {
                "name": name,
                "qualified_name": name,
                "kind": "function",
                "language": "python",
                "parent": None,
                "children": [],
                "source_range": {
                    "start_line": 1,
                    "end_line": len(source.splitlines()),
                    "start_byte": 0,
                    "end_byte": len(source.encode("utf-8")),
                },
            }
        ],
        "references": [],
    }


@pytest.mark.asyncio
async def test_scip_references_are_persisted_in_cartograph_snapshot(
    db_session,
    tmp_path,
) -> None:
    user = User(
        email=f"{uuid4()}@scip-integration.local",
        password_hash="test-hash",
    )
    db_session.add(user)
    await db_session.flush()

    project = Project(
        user_id=user.id,
        name="SCIP integration",
        slug=f"scip-{uuid4().hex[:12]}",
    )
    db_session.add(project)
    await db_session.flush()

    repository = Repository(
        project_id=project.id,
        provider="github",
        external_id=f"scip-{uuid4().hex[:12]}",
        name="scip-fixture",
        full_name=f"fixture/scip-{uuid4().hex[:12]}",
        clone_url="https://github.com/fixture/scip-fixture.git",
        default_branch="main",
    )
    db_session.add(repository)
    await db_session.commit()

    caller = parsed_file(
        "src/caller.py",
        "def caller():\n    target()\n",
        "caller",
    )
    target = parsed_file(
        "src/target.py",
        "def target():\n    return 1\n",
        "target",
    )
    target_symbol = "scip-python python demo 1.0.0 src/target.py/target()."
    scip_index = {
        "metadata": {"toolInfo": {"name": "scip-python"}},
        "documents": [
            {
                "relativePath": "src/target.py",
                "positionEncoding": "UTF32CodeUnitOffsetFromLineStart",
                "symbols": [
                    {
                        "symbol": target_symbol,
                        "kind": 17,
                        "displayName": "target",
                    }
                ],
                "occurrences": [
                    {
                        "range": [0, 4, 0, 10],
                        "symbol": target_symbol,
                        "symbolRoles": 1,
                    }
                ],
            },
            {
                "relativePath": "src/caller.py",
                "positionEncoding": "UTF32CodeUnitOffsetFromLineStart",
                "symbols": [],
                "occurrences": [
                    {
                        "range": [1, 4, 1, 10],
                        "symbol": target_symbol,
                        "symbolRoles": 8,
                    }
                ],
            },
        ],
    }
    index_path = tmp_path / "index.scip.json"
    index_path.write_text(json.dumps(scip_index), encoding="utf-8")

    scip_metadata = import_scip_index(
        str(index_path),
        [caller, target],
    )
    index_result = {
        "parsed_files": [caller, target],
        "changed_parsed_files": None,
        "failed_files": [],
        "summary": {
            "discovered_files": 2,
            "unresolved_imports": 0,
        },
        "dependency_graph": {
            "edges": [],
            "unresolved_imports": [],
            "edge_count": 0,
        },
        "scip_metadata": scip_metadata,
    }

    index_id = await persist_repository_index(
        db=db_session,
        repository_id=repository.id,
        commit_sha="a" * 40,
        index_result=index_result,
        embeddings_by_file={},
    )

    index = await db_session.get(RepositoryIndex, index_id)
    assert index is not None
    assert index.status == "completed"
    assert index.metadata_json["scip"]["status"] == "imported"
    assert index.metadata_json["scip"]["resolved_reference_count"] == 1

    reference_result = await db_session.execute(
        select(SymbolReference)
        .join(IndexedFile, IndexedFile.id == SymbolReference.source_file_id)
        .where(
            IndexedFile.index_id == index_id,
            SymbolReference.reference_kind == "scip_reference",
        )
    )
    references = reference_result.scalars().all()

    assert len(references) == 1
    assert references[0].resolution_status == "resolved"
    assert references[0].source_symbol_id is not None
    assert references[0].target_symbol_id is not None
    assert references[0].target_file_id is not None
