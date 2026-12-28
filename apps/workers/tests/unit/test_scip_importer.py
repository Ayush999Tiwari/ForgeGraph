import json

import pytest

from forgegraph_worker.cartograph.scip_importer import (
    SCIPImportError,
    import_scip_index,
)


def parsed_file(path: str, source: str, name: str) -> dict:
    return {
        "file_path": path,
        "language": "python",
        "source_code": source,
        "symbol_count": 1,
        "symbols": [
            {
                "name": name,
                "qualified_name": name,
                "kind": "function",
                "language": "python",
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


def test_scip_import_resolves_cross_file_reference(tmp_path) -> None:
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
    index = {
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
    index_path.write_text(json.dumps(index), encoding="utf-8")

    result = import_scip_index(str(index_path), [caller, target])

    assert result["status"] == "imported"
    assert result["producer"] == "scip-python"
    assert result["definition_count"] == 1
    assert result["reference_count"] == 1
    assert result["resolved_reference_count"] == 1

    reference = caller["references"][0]
    assert reference["source_symbol"] == "caller"
    assert reference["target_file_path"] == "src/target.py"
    assert reference["target_symbol"] == "target"
    assert reference["resolution_status"] == "resolved"
    assert reference["reference_kind"] == "scip_reference"


def test_scip_import_keeps_external_references_unresolved(tmp_path) -> None:
    caller = parsed_file(
        "src/caller.py",
        "def caller():\n    external()\n",
        "caller",
    )
    external_symbol = "scip-python python requests 2.0.0 requests/get()."
    index = {
        "documents": [
            {
                "relative_path": "src/caller.py",
                "position_encoding": "UTF32CodeUnitOffsetFromLineStart",
                "occurrences": [
                    {
                        "range": [1, 4, 1, 12],
                        "symbol": external_symbol,
                        "symbol_roles": 8,
                    }
                ],
            }
        ],
        "external_symbols": [
            {
                "symbol": external_symbol,
                "kind": 26,
                "display_name": "get",
            }
        ],
    }
    index_path = tmp_path / "index.scip.json"
    index_path.write_text(json.dumps(index), encoding="utf-8")

    result = import_scip_index(str(index_path), [caller])

    assert result["reference_count"] == 1
    assert result["resolved_reference_count"] == 0
    assert caller["references"][0]["resolution_status"] == "unresolved"
    assert caller["references"][0]["target_file_path"] is None


def test_scip_import_rejects_path_traversal(tmp_path) -> None:
    index_path = tmp_path / "index.scip.json"
    index_path.write_text(
        json.dumps(
            {
                "documents": [
                    {
                        "relative_path": "../outside.py",
                        "occurrences": [],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(SCIPImportError, match="repository-relative"):
        import_scip_index(str(index_path), [])



def test_scip_enclosing_ranges_create_scoped_symbols_when_ast_misses_them(
    tmp_path,
) -> None:
    source = (
        "def greet(name):\n"
        "    return 'hi'\n"
        "\n"
        "def main():\n"
        "    greet('x')\n"
    )
    greet_symbol = "scip-python python demo 1.0.0 src/app.py/greet()."
    main_symbol = "scip-python python demo 1.0.0 src/app.py/main()."
    parsed = {
        "file_path": "src/app.py",
        "language": "python",
        "source_code": source,
        "symbol_count": 0,
        "symbols": [],
        "references": [],
    }
    index = {
        "documents": [
            {
                "relative_path": "src/app.py",
                "position_encoding": "UTF32CodeUnitOffsetFromLineStart",
                "symbols": [
                    {
                        "symbol": greet_symbol,
                        "kind": 17,
                        "display_name": "greet",
                    },
                    {
                        "symbol": main_symbol,
                        "kind": 17,
                        "display_name": "main",
                    },
                ],
                "occurrences": [
                    {
                        "range": [0, 4, 0, 9],
                        "enclosingRange": [0, 0, 1, 15],
                        "symbol": greet_symbol,
                        "symbolRoles": 1,
                    },
                    {
                        "range": [3, 4, 3, 8],
                        "enclosingRange": [3, 0, 4, 12],
                        "symbol": main_symbol,
                        "symbolRoles": 1,
                    },
                    {
                        "range": [4, 4, 4, 9],
                        "symbol": greet_symbol,
                        "symbolRoles": 8,
                    },
                ],
            }
        ]
    }
    index_path = tmp_path / "index.scip.json"
    index_path.write_text(json.dumps(index), encoding="utf-8")

    result = import_scip_index(str(index_path), [parsed])

    assert result["definition_count"] == 2
    assert result["reference_count"] == 1
    assert parsed["symbol_count"] == 2
    reference = parsed["references"][0]
    assert reference["source_symbol"] == parsed["symbols"][1]["qualified_name"]
    assert reference["target_symbol"] == parsed["symbols"][0]["qualified_name"]
    assert reference["resolution_status"] == "resolved"



def test_scip_import_rejects_non_object_documents(tmp_path) -> None:
    index_path = tmp_path / "index.scip.json"
    index_path.write_text(
        json.dumps({"documents": [None]}),
        encoding="utf-8",
    )

    with pytest.raises(SCIPImportError, match="document must be an object"):
        import_scip_index(str(index_path), [])


def test_scip_import_falls_back_from_malformed_enclosing_range(
    tmp_path,
) -> None:
    parsed = parsed_file(
        "src/greet.py",
        "def greet():\n    return 'hello'\n",
        "greet",
    )
    symbol = "scip-python python demo 1.0.0 src/greet.py/greet()."
    index = {
        "documents": [
            {
                "relative_path": "src/greet.py",
                "symbols": [
                    {
                        "symbol": symbol,
                        "kind": 17,
                        "display_name": "greet",
                    }
                ],
                "occurrences": [
                    {
                        "range": [0, 4, 0, 9],
                        "enclosing_range": {"invalid": True},
                        "symbol": symbol,
                        "symbol_roles": 1,
                    }
                ],
            }
        ]
    }
    index_path = tmp_path / "index.scip.json"
    index_path.write_text(json.dumps(index), encoding="utf-8")

    result = import_scip_index(str(index_path), [parsed])

    assert result["definition_count"] == 1
    assert result["status"] == "imported"
