from pathlib import PurePosixPath

from forgegraph_api.core.execution_orchestrator import (
    _planning_context_for_prompt,
    _select_source_targets,
)


def test_planning_context_omits_source_chunks_and_bounds_metadata() -> None:
    source = "x" * 20_000
    repository_context = [
        {
            "repository": "example/project",
            "index_id": "index-1",
            "index_status": "completed",
            "overview": {
                "index_available": True,
                "source_file_paths": [f"src/module_{i}.py" for i in range(200)],
                "symbols": [{"name": f"symbol_{i}"} for i in range(100)],
                "dependencies": [{"source": f"a{i}", "target": f"b{i}"} for i in range(100)],
                "manifest_files": [
                    {"file_path": "pyproject.toml", "content": source}
                ],
            },
            "results": [
                {
                    "file_path": "src/target.py",
                    "content": source,
                    "start_line": 1,
                    "end_line": 80,
                    "qualified_name": "Target.run",
                    "rrf_score": 0.5,
                }
            ],
        }
    ]

    result = _planning_context_for_prompt(repository_context)

    assert len(result) == 1
    overview = result[0]["overview"]
    assert len(overview["source_file_paths"]) == 120
    assert len(overview["symbols"]) == 80
    assert len(overview["dependencies"]) == 60
    assert len(overview["manifest_files"][0]["content"]) == 1_200
    assert result[0]["results"] == [
        {
            "file_path": "src/target.py",
            "start_line": 1,
            "end_line": 80,
            "qualified_name": "Target.run",
            "rrf_score": 0.5,
        }
    ]
    assert "content" not in result[0]["results"][0]
    assert "content" in repository_context[0]["results"][0]


def test_source_target_selection_prioritizes_expected_and_retrieved_files() -> None:
    result = _select_source_targets(
        {
            "description": "Review the account service implementation",
            "acceptance_criteria": [],
            "expected_files": ["src/explicit.py"],
        },
        [
            {
                "overview": {
                    "source_file_paths": [
                        "src/account.py",
                        "src/config.py",
                    ]
                },
                "results": [
                    {"file_path": "src/retrieved.py"}
                ],
            }
        ],
    )

    assert result[:4] == [
        "src/explicit.py",
        "src/account.py",
        "src/retrieved.py",
        "src/config.py",
    ]
