
from typing import Any

CALL_NODE_TYPES = {
    "call",
    "call_expression",
    "method_invocation",
    "method_call_expression",
    "object_creation_expression",
    "new_expression",
}

CONSTRUCTOR_NODE_TYPES = {
    "object_creation_expression",
    "new_expression",
}

INHERITANCE_NODE_TYPES = {
    "class_definition",
    "class_heritage",
    "extends_clause",
    "implements_clause",
    "base_class_clause",
    "superclass",
    "super_interfaces",
}

IGNORED_TARGET_TYPES = {
    "arguments",
    "argument_list",
    "type_arguments",
    "template_argument_list",
    "block",
    "class_body",
    "declaration_list",
    "statement_block",
}


def _node_text(node: Any) -> str | None:
    if node is None or node.text is None:
        return None

    value = node.text.decode("utf-8", errors="replace").strip()
    return value or None


def _field_text(node: Any, *field_names: str) -> str | None:
    for field_name in field_names:
        value = _node_text(node.child_by_field_name(field_name))
        if value:
            return value

    return None


def _flatten_symbols(symbols: list[dict]) -> list[dict]:
    flattened = []
    stack = list(reversed(symbols))

    while stack:
        symbol = stack.pop()
        flattened.append(symbol)
        stack.extend(reversed(symbol.get("children", [])))

    return flattened


def _find_enclosing_symbol(
    node: Any,
    symbols: list[dict],
) -> dict | None:
    candidates = []

    for symbol in symbols:
        source_range = symbol["source_range"]

        if (
            source_range["start_byte"] <= node.start_byte
            and source_range["end_byte"] >= node.end_byte
        ):
            candidates.append(symbol)

    if not candidates:
        return None

    return min(
        candidates,
        key=lambda symbol: (
            symbol["source_range"]["end_byte"]
            - symbol["source_range"]["start_byte"]
        ),
    )


def _get_call_target(node: Any) -> str | None:
    """Extract a call target across common Tree-sitter grammars."""
    if node.type == "method_invocation":
        object_name = _field_text(node, "object", "receiver")
        method_name = _field_text(node, "name", "method")

        if object_name and method_name:
            return f"{object_name}.{method_name}"

        return method_name or object_name

    if node.type == "method_call_expression":
        receiver = _field_text(node, "receiver", "object")
        method = _field_text(node, "name", "method")

        if receiver and method:
            return f"{receiver}.{method}"

        if method:
            return method

    target = _field_text(
        node,
        "function",
        "type",
        "name",
        "method",
    )
    if target:
        return target

    # Fallback for grammars whose field names differ.
    for child in node.named_children:
        if child.type in IGNORED_TARGET_TYPES:
            continue

        value = _node_text(child)
        if value:
            return value

    return None


def _is_class_target(
    target_name: str,
    symbols: list[dict],
) -> bool:
    """Classify a call as a constructor when its target is an indexed class."""
    target_leaf = target_name.rsplit(".", maxsplit=1)[-1]

    return any(
        symbol.get("kind") == "class"
        and (
            symbol.get("name") == target_leaf
            or symbol.get("qualified_name") == target_name
        )
        for symbol in symbols
    )


def _get_inheritance_targets(node: Any) -> list[tuple[Any, str]]:
    """Extract individual base-type nodes, not the complete class declaration."""
    targets = []

    if node.type == "class_definition":
        arguments = next(
            (
                child
                for child in node.named_children
                if child.type == "argument_list"
            ),
            None,
        )

        if arguments is None:
            return targets

        for child in arguments.named_children:
            if child.type in IGNORED_TARGET_TYPES:
                continue

            value = _node_text(child)
            if value:
                targets.append((child, value))

        return targets

    for child in node.named_children:
        if child.type in IGNORED_TARGET_TYPES:
            continue

        value = _node_text(child)
        if value:
            targets.append((child, value))

    return targets


def _get_python_variable_types(
    root_node: Any,
    symbols: list[dict],
) -> dict[tuple[str | None, str], str]:
    """Infer simple Python variable types from constructor assignments."""
    variable_types = {}
    class_names = {
        symbol["name"]
        for symbol in symbols
        if symbol.get("kind") == "class"
    }

    stack = [root_node]

    while stack:
        node = stack.pop()

        if node.type == "assignment":
            left = node.child_by_field_name("left")
            right = node.child_by_field_name("right")

            if left is not None and right is not None:
                variable_name = _node_text(left)

                if right.type == "call":
                    function = right.child_by_field_name("function")
                    class_name = _node_text(function)

                    if class_name:
                        class_name = class_name.rsplit(".", maxsplit=1)[-1]

                    if (
                        variable_name
                        and class_name
                        and class_name in class_names
                    ):
                        scope = _find_enclosing_symbol(node, symbols)
                        scope_name = (
                            scope["qualified_name"]
                            if scope is not None
                            else None
                        )

                        variable_types[(scope_name, variable_name)] = (
                            class_name
                        )

        stack.extend(reversed(node.named_children))

    return variable_types


def _resolve_python_method_target(
    node: Any,
    variable_types: dict[tuple[str | None, str], str],
    symbols: list[dict],
    caller: dict | None,
) -> str | None:
    """Resolve a Python instance method when its receiver type is known."""
    function = node.child_by_field_name("function")

    if function is None or function.type != "attribute":
        return None

    object_node = function.child_by_field_name("object")
    attribute_node = function.child_by_field_name("attribute")

    object_name = _node_text(object_node)
    method_name = _node_text(attribute_node)

    if not object_name or not method_name:
        return None

    scope_name = (
        caller["qualified_name"]
        if caller is not None
        else None
    )

    class_name = variable_types.get((scope_name, object_name))
    if class_name is None:
        return None

    matching_classes = [
        symbol
        for symbol in symbols
        if (
            symbol.get("kind") == "class"
            and symbol.get("name") == class_name
        )
    ]

    if len(matching_classes) != 1:
        return None

    class_qualified_name = matching_classes[0]["qualified_name"]

    matching_methods = [
        symbol
        for symbol in symbols
        if (
            symbol.get("kind") == "method"
            and symbol.get("name") == method_name
            and symbol.get("qualified_name", "").startswith(
                f"{class_qualified_name}."
            )
        )
    ]

    if len(matching_methods) != 1:
        return None

    return matching_methods[0]["qualified_name"]


def _extract_reference(
    node: Any,
    language: str,
    symbols: list[dict],
    reference_kind: str,
    target_name: str | None = None,
) -> dict | None:
    if target_name is None:
        target_name = _get_call_target(node)

    if not target_name:
        return None

    caller = _find_enclosing_symbol(node, symbols)

    if (
        reference_kind == "call"
        and _is_class_target(target_name, symbols)
    ):
        reference_kind = "constructor"

    return {
        "source_symbol": (
            caller["qualified_name"]
            if caller is not None
            else None
        ),
        "target_name": target_name,
        "reference_kind": reference_kind,
        "language": language,
        "start_line": node.start_point.row + 1,
        "end_line": node.end_point.row + 1,
        "start_byte": node.start_byte,
        "end_byte": node.end_byte,
    }


def extract_symbol_references(
    root_node: Any,
    language: str,
    symbols: list[dict],
) -> list[dict]:
    """Extract call, constructor, and inheritance references."""
    flattened_symbols = _flatten_symbols(symbols)

    variable_types = {}
    if language == "python":
        variable_types = _get_python_variable_types(
            root_node,
            flattened_symbols,
        )

    references = []
    seen_references = set()
    stack = [root_node]

    while stack:
        node = stack.pop()

        if node.type in CALL_NODE_TYPES:
            reference_kind = (
                "constructor"
                if node.type in CONSTRUCTOR_NODE_TYPES
                else "call"
            )

            reference = _extract_reference(
                node=node,
                language=language,
                symbols=flattened_symbols,
                reference_kind=reference_kind,
            )

            if (
                reference is not None
                and language == "python"
                and reference_kind == "call"
            ):
                caller = _find_enclosing_symbol(
                    node,
                    flattened_symbols,
                )

                resolved_target = _resolve_python_method_target(
                    node=node,
                    variable_types=variable_types,
                    symbols=flattened_symbols,
                    caller=caller,
                )

                if resolved_target:
                    reference["target_name"] = resolved_target

            if reference is not None:
                key = (
                    reference["source_symbol"],
                    reference["target_name"],
                    reference["reference_kind"],
                    reference["start_byte"],
                    reference["end_byte"],
                )

                if key not in seen_references:
                    references.append(reference)
                    seen_references.add(key)

        elif node.type in INHERITANCE_NODE_TYPES:
            for target_node, target_name in _get_inheritance_targets(node):
                reference = _extract_reference(
                    node=target_node,
                    language=language,
                    symbols=flattened_symbols,
                    reference_kind="inheritance",
                    target_name=target_name,
                )

                if reference is not None:
                    key = (
                        reference["source_symbol"],
                        reference["target_name"],
                        reference["reference_kind"],
                        reference["start_byte"],
                        reference["end_byte"],
                    )

                    if key not in seen_references:
                        references.append(reference)
                        seen_references.add(key)

        stack.extend(reversed(node.named_children))

    return references
