from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from forgegraph_api.cartograph.impact_analysis import analyze_impact


def _scalar_result(value):
    result = MagicMock()
    result.scalar_one_or_none.return_value = value
    return result


def _rows_result(rows):
    return rows


def _empty_scalar_collection():
    result = MagicMock()
    result.scalars.return_value.all.return_value = []
    return result


@pytest.mark.asyncio
async def test_impact_analysis_traverses_transitive_symbol_callers() -> None:
    index_id = uuid4()
    target_file_id = uuid4()
    caller_one_file_id = uuid4()
    caller_two_file_id = uuid4()
    target_symbol_id = uuid4()
    caller_one_symbol_id = uuid4()
    caller_two_symbol_id = uuid4()

    files = [
        SimpleNamespace(id=target_file_id, file_path="src/target.py"),
        SimpleNamespace(id=caller_one_file_id, file_path="src/caller_one.py"),
        SimpleNamespace(id=caller_two_file_id, file_path="src/caller_two.py"),
    ]
    target_symbol = SimpleNamespace(
        id=target_symbol_id,
        name="target",
        qualified_name="Target.target",
        kind="function",
        file_path="src/target.py",
    )
    first_hop = SimpleNamespace(
        source_symbol_id=caller_one_symbol_id,
        source_file_id=caller_one_file_id,
        target_name="Target.target",
        reference_kind="call",
        resolution_status="resolved",
        start_line=10,
    )
    second_hop = SimpleNamespace(
        source_symbol_id=caller_two_symbol_id,
        source_file_id=caller_two_file_id,
        target_name="CallerOne.invoke",
        reference_kind="call",
        resolution_status="resolved",
        start_line=20,
    )
    affected_symbols = [
        SimpleNamespace(
            name="target",
            qualified_name="Target.target",
            kind="function",
            file_path="src/target.py",
        ),
        SimpleNamespace(
            name="invoke",
            qualified_name="CallerOne.invoke",
            kind="method",
            file_path="src/caller_one.py",
        ),
        SimpleNamespace(
            name="run",
            qualified_name="CallerTwo.run",
            kind="method",
            file_path="src/caller_two.py",
        ),
    ]

    db = MagicMock()
    db.execute = AsyncMock(
        side_effect=[
            _scalar_result(index_id),
            _rows_result(files),
            _rows_result([target_symbol]),
            _empty_scalar_collection(),
            _rows_result([first_hop]),
            _rows_result([second_hop]),
            _rows_result([]),
            _rows_result(files),
            _rows_result(affected_symbols),
        ]
    )

    result = await analyze_impact(
        db,
        index_id=index_id,
        target_files=["src/target.py"],
        max_depth=4,
    )

    affected_paths = {
        item["file_path"]: item["dependency_depth"]
        for item in result["affected_files"]
    }
    assert affected_paths == {
        "src/target.py": 0,
        "src/caller_one.py": 1,
        "src/caller_two.py": 2,
    }
    assert result["symbol_traversal_depth"] == 2
    assert result["traversed_symbol_reference_count"] == 2
    assert len(result["symbol_references"]) == 2
    assert result["available"] is True
