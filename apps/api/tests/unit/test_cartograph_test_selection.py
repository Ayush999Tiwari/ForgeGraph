from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from forgegraph_api.cartograph.test_selection import (
    _frameworks_from_manifests,
    _is_test_file,
    _score_test,
    _source_stems,
    _tokens,
    select_regression_tests,
)


@pytest.mark.parametrize(
    "path",
    [
        "tests/test_user.py",
        "src/user_test.py",
        "src/user.test.ts",
        "src/user.spec.tsx",
        "src/__tests__/user.js",
    ],
)
def test_is_test_file(path):
    assert _is_test_file(path)


@pytest.mark.parametrize(
    "path",
    [
        "src/user.py",
        "src/services/account.py",
        "README.md",
    ],
)
def test_non_test_file(path):
    assert not _is_test_file(path)


def test_test_directory_detection_is_case_insensitive():
    assert _is_test_file("src/TESTS/account.py")


def test_tokens_extract_meaningful_words():
    assert _tokens("UserAccount_service-42") == {
        "useraccount",
        "service",
        "42",
    }


def test_source_stems_normalizes_test_prefix():
    assert "user" in _source_stems("tests/test_user.py")


def test_source_stems_normalizes_test_suffix():
    assert "user" in _source_stems("tests/user_test.py")


def test_score_exact_filename_match():
    score, reasons = _score_test(
        "tests/test_user.py",
        "src/user.py",
    )

    assert score >= 100
    assert "exact_filename_match" in reasons
    assert "test_directory" in reasons


def test_score_same_directory():
    score, reasons = _score_test(
        "src/user.test.ts",
        "src/user.ts",
    )

    assert score > 0
    assert "same_directory" in reasons


def test_score_unrelated_files():
    score, reasons = _score_test(
        "tests/test_payment.py",
        "src/user.py",
    )

    assert score == 5
    assert reasons == ["test_directory"]


def test_framework_detection():
    result = _frameworks_from_manifests(
        {
            "pyproject.toml",
            "package.json",
            "go.mod",
            "Cargo.toml",
            "pom.xml",
        }
    )

    assert result == [
        "cargo",
        "go",
        "jest_or_vitest",
        "maven",
        "pytest",
    ]


def make_db(index_exists=True, indexed_paths=None):
    db = MagicMock()

    index_result = MagicMock()
    index_result.scalar_one_or_none.return_value = (
        uuid4() if index_exists else None
    )

    files_result = MagicMock()
    files_result.all.return_value = [
        (uuid4(), path) for path in (indexed_paths or [])
    ]

    dependency_result = MagicMock()
    dependency_result.all.return_value = []

    reference_result = MagicMock()
    reference_result.all.return_value = []

    db.execute = AsyncMock(
        side_effect=[
            index_result,
            files_result,
            dependency_result,
            reference_result,
        ]
    )

    return db


@pytest.mark.asyncio
async def test_selection_returns_unavailable_without_completed_index():
    index_id = uuid4()
    db = make_db(index_exists=False)

    result = await select_regression_tests(
        db,
        index_id=index_id,
        impact_report={"available": True},
    )

    assert result["available"] is False
    assert result["selected_tests"] == []
    assert "Completed repository index not found." in result["warnings"]
    db.execute.assert_awaited_once()


@pytest.mark.asyncio
async def test_selection_rejects_unavailable_impact_report():
    index_id = uuid4()
    db = make_db()

    result = await select_regression_tests(
        db,
        index_id=index_id,
        impact_report={"available": False},
    )

    assert result["available"] is False
    assert result["selected_tests"] == []
    assert (
        "Impact analysis is unavailable; refusing to guess tests."
        in (result["warnings"])
    )


@pytest.mark.asyncio
async def test_selection_returns_warning_without_target_files():
    index_id = uuid4()
    db = make_db(indexed_paths=["src/user.py"])

    result = await select_regression_tests(
        db,
        index_id=index_id,
        impact_report={
            "available": True,
            "affected_files": [],
            "target_files": [],
        },
    )

    assert result["available"] is True
    assert result["selected_tests"] == []
    assert "Impact report contains no target files." in result["warnings"]


@pytest.mark.asyncio
async def test_selection_matches_related_test_files():
    index_id = uuid4()
    db = make_db(
        indexed_paths=[
            "src/user.py",
            "tests/test_user.py",
            "tests/test_payment.py",
            "pyproject.toml",
        ]
    )

    result = await select_regression_tests(
        db,
        index_id=index_id,
        impact_report={
            "available": True,
            "affected_files": [
                {"file_path": "src/user.py"},
            ],
        },
    )

    assert result["available"] is True
    assert result["target_files"] == ["src/user.py"]
    assert result["indexed_test_file_count"] == 2
    assert result["selected_test_count"] == 2
    assert result["selected_tests"][0]["file_path"] == "tests/test_user.py"
    assert result["selected_tests"][1]["file_path"] == "tests/test_payment.py"
    assert "pytest" in result["frameworks"]
    assert result["execution_policy"] == "selection_only"


@pytest.mark.asyncio
async def test_selection_caps_results():
    index_id = uuid4()
    paths = ["src/user.py"] + [f"tests/test_{index}.py" for index in range(5)]
    db = make_db(indexed_paths=paths)

    result = await select_regression_tests(
        db,
        index_id=index_id,
        impact_report={
            "available": True,
            "target_files": ["src/user.py"],
        },
        max_tests=2,
    )

    assert result["selected_test_count"] <= 2
    assert any(
        "Selection capped at 2 tests." == warning for warning in result["warnings"]
    )


@pytest.mark.asyncio
async def test_selection_rejects_invalid_max_tests():
    with pytest.raises(ValueError):
        await select_regression_tests(
            MagicMock(),
            index_id=uuid4(),
            impact_report={"available": True},
            max_tests=0,
        )
