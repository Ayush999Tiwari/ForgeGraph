
from pathlib import Path
from typing import Any

from forgegraph_worker.cartograph.language_registry import (
    get_language_for_path,
    get_parser_for_path,
)
from forgegraph_worker.cartograph.models import ImportReference
from forgegraph_worker.cartograph.symbol_extractor import extract_symbols
from forgegraph_worker.cartograph.symbol_reference_extractor import (
    extract_symbol_references,
)

IMPORT_TYPES = {
    "import_statement",
    "import_declaration",
    "import_from_statement",
    "using_declaration",
    "use_declaration",
    "use_statement",
    "preproc_include",
    "extern_crate_declaration",
    "package_clause",
}


def extract_imports(
    root_node: Any,
    language: str,
) -> list[ImportReference]:
    imports = []
    stack = [root_node]

    while stack:
        node = stack.pop()

        if node.type in IMPORT_TYPES:
            statement = node.text.decode(
                "utf-8",
                errors="replace",
            )

            imports.append(
                ImportReference(
                    statement=statement,
                    language=language,
                    start_line=node.start_point.row + 1,
                    end_line=node.end_point.row + 1,
                )
            )

        stack.extend(reversed(node.children))

    return imports


def count_symbols(symbols: list) -> int:
    total = 0

    for symbol in symbols:
        total += 1
        total += count_symbols(symbol.children)

    return total


def parse_source(
    file_path: str | Path,
    source: bytes,
) -> dict:
    path = Path(file_path)

    language = get_language_for_path(path)

    if language is None:
        raise ValueError(
            f"Unsupported source language: {path.suffix}"
        )

    parser = get_parser_for_path(path)

    if parser is None:
        raise ValueError(
            f"No parser available for language: {language}"
        )

    tree = parser.parse(source)
    root_node = tree.root_node

    symbols = extract_symbols(
        root_node=root_node,
        language=language,
    )
    references = extract_symbol_references(
        root_node=root_node,
        language=language,
        symbols=[
            symbol.to_dict()
            for symbol in symbols
        ],
    )
    imports = extract_imports(
        root_node=root_node,
        language=language,
    )

    return {
        "file_path": path.as_posix(),
        "language": language,
        "has_syntax_errors": root_node.has_error,
        "symbols": [
            symbol.to_dict()
            for symbol in symbols
        ],
        "imports": [
            reference.to_dict()
            for reference in imports
        ],
        "symbol_count": count_symbols(symbols),
        "import_count": len(imports),
        "references": references,
        "reference_count": len(references),
    }


def parse_source_file(file_path: str | Path) -> dict:
    path = Path(file_path)

    if not path.is_file():
        raise FileNotFoundError(path)

    if path.stat().st_size > 5 * 1024 * 1024:
        raise ValueError(
            "Source file exceeds the 5 MB parsing limit."
        )

    return parse_source(
        file_path=path,
        source=path.read_bytes(),
    )
