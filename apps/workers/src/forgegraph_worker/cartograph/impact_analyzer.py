
from collections import deque


def normalize_path(value: str) -> str:
    return value.replace("\\", "/").lstrip("./")


def build_reverse_graph(graph: dict) -> dict[str, set[str]]:
    """
    Reverse dependency direction.

    If A imports B:
        A -> B

    Reverse graph:
        B -> A

    This lets us find files affected by a change in B.
    """
    reverse_graph: dict[str, set[str]] = {
        normalize_path(node): set()
        for node in graph.get("nodes", [])
    }

    for edge in graph.get("edges", []):
        source = normalize_path(edge["source"])
        target = normalize_path(edge["target"])

        reverse_graph.setdefault(target, set())
        reverse_graph.setdefault(source, set())

        reverse_graph[target].add(source)

    return reverse_graph


def analyze_single_file_impact(
    changed_file: str,
    reverse_graph: dict[str, set[str]],
    max_depth: int | None = None,
) -> dict:
    """
    Find all direct and transitive dependents of one changed file.
    """
    changed_file = normalize_path(changed_file)

    queue = deque([(changed_file, 0)])
    visited = {changed_file}
    affected = []

    while queue:
        current_file, depth = queue.popleft()

        if max_depth is not None and depth >= max_depth:
            continue

        dependents = sorted(reverse_graph.get(current_file, set()))

        for dependent in dependents:
            if dependent in visited:
                continue

            visited.add(dependent)
            next_depth = depth + 1

            affected.append(
                {
                    "file_path": dependent,
                    "depth": next_depth,
                }
            )

            queue.append((dependent, next_depth))

    affected.sort(key=lambda item: (item["depth"], item["file_path"]))

    direct_dependents = [
        item["file_path"]
        for item in affected
        if item["depth"] == 1
    ]

    return {
        "changed_file": changed_file,
        "direct_dependents": direct_dependents,
        "affected_files": affected,
        "affected_count": len(affected),
    }


def analyze_impact(
    graph: dict,
    changed_files: list[str],
    max_depth: int | None = None,
) -> dict:
    """
    Analyze the repository-wide impact of multiple changed files.

    max_depth=None means traverse the complete dependency chain.
    """
    if max_depth is not None and max_depth < 1:
        raise ValueError("max_depth must be at least 1.")

    reverse_graph = build_reverse_graph(graph)
    known_nodes = {
        normalize_path(node)
        for node in graph.get("nodes", [])
    }

    normalized_changes = sorted(
        {normalize_path(path) for path in changed_files}
    )

    valid_changes = [
        path for path in normalized_changes
        if path in known_nodes
    ]

    unknown_changes = [
        path for path in normalized_changes
        if path not in known_nodes
    ]

    per_file_results = {}
    combined_impact: dict[str, dict] = {}

    for changed_file in valid_changes:
        result = analyze_single_file_impact(
            changed_file=changed_file,
            reverse_graph=reverse_graph,
            max_depth=max_depth,
        )

        per_file_results[changed_file] = result

        for item in result["affected_files"]:
            path = item["file_path"]
            depth = item["depth"]

            if path not in combined_impact:
                combined_impact[path] = {
                    "file_path": path,
                    "depth": depth,
                    "impacted_by": [changed_file],
                }
            else:
                existing = combined_impact[path]
                existing["depth"] = min(existing["depth"], depth)
                existing["impacted_by"].append(changed_file)

    affected_files = sorted(
        combined_impact.values(),
        key=lambda item: (item["depth"], item["file_path"]),
    )

    return {
        "changed_files": valid_changes,
        "unknown_changed_files": unknown_changes,
        "per_file_impact": per_file_results,
        "affected_files": affected_files,
        "affected_count": len(affected_files),
        "direct_impact_count": sum(
            1 for item in affected_files if item["depth"] == 1
        ),
    }


def build_symbol_reverse_graph(
    references: list[dict],
) -> dict[str, list[dict]]:
    """
    Build a reverse symbol-reference graph.

    If function A calls function B:

        A -> B

    Reverse graph:

        B -> A

    A change in B can therefore affect A.
    """
    reverse_graph: dict[str, list[dict]] = {}

    for reference in references:
        if reference.get("resolution_status") != "resolved":
            continue

        source_id = reference.get("source_symbol_id")
        target_id = reference.get("target_symbol_id")

        if source_id is None or target_id is None:
            continue

        source_id = str(source_id)
        target_id = str(target_id)

        if source_id == target_id:
            continue

        reverse_graph.setdefault(target_id, []).append(
            {
                "source_symbol_id": source_id,
                "source_symbol": reference.get("source_symbol"),
                "source_file_path": reference.get("source_file_path"),
                "target_symbol_id": target_id,
                "target_symbol": reference.get("target_symbol"),
                "target_file_path": reference.get("target_file_path"),
                "reference_kind": reference.get("reference_kind"),
                "start_line": reference.get("start_line"),
                "end_line": reference.get("end_line"),
            }
        )

    return reverse_graph


def analyze_symbol_impact(
    references: list[dict],
    changed_symbol_ids: list[str],
    max_depth: int | None = None,
) -> dict:
    """
    Find direct and transitive callers of changed symbols.

    references:
        Persisted symbol-reference dictionaries.

    changed_symbol_ids:
        IDs of symbols that have changed.

    max_depth:
        1 = direct callers only.
        2 = direct callers and their callers.
        None = complete caller chain.
    """
    if max_depth is not None and max_depth < 1:
        raise ValueError("max_depth must be at least 1.")

    reverse_graph = build_symbol_reverse_graph(references)

    normalized_changes = sorted(
        {str(symbol_id) for symbol_id in changed_symbol_ids}
    )

    per_symbol_impact = {}
    combined_impact: dict[str, dict] = {}

    for changed_symbol_id in normalized_changes:
        queue = deque([(changed_symbol_id, 0)])
        visited = {changed_symbol_id}
        affected_symbols = []

        while queue:
            current_symbol_id, depth = queue.popleft()

            if max_depth is not None and depth >= max_depth:
                continue

            caller_references = reverse_graph.get(
                current_symbol_id,
                [],
            )

            callers_by_id: dict[str, list[dict]] = {}

            for reference in caller_references:
                caller_id = reference["source_symbol_id"]
                callers_by_id.setdefault(caller_id, []).append(reference)

            for caller_id in sorted(callers_by_id):
                if caller_id in visited:
                    continue

                visited.add(caller_id)
                next_depth = depth + 1

                caller_refs = callers_by_id[caller_id]
                first_reference = caller_refs[0]

                reference_sites = [
                    {
                        "reference_kind": ref["reference_kind"],
                        "start_line": ref["start_line"],
                        "end_line": ref["end_line"],
                    }
                    for ref in caller_refs
                ]

                affected = {
                    "symbol_id": caller_id,
                    "symbol": first_reference["source_symbol"],
                    "file_path": first_reference["source_file_path"],
                    "depth": next_depth,
                    "reference_sites": reference_sites,
                }

                affected_symbols.append(affected)

                if caller_id not in combined_impact:
                    combined_impact[caller_id] = {
                        **affected,
                        "impacted_by": [changed_symbol_id],
                    }
                else:
                    existing = combined_impact[caller_id]
                    existing["depth"] = min(
                        existing["depth"],
                        next_depth,
                    )

                    if changed_symbol_id not in existing["impacted_by"]:
                        existing["impacted_by"].append(
                            changed_symbol_id
                        )

                queue.append((caller_id, next_depth))

        affected_symbols.sort(
            key=lambda item: (item["depth"], item["symbol_id"])
        )

        per_symbol_impact[changed_symbol_id] = {
            "changed_symbol_id": changed_symbol_id,
            "direct_callers": [
                item
                for item in affected_symbols
                if item["depth"] == 1
            ],
            "affected_symbols": affected_symbols,
            "affected_count": len(affected_symbols),
        }

    combined_symbols = sorted(
        combined_impact.values(),
        key=lambda item: (item["depth"], item["symbol_id"]),
    )

    return {
        "changed_symbol_ids": normalized_changes,
        "per_symbol_impact": per_symbol_impact,
        "affected_symbols": combined_symbols,
        "affected_count": len(combined_symbols),
        "direct_impact_count": sum(
            1
            for item in combined_symbols
            if item["depth"] == 1
        ),
    }

def build_caller_callee_map(
    references: list[dict],
) -> dict:
    """
    Build caller and callee mappings from resolved symbol references.

    source_symbol = caller
    target_symbol = callee
    """
    callers: dict[str, list[dict]] = {}
    callees: dict[str, list[dict]] = {}

    for reference in references:
        if reference.get("resolution_status") != "resolved":
            continue

        if reference.get("reference_kind") not in {
            "call",
            "constructor",
        }:
            continue

        source_id = reference.get("source_symbol_id")
        target_id = reference.get("target_symbol_id")

        if source_id is None or target_id is None:
            continue

        source_id = str(source_id)
        target_id = str(target_id)

        call_site = {
            "caller_id": source_id,
            "caller": reference.get("source_symbol"),
            "caller_file": reference.get("source_file_path"),
            "callee_id": target_id,
            "callee": reference.get("target_symbol"),
            "callee_file": reference.get("target_file_path"),
            "reference_kind": reference.get("reference_kind"),
            "start_line": reference.get("start_line"),
            "end_line": reference.get("end_line"),
        }

        callees.setdefault(source_id, []).append(call_site)
        callers.setdefault(target_id, []).append(call_site)

    for mapping in (callers, callees):
        for entries in mapping.values():
            entries.sort(
                key=lambda item: (
                    item["caller_file"] or "",
                    item["start_line"] or 0,
                    item["callee"] or "",
                )
            )

    return {
        "callers": callers,
        "callees": callees,
        "call_count": sum(
            len(entries) for entries in callees.values()
        ),
    }


def get_symbol_call_graph(
    call_graph: dict,
    symbol_id: str,
) -> dict:
    """
    Get direct callers and callees for one symbol.
    """
    symbol_id = str(symbol_id)

    return {
        "symbol_id": symbol_id,
        "callers": call_graph["callers"].get(symbol_id, []),
        "callees": call_graph["callees"].get(symbol_id, []),
        "caller_count": len(
            call_graph["callers"].get(symbol_id, [])
        ),
        "callee_count": len(
            call_graph["callees"].get(symbol_id, [])
        ),
    }
