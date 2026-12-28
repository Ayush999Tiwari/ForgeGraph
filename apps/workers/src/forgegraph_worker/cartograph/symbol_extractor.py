
from typing import Any

from forgegraph_worker.cartograph.models import (
    SourceRange,
    Symbol,
    SymbolKind,
)

DEFINITION_TYPES: dict[str, set[str]] = {
    "class": {
        "class_definition",
        "class_declaration",
        "class_specifier",
        "class",
    },
    "interface": {
        "interface_declaration",
        "interface",
        "trait_declaration",
    },
    "struct": {
        "struct_item",
        "struct_declaration",
        "struct_specifier",
    },
    "enum": {
        "enum_declaration",
        "enum_item",
    },
    "trait": {
        "trait_item",
    },
    "function": {
        "function_definition",
        "function_declaration",
        "function_item",
        "function",
        "arrow_function",
        "function_signature_item",
    },
    "method": {
        "method_definition",
        "method_declaration",
        "method",
        "constructor_declaration",
        "constructor_definition",
    },
    "module": {
        "mod_item",
    },
}


IDENTIFIER_TYPES = {
    "identifier",
    "type_identifier",
    "field_identifier",
    "namespace_identifier",
    "operator_name",
}


def _decode_node(node: Any) -> str | None:
    if node is None or node.text is None:
        return None

    value = node.text.decode("utf-8", errors="replace").strip()

    return value or None


def _find_declarator_name(node: Any) -> str | None:
    """
    Extract the declared identifier from C/C++ declarators.

    Handles nested pointer, reference, and function declarators
    without blindly selecting parameter identifiers.
    """
    if node is None:
        return None

    if node.type in IDENTIFIER_TYPES:
        return _decode_node(node)

    declarator = node.child_by_field_name("declarator")

    if declarator is not None:
        return _find_declarator_name(declarator)

    for child in node.children:
        if child.type in IDENTIFIER_TYPES:
            return _decode_node(child)

    return None


def get_node_name(node: Any) -> str | None:
    """
    Resolve a symbol name using Tree-sitter grammar fields.
    """
    name_node = node.child_by_field_name("name")

    if name_node is not None:
        return _decode_node(name_node)

    declarator = node.child_by_field_name("declarator")

    if declarator is not None:
        return _find_declarator_name(declarator)

    # Some grammars expose the name through a direct identifier child.
    for child in node.children:
        if child.type in IDENTIFIER_TYPES:
            return _decode_node(child)

    return None


def classify_node(node_type: str) -> str | None:
    for kind, node_types in DEFINITION_TYPES.items():
        if node_type in node_types:
            return kind

    return None


def extract_symbols(
    root_node: Any,
    language: str,
) -> list[Symbol]:
    symbols: list[Symbol] = []

    def visit(
        node: Any,
        parent_symbol: Symbol | None = None,
    ) -> None:
        node_kind = classify_node(node.type)
        current_parent = parent_symbol

        if node_kind is not None:
            name = get_node_name(node)

            if name:
                kind: SymbolKind = node_kind  # type: ignore[assignment]

                if (
                    kind == "function"
                    and parent_symbol is not None
                    and parent_symbol.kind in {
                        "class",
                        "interface",
                        "struct",
                        "trait",
                    }
                ):
                    kind = "method"

                qualified_name = (
                    f"{parent_symbol.qualified_name}.{name}"
                    if parent_symbol
                    else name
                )

                symbol = Symbol(
                    name=name,
                    kind=kind,
                    language=language,
                    qualified_name=qualified_name,
                    parent=(
                        parent_symbol.qualified_name
                        if parent_symbol
                        else None
                    ),
                    source_range=SourceRange(
                        start_line=node.start_point.row + 1,
                        end_line=node.end_point.row + 1,
                        start_byte=node.start_byte,
                        end_byte=node.end_byte,
                    ),
                )

                if parent_symbol is not None:
                    parent_symbol.children.append(symbol)
                else:
                    symbols.append(symbol)

                current_parent = symbol

        for child in node.children:
            visit(child, current_parent)

    visit(root_node)

    return symbols
