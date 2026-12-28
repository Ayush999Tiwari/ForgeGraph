
import ast
import posixpath
import re
from pathlib import Path, PurePosixPath

JS_EXTENSIONS = (
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".mts",
    ".cts",
    ".mjs",
    ".cjs",
)

SOURCE_EXTENSIONS = (
    ".py",
    ".pyi",
    *JS_EXTENSIONS,
    ".java",
    ".go",
    ".c",
    ".h",
    ".cpp",
    ".cc",
    ".cxx",
    ".hpp",
    ".hh",
    ".hxx",
    ".rs",
)

JS_IMPORT_PATTERN = re.compile(
    r"""(?:\bimport\s+(?:type\s+)?(?:[\s\S]*?\s+from\s+)?"""
    r"""|\bexport\s+(?:[\s\S]*?\s+from\s+)?)['"]([^'"]+)['"]"""
    r"""|\bimport\s*\(\s*['"]([^'"]+)['"]\s*\)"""
    r"""|\brequire\s*\(\s*['"]([^'"]+)['"]\s*\)"""
)

JAVA_IMPORT_PATTERN = re.compile(
    r"\bimport\s+(static\s+)?([\w.]+(?:\.\*)?)\s*;"
)

C_INCLUDE_PATTERN = re.compile(
    r'^\s*#\s*include\s*(?:"([^"]+)"|<([^>]+)>)',
    re.MULTILINE,
)

GO_IMPORT_PATTERN = re.compile(
    r'["]([^"]+)["]'
)

RUST_USE_PATTERN = re.compile(
    r"\b(?:use|mod)\s+([^;]+);"
)


def normalize_path(value: str) -> str:
    value = value.replace("\\", "/")
    path = PurePosixPath(value)

    if path.is_absolute():
        raise ValueError(
            f"Invalid repository-relative path: {value}"
        )

    normalized = posixpath.normpath(value)

    if normalized == ".." or normalized.startswith("../"):
        raise ValueError(
            f"Invalid repository-relative path: {value}"
        )

    if normalized == ".":
        return ""

    return normalized


def build_file_index(file_paths: list[str]) -> dict[str, str]:
    return {
        normalize_path(path): normalize_path(path)
        for path in file_paths
    }


def resolve_candidates(
    candidates: list[str],
    file_index: dict[str, str],
) -> str | None:
    for candidate in candidates:
        try:
            normalized = normalize_path(candidate)
        except ValueError:
            continue

        if normalized in file_index:
            return file_index[normalized]

    return None


# ---------------------------------------------------------------------
# Python dependency resolution
# ---------------------------------------------------------------------


def resolve_python_module(
    module_parts: list[str],
    current_file: str,
    file_index: dict[str, str],
    allow_source_root_lookup: bool = True,
) -> str | None:
    if not module_parts:
        return None

    module_path = "/".join(module_parts)

    candidates = [
        f"{module_path}.py",
        f"{module_path}.pyi",
        f"{module_path}/__init__.py",
        f"{module_path}/__init__.pyi",
    ]

    target = resolve_candidates(candidates, file_index)

    if target:
        return target

    if not allow_source_root_lookup:
        return None

    current_parts = PurePosixPath(current_file).parts
    source_root = current_parts[0] if len(current_parts) > 1 else None

    suffix_matches = set()

    for candidate in candidates:
        for path in file_index:
            if path.endswith("/" + candidate):
                if source_root and not path.startswith(source_root + "/"):
                    continue

                suffix_matches.add(path)

    if len(suffix_matches) == 1:
        return next(iter(suffix_matches))

    return None


def resolve_python_import(
    statement: str,
    current_file: str,
    file_index: dict[str, str],
) -> list[str]:
    try:
        node = ast.parse(statement).body[0]
    except (SyntaxError, IndexError):
        return []

    current = PurePosixPath(current_file)

    if isinstance(node, ast.Import):
        resolved = []

        for alias in node.names:
            target = resolve_python_module(
                alias.name.split("."),
                current_file,
                file_index,
            )

            if (
                target
                and target != current_file
                and target not in resolved
            ):
                resolved.append(target)

        return resolved

    if not isinstance(node, ast.ImportFrom):
        return []

    base_parts = []

    if node.level:
        package_parts = list(current.parent.parts)
        remove_count = node.level - 1

        if remove_count:
            if remove_count >= len(package_parts):
                return []

            package_parts = package_parts[:-remove_count]

        module_parts = (
            node.module.split(".")
            if node.module
            else []
        )

        base_parts = package_parts + module_parts

        target = resolve_python_module(
            base_parts,
            current_file,
            file_index,
            allow_source_root_lookup=False,
        )

    else:
        module_parts = (
            node.module.split(".")
            if node.module
            else []
        )

        target = resolve_python_module(
            module_parts,
            current_file,
            file_index,
        )

    if target and target != current_file:
        return [target]

    resolved = []

    for alias in node.names:
        if alias.name == "*":
            continue

        alias_parts = (
            base_parts + [alias.name]
            if node.level
            else module_parts + [alias.name]
        )

        target = resolve_python_module(
            alias_parts,
            current_file,
            file_index,
            allow_source_root_lookup=not bool(node.level),
        )

        if (
            target
            and target != current_file
            and target not in resolved
        ):
            resolved.append(target)

    return resolved


# ---------------------------------------------------------------------
# JavaScript / TypeScript dependency resolution
# ---------------------------------------------------------------------


def get_javascript_candidates(target: str) -> list[str]:
    candidates = [target]

    suffix = PurePosixPath(target).suffix

    if not suffix:
        candidates.extend(
            target + extension
            for extension in JS_EXTENSIONS
        )

        candidates.extend(
            f"{target}/index{extension}"
            for extension in JS_EXTENSIONS
        )

    elif suffix in JS_EXTENSIONS:
        # TypeScript projects may import ./file.js while the
        # actual source file is file.ts or file.tsx.
        stem = target[:-len(suffix)]

        candidates.extend(
            stem + extension
            for extension in JS_EXTENSIONS
            if extension != suffix
        )

    return candidates


def get_javascript_alias_candidates(
    module: str,
    current_file: str,
) -> list[str]:
    candidates = []

    if module.startswith(("@/", "~/")):
       alias_path = module[2:]
    else:
       return candidates

    current_parts = PurePosixPath(current_file).parts

    # Infer the source root from the importing file.
    # Example:
    # frontend/src/app/page.tsx
    # alias root = frontend/src
    source_roots = []

    for index, part in enumerate(current_parts[:-1]):
        if part in {"src", "app"}:
            source_roots.append(
                PurePosixPath(*current_parts[:index + 1])
            )

    for root in reversed(source_roots):
        candidates.append(
            (root / alias_path).as_posix()
        )

    # Also support repositories where aliases point to
    # the repository root.
    candidates.append(alias_path)

    return candidates


def resolve_javascript_import(
    statement: str,
    current_file: str,
    file_index: dict[str, str],
) -> list[str]:
    match = JS_IMPORT_PATTERN.search(statement)

    if not match:
        return []

    module = next(
        (
            group
            for group in match.groups()
            if group is not None
        ),
        None,
    )

    if not module:
        return []

    candidates = []

    if module.startswith("."):
        base = PurePosixPath(current_file).parent
        target = (base / module).as_posix()

        candidates.extend(
            get_javascript_candidates(target)
        )

    elif module.startswith(("@/", "~/")):
        alias_candidates = get_javascript_alias_candidates(
            module,
            current_file,
        )

        for target in alias_candidates:
            candidates.extend(
                get_javascript_candidates(target)
            )

    elif module.startswith("src/"):
        candidates.extend(
            get_javascript_candidates(module)
        )

    else:
        # Bare package imports such as react, next/navigation
        # and axios are external dependencies.
        return []

    resolved = resolve_candidates(candidates, file_index)

    return (
        [resolved]
        if resolved and resolved != current_file
        else []
    )


# ---------------------------------------------------------------------
# C / C++ dependency resolution
# ---------------------------------------------------------------------


def resolve_c_import(
    statement: str,
    current_file: str,
    file_index: dict[str, str],
    include_dirs: list[str] | None = None,
) -> list[str]:
    match = C_INCLUDE_PATTERN.search(statement)

    if not match:
        return []

    quoted_path = match.group(1)
    angle_path = match.group(2)

    include_path = quoted_path or angle_path
    parent = PurePosixPath(current_file).parent

    candidates = []

    if quoted_path:
        candidates.append(
            (parent / include_path).as_posix()
        )

    for directory in include_dirs or []:
        candidates.append(
            (PurePosixPath(directory) / include_path).as_posix()
        )

    candidates.append(include_path)

    resolved = resolve_candidates(candidates, file_index)

    return [resolved] if resolved else []


def is_external_c_import(statement: str) -> bool:
    match = C_INCLUDE_PATTERN.search(statement)

    if not match:
        return False

    return match.group(2) is not None


# ---------------------------------------------------------------------
# Java dependency resolution
# ---------------------------------------------------------------------


def resolve_java_import(
    statement: str,
    file_index: dict[str, str],
) -> list[str]:
    match = JAVA_IMPORT_PATTERN.search(statement)

    if not match:
        return []

    is_static = match.group(1) is not None
    import_name = match.group(2)

    if is_static:
        if import_name.endswith(".*"):
            class_name = import_name.removesuffix(".*")
        else:
            class_name = import_name.rsplit(".", 1)[0]

        target = class_name.replace(".", "/") + ".java"
        resolved = resolve_candidates([target], file_index)

        if resolved:
            return [resolved]

        suffix_matches = [
            path
            for path in file_index
            if path.endswith("/" + target)
        ]

        return suffix_matches if len(suffix_matches) == 1 else []

    if import_name.endswith(".*"):
        package_path = import_name.removesuffix(".*").replace(".", "/")

        matches = [
            path
            for path in file_index
            if (
                PurePosixPath(path).suffix == ".java"
                and (
                    PurePosixPath(path).parent.as_posix() == package_path
                    or PurePosixPath(path).parent.as_posix().endswith(
                        "/" + package_path
                    )
                )
            )
        ]

        return sorted(set(matches))

    target = import_name.replace(".", "/") + ".java"
    resolved = resolve_candidates([target], file_index)

    if resolved:
        return [resolved]

    suffix_matches = [
        path
        for path in file_index
        if path.endswith("/" + target)
    ]

    return suffix_matches if len(suffix_matches) == 1 else []


# ---------------------------------------------------------------------
# Go dependency resolution
# ---------------------------------------------------------------------


def resolve_go_import(
    statement: str,
    file_index: dict[str, str],
    module_path: str | None,
) -> list[str]:
    if not module_path:
        return []

    resolved = []

    for import_path in GO_IMPORT_PATTERN.findall(statement):
        if import_path == module_path:
            relative = ""
        elif import_path.startswith(module_path + "/"):
            relative = import_path[len(module_path) + 1:]
        else:
            continue

        matches = [
            path
            for path in file_index
            if (
                PurePosixPath(path).parent.as_posix() == relative
                or (
                    relative == ""
                    and PurePosixPath(path).parent.as_posix() == "."
                )
            )
            and path.endswith(".go")
        ]

        resolved.extend(matches)

    return sorted(set(resolved))


def get_go_module_path(source_root: str) -> str | None:
    go_mod = Path(source_root) / "go.mod"

    try:
        with go_mod.open(encoding="utf-8") as file:
            for line in file:
                match = re.match(
                    r"^\s*module\s+(\S+)",
                    line,
                )

                if match:
                    return match.group(1)

    except OSError:
        return None

    return None


# ---------------------------------------------------------------------
# Rust dependency resolution
# ---------------------------------------------------------------------


def resolve_rust_import(
    statement: str,
    current_file: str,
    file_index: dict[str, str],
) -> list[str]:
    match = RUST_USE_PATTERN.search(statement)

    if not match:
        return []

    import_name = match.group(1).strip()
    current_path = PurePosixPath(current_file)
    current_parent = current_path.parent

    if current_path.name in {"main.rs", "lib.rs", "mod.rs"}:
        current_module_dir = current_parent
    else:
        current_module_dir = current_parent / current_path.stem

    if statement.lstrip().startswith("mod "):
        module_name = import_name.strip()

        candidates = [
            (current_module_dir / f"{module_name}.rs").as_posix(),
            (current_module_dir / module_name / "mod.rs").as_posix(),
        ]

        resolved = resolve_candidates(candidates, file_index)

        return [resolved] if resolved else []

    if import_name.startswith("crate::"):
        module_path = import_name.removeprefix("crate::")
        base_dir = current_parent

        for index, part in enumerate(current_path.parts):
            if part == "src":
                base_dir = PurePosixPath(
                    *current_path.parts[:index + 1]
                )
                break

    elif import_name.startswith("self::"):
        module_path = import_name.removeprefix("self::")
        base_dir = current_module_dir

    elif import_name.startswith("super::"):
        module_path = import_name
        base_dir = current_module_dir

        while module_path.startswith("super::"):
            base_dir = base_dir.parent
            module_path = module_path.removeprefix("super::")

    else:
        return []

    parts = module_path.split("::")
    candidates = []

    for length in range(len(parts), 0, -1):
        relative = "/".join(parts[:length])

        candidates.extend(
            [
                (base_dir / f"{relative}.rs").as_posix(),
                (base_dir / relative / "mod.rs").as_posix(),
            ]
        )

    resolved = resolve_candidates(candidates, file_index)

    return (
        [resolved]
        if resolved and resolved != current_file
        else []
    )


# ---------------------------------------------------------------------
# Dependency graph construction
# ---------------------------------------------------------------------


def analyze_dependencies(
    parsed_files: list[dict],
    source_root: str,
    include_dirs: list[str] | None = None,
) -> dict:
    file_paths = [
        item["file_path"]
        for item in parsed_files
    ]

    file_index = build_file_index(file_paths)
    module_path = get_go_module_path(source_root)

    edges = []
    unresolved = []
    external = []

    for item in parsed_files:
        source = normalize_path(item["file_path"])
        language = item["language"]

        for reference in item.get("imports", []):
            statement = reference["statement"]
            targets = []

            if language == "python":
                targets = resolve_python_import(
                    statement,
                    source,
                    file_index,
                )

            elif language in {"javascript", "typescript", "tsx"}:
                targets = resolve_javascript_import(
                    statement,
                    source,
                    file_index,
                )

            elif language in {"c", "cpp"}:
                targets = resolve_c_import(
                    statement,
                    source,
                    file_index,
                    include_dirs,
                )

            elif language == "java":
                targets = resolve_java_import(
                    statement,
                    file_index,
                )

            elif language == "go":
                targets = resolve_go_import(
                    statement,
                    file_index,
                    module_path,
                )

            elif language == "rust":
                targets = resolve_rust_import(
                    statement,
                    source,
                    file_index,
                )

            for target in targets:
                edges.append(
                    {
                        "source": source,
                        "target": target,
                        "line": reference["start_line"],
                        "language": language,
                    }
                )

            if not targets:
                import_record = {
                    "source": source,
                    "statement": statement,
                    "language": language,
                    "line": reference["start_line"],
                }

                if (
                    language in {"c", "cpp"}
                    and is_external_c_import(statement)
                ):
                    external.append(import_record)
                else:
                    unresolved.append(import_record)

    unique_edges = {
        (
            edge["source"],
            edge["target"],
            edge["line"],
            edge["language"],
        ): edge
        for edge in edges
    }

    final_edges = list(unique_edges.values())

    return {
        "nodes": sorted(file_index),
        "edges": final_edges,
        "unresolved_imports": unresolved,
        "external_imports": external,
        "node_count": len(file_index),
        "edge_count": len(final_edges),
        "unresolved_count": len(unresolved),
        "external_count": len(external),
    }
