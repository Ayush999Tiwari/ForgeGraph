import hashlib
import json
from pathlib import Path, PurePosixPath
from typing import Any

MAX_SCIP_INDEX_BYTES = 50 * 1024 * 1024
MAX_SCIP_DOCUMENTS = 50_000
MAX_SCIP_OCCURRENCES = 2_000_000
DEFINITION_ROLE = 1

_KIND_NAMES = {
    1: "method",
    2: "property",
    7: "class",
    8: "constant",
    9: "constructor",
    11: "enum",
    12: "enum_member",
    15: "field",
    17: "function",
    21: "interface",
    26: "method",
    29: "module",
    30: "namespace",
    33: "object",
    37: "parameter",
    41: "property",
    42: "interface",
    46: "signature",
    50: "struct",
}


class SCIPImportError(ValueError):
    """Raised when a SCIP JSON index is invalid or unsafe to import."""


def _value(item: dict[str, Any], snake: str, camel: str) -> Any:
    return item.get(snake, item.get(camel))


def _safe_relative_path(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SCIPImportError("SCIP document is missing relative_path.")

    normalized = value.replace("\\", "/")
    path = PurePosixPath(normalized)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
        raise SCIPImportError("SCIP document path is not repository-relative.")
    return path.as_posix()


def _line_range(value: Any) -> tuple[int, int] | None:
    if not isinstance(value, list) or len(value) not in {3, 4}:
        return None
    if not all(isinstance(part, int) and part >= 0 for part in value):
        return None

    start_line = value[0]
    end_line = value[0] if len(value) == 3 else value[2]
    if end_line < start_line:
        return None
    return start_line + 1, end_line + 1


def _byte_offset(source: str, line_number: int, column: int, encoding: str) -> int:
    lines = source.splitlines(keepends=True)
    if line_number < 0 or line_number >= len(lines):
        return len(source.encode("utf-8"))

    prefix = "".join(lines[:line_number]).encode("utf-8")
    line = lines[line_number].rstrip("\r\n")

    if encoding == "UTF8CodeUnitOffsetFromLineStart":
        column_bytes = min(column, len(line.encode("utf-8")))
    elif encoding == "UTF16CodeUnitOffsetFromLineStart":
        consumed_units = 0
        column_bytes = 0
        for character in line:
            width = len(character.encode("utf-16-le")) // 2
            if consumed_units + width > column:
                break
            consumed_units += width
            column_bytes += len(character.encode("utf-8"))
            if consumed_units == column:
                break
    else:
        column_bytes = len(line[:column].encode("utf-8"))

    return len(prefix) + column_bytes


def _flatten_symbols(symbols: list[dict[str, Any]]) -> list[dict[str, Any]]:
    flattened = []
    stack = list(reversed(symbols))
    while stack:
        symbol = stack.pop()
        flattened.append(symbol)
        stack.extend(reversed(symbol.get("children", [])))
    return flattened


def _matching_local_symbol(
    parsed_file: dict[str, Any],
    start_line: int,
    end_line: int,
) -> dict[str, Any] | None:
    candidates = []
    for symbol in _flatten_symbols(parsed_file.get("symbols", [])):
        source_range = symbol.get("source_range") or {}
        symbol_start = source_range.get("start_line")
        symbol_end = source_range.get("end_line")
        if (
            isinstance(symbol_start, int)
            and isinstance(symbol_end, int)
            and symbol_start <= start_line
            and symbol_end >= end_line
        ):
            candidates.append(symbol)

    if not candidates:
        return None

    return min(
        candidates,
        key=lambda item: (
            item["source_range"]["end_byte"]
            - item["source_range"]["start_byte"]
        ),
    )


def _ensure_local_symbol(
    parsed_file: dict[str, Any],
    symbol: str,
    display_name: str,
    kind: Any,
    start_line: int,
    end_line: int,
    start_byte: int,
    end_byte: int,
) -> dict[str, Any]:
    matching_definitions = [
        item
        for item in _flatten_symbols(parsed_file.get("symbols", []))
        if (
            item.get("name") == display_name
            and item.get("source_range", {}).get("start_line", 0) <= start_line
            and item.get("source_range", {}).get("end_line", 0) >= end_line
        )
    ]
    if matching_definitions:
        return min(
            matching_definitions,
            key=lambda item: (
                item["source_range"]["end_byte"]
                - item["source_range"]["start_byte"]
            ),
        )

    digest = hashlib.sha256(symbol.encode("utf-8")).hexdigest()[:24]
    created = {
        "name": (display_name or symbol.rsplit("/", 1)[-1])[:255],
        "qualified_name": f"scip::{digest}",
        "kind": _KIND_NAMES.get(kind, "symbol") if isinstance(kind, int) else "symbol",
        "language": parsed_file.get("language", "unknown"),
        "parent": None,
        "children": [],
        "source_range": {
            "start_line": start_line,
            "end_line": end_line,
            "start_byte": start_byte,
            "end_byte": end_byte,
        },
    }
    parsed_file.setdefault("symbols", []).append(created)
    parsed_file["symbol_count"] = int(parsed_file.get("symbol_count", 0)) + 1
    return created


def _symbol_display_names(index: dict[str, Any]) -> dict[str, tuple[str, Any]]:
    result = {}
    for document in index.get("documents", []):
        for item in document.get("symbols", []):
            if not isinstance(item, dict):
                continue
            symbol = item.get("symbol")
            if isinstance(symbol, str) and symbol:
                result[symbol] = (
                    str(_value(item, "display_name", "displayName") or ""),
                    item.get("kind"),
                )

    external_symbols = _value(index, "external_symbols", "externalSymbols") or []
    for item in external_symbols:
        if not isinstance(item, dict):
            continue
        symbol = item.get("symbol")
        if isinstance(symbol, str) and symbol:
            result.setdefault(
                symbol,
                (
                    str(_value(item, "display_name", "displayName") or ""),
                    item.get("kind"),
                ),
            )
    return result


def import_scip_index(
    index_path: str,
    parsed_files: list[dict[str, Any]],
) -> dict[str, Any]:
    """Merge SCIP definitions and exact references into Cartograph parse results.

    Input is the JSON output of the official `scip print --json` command.
    Repository source text is always taken from Cartograph's parsed snapshot;
    text embedded in the SCIP index is never used as source evidence.
    """
    path = Path(index_path)
    if not path.is_file():
        raise SCIPImportError("SCIP JSON index file does not exist.")
    size = path.stat().st_size
    if size <= 0 or size > MAX_SCIP_INDEX_BYTES:
        raise SCIPImportError("SCIP JSON index size is outside the allowed limit.")

    try:
        index = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise SCIPImportError("SCIP JSON index could not be decoded.") from exc

    if not isinstance(index, dict):
        raise SCIPImportError("SCIP index root must be a JSON object.")

    documents = index.get("documents")
    if not isinstance(documents, list) or len(documents) > MAX_SCIP_DOCUMENTS:
        raise SCIPImportError("SCIP index documents are missing or exceed the limit.")

    for document in documents:
        if not isinstance(document, dict):
            raise SCIPImportError("SCIP document must be an object.")
        if not isinstance(document.get("symbols", []), list):
            raise SCIPImportError("SCIP document symbols must be a list.")
        if not isinstance(document.get("occurrences", []), list):
            raise SCIPImportError("SCIP document occurrences must be a list.")

    external_symbols = _value(index, "external_symbols", "externalSymbols") or []
    if not isinstance(external_symbols, list):
        raise SCIPImportError("SCIP external_symbols must be a list.")

    parsed_by_path = {
        item["file_path"]: item
        for item in parsed_files
        if isinstance(item, dict) and isinstance(item.get("file_path"), str)
    }
    metadata = index.get("metadata") or {}
    if not isinstance(metadata, dict):
        raise SCIPImportError("SCIP index metadata must be an object.")
    tool_info = _value(metadata, "tool_info", "toolInfo") or {}
    if not isinstance(tool_info, dict):
        raise SCIPImportError("SCIP tool_info metadata must be an object.")

    symbol_metadata = _symbol_display_names(index)
    definitions: dict[str, tuple[str, str]] = {}
    references_by_path: dict[str, list[dict[str, Any]]] = {}
    occurrence_count = 0
    skipped_documents = 0

    for document in documents:
        if not isinstance(document, dict):
            raise SCIPImportError("SCIP document must be an object.")

        relative_path = _safe_relative_path(
            _value(document, "relative_path", "relativePath")
        )
        parsed_file = parsed_by_path.get(relative_path)
        if parsed_file is None:
            skipped_documents += 1
            continue

        occurrences = document.get("occurrences", [])
        if not isinstance(occurrences, list):
            raise SCIPImportError("SCIP document occurrences must be a list.")
        occurrence_count += len(occurrences)
        if occurrence_count > MAX_SCIP_OCCURRENCES:
            raise SCIPImportError("SCIP index contains too many occurrences.")

        encoding = _value(
            document,
            "position_encoding",
            "positionEncoding",
        ) or "UTF32CodeUnitOffsetFromLineStart"
        source = parsed_file.get("source_code", "")

        for occurrence in occurrences:
            if not isinstance(occurrence, dict):
                continue
            symbol = occurrence.get("symbol")
            roles = _value(occurrence, "symbol_roles", "symbolRoles") or 0
            source_range = _line_range(occurrence.get("range"))
            if (
                not isinstance(symbol, str)
                or not symbol
                or not isinstance(roles, int)
                or not (roles & DEFINITION_ROLE)
                or source_range is None
            ):
                continue

            range_value = occurrence["range"]
            definition_range = (
                _value(occurrence, "enclosing_range", "enclosingRange")
                or range_value
            )
            definition_lines = _line_range(definition_range)
            if definition_lines is None:
                definition_range = range_value
                definition_lines = source_range
            start_line, end_line = definition_lines
            start_byte = _byte_offset(
                source,
                definition_range[0],
                definition_range[1],
                encoding,
            )
            end_line_index = (
                definition_range[0]
                if len(definition_range) == 3
                else definition_range[2]
            )
            end_column = (
                definition_range[2]
                if len(definition_range) == 3
                else definition_range[3]
            )
            end_byte = _byte_offset(
                source,
                end_line_index,
                end_column,
                encoding,
            )
            display_name, kind = symbol_metadata.get(symbol, ("", None))
            local_symbol = _ensure_local_symbol(
                parsed_file,
                symbol,
                display_name,
                kind,
                start_line,
                end_line,
                start_byte,
                end_byte,
            )
            definitions[symbol] = (
                relative_path,
                local_symbol["qualified_name"],
            )

    for document in documents:
        if not isinstance(document, dict):
            continue
        relative_path = _safe_relative_path(
            _value(document, "relative_path", "relativePath")
        )
        parsed_file = parsed_by_path.get(relative_path)
        if parsed_file is None:
            continue

        encoding = _value(
            document,
            "position_encoding",
            "positionEncoding",
        ) or "UTF32CodeUnitOffsetFromLineStart"
        source = parsed_file.get("source_code", "")
        references = references_by_path.setdefault(relative_path, [])

        for occurrence in document.get("occurrences", []):
            if not isinstance(occurrence, dict):
                continue
            symbol = occurrence.get("symbol")
            roles = _value(occurrence, "symbol_roles", "symbolRoles") or 0
            range_value = occurrence.get("range")
            source_range = _line_range(range_value)
            if (
                not isinstance(symbol, str)
                or not symbol
                or not isinstance(roles, int)
                or roles & DEFINITION_ROLE
                or source_range is None
            ):
                continue

            start_line, end_line = source_range
            target = definitions.get(symbol)
            display_name, _ = symbol_metadata.get(symbol, ("", None))
            caller = _matching_local_symbol(parsed_file, start_line, end_line)
            if caller is None:
                caller = _matching_local_symbol(parsed_file, start_line, start_line)

            start_byte = _byte_offset(source, range_value[0], range_value[1], encoding)
            end_line_index = range_value[0] if len(range_value) == 3 else range_value[2]
            end_column = range_value[2] if len(range_value) == 3 else range_value[3]
            end_byte = _byte_offset(source, end_line_index, end_column, encoding)

            references.append(
                {
                    "source_symbol": caller.get("qualified_name") if caller else None,
                    "target_name": (display_name or symbol.rsplit("/", 1)[-1])[:1000],
                    "target_file_path": target[0] if target else None,
                    "target_symbol": target[1] if target else None,
                    "reference_kind": "scip_reference",
                    "language": parsed_file.get("language", "unknown"),
                    "resolution_status": "resolved" if target else "unresolved",
                    "start_line": start_line,
                    "end_line": end_line,
                    "start_byte": start_byte,
                    "end_byte": end_byte,
                }
            )

    inserted = 0
    for file_path, new_references in references_by_path.items():
        parsed_file = parsed_by_path[file_path]
        existing = parsed_file.setdefault("references", [])
        existing_locations = {
            (item.get("start_byte"), item.get("end_byte"))
            for item in existing
        }
        for reference in new_references:
            location = (reference["start_byte"], reference["end_byte"])
            if location in existing_locations:
                existing[:] = [
                    item
                    for item in existing
                    if (item.get("start_byte"), item.get("end_byte")) != location
                ]
            existing.append(reference)
            existing_locations.add(location)
            inserted += 1

    return {
        "status": "imported",
        "document_count": len(documents),
        "indexed_document_count": len(documents) - skipped_documents,
        "skipped_document_count": skipped_documents,
        "definition_count": len(definitions),
        "reference_count": inserted,
        "resolved_reference_count": sum(
            item["resolution_status"] == "resolved"
            for items in references_by_path.values()
            for item in items
        ),
        "producer": tool_info.get("name"),
        "protocol": "SCIP",
    }
