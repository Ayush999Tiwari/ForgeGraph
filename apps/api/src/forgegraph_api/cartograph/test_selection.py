
import re
from collections import defaultdict
from pathlib import PurePosixPath
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from forgegraph_api.models.cartograph import (
    DependencyEdge,
    IndexedFile,
    RepositoryIndex,
    SymbolReference,
)

TEST_DIRECTORY_NAMES = {
    "test",
    "tests",
    "__tests__",
    "spec",
    "specs",
}

TEST_FILE_PATTERNS = (
    re.compile(r"^test_.*"),
    re.compile(r".*_test"),
    re.compile(r".*\.test"),
    re.compile(r".*\.spec"),
)

FRAMEWORK_MANIFESTS = {
    "pyproject.toml": "pytest",
    "pytest.ini": "pytest",
    "tox.ini": "pytest",
    "setup.cfg": "pytest",
    "package.json": "node",
    "pom.xml": "maven",
    "build.gradle": "gradle",
    "build.gradle.kts": "gradle",
    "go.mod": "go",
    "cargo.toml": "cargo",
}

MAX_TEST_CANDIDATES = 100

DEPENDENCY_EVIDENCE_SCORE = 200
SYMBOL_REFERENCE_EVIDENCE_SCORE = 150


def _normalize(path: str) -> PurePosixPath:
    return PurePosixPath(path.replace("\\", "/"))


def _is_test_file(path: str) -> bool:
    parsed = _normalize(path)
    parts = {part.lower() for part in parsed.parts}
    filename = parsed.name.lower()
    stem = parsed.stem.lower()

    if parts & TEST_DIRECTORY_NAMES:
        return True

    return any(
        pattern.match(stem) for pattern in TEST_FILE_PATTERNS
    ) or filename.endswith(
        (
            ".test.ts",
            ".test.tsx",
            ".spec.ts",
            ".spec.tsx",
            ".test.js",
            ".test.jsx",
            ".spec.js",
            ".spec.jsx",
        )
    )


def _tokens(value: str) -> set[str]:
    return {
        token.lower()
        for token in re.findall(r"[A-Za-z0-9]+", value)
        if len(token) > 1
    }

def _source_stems(path: str) -> set[str]:
    """Extract normalized source filename stems from a test path."""

    filename = PurePosixPath(_normalize(path)).stem.lower()

    prefixes = ("test_",)
    suffixes = ("_test", ".test", ".spec")

    candidates = {filename}

    for prefix in prefixes:
        if filename.startswith(prefix):
            candidates.add(filename[len(prefix):])

    for suffix in suffixes:
        if filename.endswith(suffix):
            candidates.add(filename[:-len(suffix)])

    return {
        token
        for candidate in candidates
        for token in _tokens(candidate)
    }
def _score_test(
    test_path: str,
    source_path: str,
) -> tuple[int, list[str]]:
    test = _normalize(test_path)
    source = _normalize(source_path)

    score = 0
    reasons = []

    test_parts = {part.lower() for part in test.parts[:-1]}
    source_parts = {part.lower() for part in source.parts[:-1]}

    if test_parts & TEST_DIRECTORY_NAMES:
        score += 5
        reasons.append("test_directory")

    source_stem = source.stem.lower()
    test_stem = test.stem.lower()

    normalized_test_stem = test_stem.removeprefix("test_")

    for suffix in ("_test", ".test", ".spec"):
        normalized_test_stem = normalized_test_stem.removesuffix(suffix)

    if normalized_test_stem == source_stem:
        score += 100
        reasons.append("exact_filename_match")

    elif source_stem in _tokens(test_stem):
        score += 50
        reasons.append("filename_token_match")

    overlap = _tokens(source_stem) & _tokens(test_stem)

    if overlap:
        score += min(30, len(overlap) * 10)
        reasons.append("shared_filename_tokens")

    common_directories = source_parts & test_parts

    if common_directories:
        score += min(15, len(common_directories) * 5)
        reasons.append("shared_directory")

    if test.parent == source.parent:
        score += 20
        reasons.append("same_directory")

    return score, reasons


def _frameworks_from_manifests(
    manifest_paths: set[str],
) -> list[str]:
    frameworks = set()

    for path in manifest_paths:
        filename = _normalize(path).name.lower()
        framework = FRAMEWORK_MANIFESTS.get(filename)

        if framework == "node":
            frameworks.add("jest_or_vitest")
        elif framework:
            frameworks.add(framework)

    return sorted(frameworks)


async def _dependency_evidence(
    db: AsyncSession,
    *,
    test_file_ids: set[UUID],
    source_file_ids: set[UUID],
) -> dict[tuple[UUID, UUID], set[str]]:
    """Return indexed test-to-source relationships."""

    evidence: dict[tuple[UUID, UUID], set[str]] = defaultdict(set)

    if not test_file_ids or not source_file_ids:
        return evidence

    dependency_result = await db.execute(
        select(
            DependencyEdge.source_file_id,
            DependencyEdge.target_file_id,
        ).where(
            DependencyEdge.source_file_id.in_(test_file_ids),
            DependencyEdge.target_file_id.in_(source_file_ids),
        )
    )

    for test_file_id, source_file_id in dependency_result.all():
        evidence[(test_file_id, source_file_id)].add(
            "cartograph_dependency_edge"
        )

    reference_result = await db.execute(
        select(
            SymbolReference.source_file_id,
            SymbolReference.target_file_id,
        ).where(
            SymbolReference.source_file_id.in_(test_file_ids),
            SymbolReference.target_file_id.in_(source_file_ids),
        )
    )

    for test_file_id, source_file_id in reference_result.all():
        evidence[(test_file_id, source_file_id)].add(
            "cartograph_symbol_reference"
        )

    return evidence


async def select_regression_tests(
    db: AsyncSession,
    *,
    index_id: UUID,
    impact_report: dict,
    max_tests: int = 30,
) -> dict:
    """
    Select existing indexed tests related to impacted source files.

    Structural evidence comes from Cartograph dependency edges and
    resolved symbol references. Filename and directory similarity
    are fallback heuristics, not proof of test coverage.

    This function does not execute tests.
    """

    if not 1 <= max_tests <= MAX_TEST_CANDIDATES:
        raise ValueError(
            f"max_tests must be between 1 and {MAX_TEST_CANDIDATES}"
        )

    index_result = await db.execute(
        select(RepositoryIndex.id).where(
            RepositoryIndex.id == index_id,
            RepositoryIndex.status == "completed",
        )
    )

    if index_result.scalar_one_or_none() is None:
        return {
            "available": False,
            "index_id": str(index_id),
            "selected_tests": [],
            "frameworks": [],
            "warnings": ["Completed repository index not found."],
        }

    if not impact_report.get("available"):
        return {
            "available": False,
            "index_id": str(index_id),
            "selected_tests": [],
            "frameworks": [],
            "warnings": [
                "Impact analysis is unavailable; refusing to guess tests."
            ],
        }

    affected_files = impact_report.get("affected_files", [])

    source_paths = list(
        dict.fromkeys(
            item["file_path"]
            for item in affected_files
            if isinstance(item, dict)
            and isinstance(item.get("file_path"), str)
            and item["file_path"]
        )
    )

    if not source_paths:
        source_paths = [
            path
            for path in impact_report.get("target_files", [])
            if isinstance(path, str) and path
        ]

    if not source_paths:
        return {
            "available": True,
            "index_id": str(index_id),
            "target_files": [],
            "indexed_test_file_count": 0,
            "selected_test_count": 0,
            "selected_tests": [],
            "frameworks": [],
            "execution_policy": "selection_only",
            "warnings": ["Impact report contains no target files."],
        }

    file_result = await db.execute(
        select(
            IndexedFile.id,
            IndexedFile.file_path,
        ).where(IndexedFile.index_id == index_id)
    )

    indexed_files = file_result.all()

    path_to_id = {
        path: file_id
        for file_id, path in indexed_files
    }
    id_to_path = {
        file_id: path
        for file_id, path in indexed_files
    }

    indexed_path_set = set(path_to_id)

    matched_source_paths = [
        path for path in source_paths if path in indexed_path_set
    ]

    missing_source_paths = [
        path for path in source_paths if path not in indexed_path_set
    ]

    test_paths = [
        path
        for path in indexed_path_set
        if _is_test_file(path)
    ]

    test_file_ids = {
        path_to_id[path]
        for path in test_paths
    }

    source_file_ids = {
        path_to_id[path]
        for path in matched_source_paths
    }

    manifest_names = {
        "pyproject.toml",
        "pytest.ini",
        "tox.ini",
        "setup.cfg",
        "package.json",
        "pom.xml",
        "build.gradle",
        "build.gradle.kts",
        "go.mod",
        "cargo.toml",
    }

    manifest_paths = {
        path
        for path in indexed_path_set
        if _normalize(path).name.lower() in manifest_names
    }

    frameworks = _frameworks_from_manifests(manifest_paths)

    structural_evidence = await _dependency_evidence(
        db,
        test_file_ids=test_file_ids,
        source_file_ids=source_file_ids,
    )

    scores = defaultdict(
        lambda: {
            "score": 0,
            "reasons": set(),
            "related_files": set(),
            "evidence_types": set(),
        }
    )

    for (test_file_id, source_file_id), evidence_types in (
        structural_evidence.items()
    ):
        test_path = id_to_path.get(test_file_id)
        source_path = id_to_path.get(source_file_id)

        if not test_path or not source_path:
            continue

        details = scores[test_path]

        details["related_files"].add(source_path)
        details["reasons"].update(evidence_types)
        details["evidence_types"].add("structural")

        if "cartograph_dependency_edge" in evidence_types:
            details["score"] += DEPENDENCY_EVIDENCE_SCORE

        if "cartograph_symbol_reference" in evidence_types:
            details["score"] += SYMBOL_REFERENCE_EVIDENCE_SCORE

    for source_path in matched_source_paths:
        for test_path in test_paths:
            heuristic_score, reasons = _score_test(
                test_path,
                source_path,
            )

            if heuristic_score <= 0:
                continue

            details = scores[test_path]

            details["score"] += heuristic_score
            details["reasons"].update(reasons)
            details["related_files"].add(source_path)
            details["evidence_types"].add("heuristic")

    ranked = sorted(
        scores.items(),
        key=lambda item: (
            -item[1]["score"],
            item[0],
        ),
    )

    selected_tests = []

    for path, details in ranked[:max_tests]:
        evidence_types = details["evidence_types"]

        if "structural" in evidence_types:
            confidence = "structural_relationship"
        else:
            confidence = "heuristic_only"

        selected_tests.append(
            {
                "file_path": path,
                "score": details["score"],
                "confidence": confidence,
                "evidence_types": sorted(evidence_types),
                "reasons": sorted(details["reasons"]),
                "related_files": sorted(details["related_files"]),
            }
        )

    warnings = []

    if missing_source_paths:
        warnings.append(
            "Some impacted files are absent from this index: "
            f"{len(missing_source_paths)}."
        )

    if not test_paths:
        warnings.append(
            "No test files were found in this indexed snapshot."
        )

    if not selected_tests and test_paths:
        warnings.append(
            "No dependency, symbol-reference, or filename relationship "
            "was found for the impacted files. Consider running the "
            "project's full test suite."
        )

    if any(
        item["confidence"] == "heuristic_only"
        for item in selected_tests
    ):
        warnings.append(
            "Some selected tests are based only on filename or directory "
            "similarity; this does not establish test coverage."
        )

    if len(ranked) > max_tests:
        warnings.append(f"Selection capped at {max_tests} tests.")

    return {
        "available": True,
        "index_id": str(index_id),
        "target_files": source_paths,
        "matched_target_files": matched_source_paths,
        "unmatched_target_files": missing_source_paths,
        "indexed_test_file_count": len(test_paths),
        "selected_test_count": len(selected_tests),
        "selected_tests": selected_tests,
        "frameworks": frameworks,
        "execution_policy": "selection_only",
        "evidence_policy": {
            "dependency_edges": "structural_relationship",
            "symbol_references": "structural_relationship",
            "filename_directory_similarity": "heuristic_only",
            "coverage_claimed": False,
        },
        "warnings": warnings,
    }
