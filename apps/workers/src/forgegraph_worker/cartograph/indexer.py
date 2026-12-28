
import ast
import asyncio
import os
import re
from pathlib import Path, PurePosixPath

from forgegraph_worker.cartograph.dependency_analyzer import (
    analyze_dependencies,
)
from forgegraph_worker.cartograph.impact_analyzer import (
    analyze_impact,
)
from forgegraph_worker.cartograph.language_registry import (
    get_supported_extensions,
)
from forgegraph_worker.cartograph.parser import parse_source

IGNORED_DIRECTORIES = {
    ".git",
    ".next",
    ".venv",
    "venv",
    "__pycache__",
    "node_modules",
    "dist",
    "build",
    "coverage",
    ".turbo",
    ".cache",
    ".forgegraph",
    ".forgegraph-artifacts",
    "forgegraph-artifacts",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    ".tox",
    ".nox",
    ".hypothesis",
}

MAX_FILE_SIZE = 5 * 1024 * 1024
MAX_SOURCE_FILES = 10_000
MAX_REPOSITORY_FILES = 10_000
MAX_METADATA_FILE_SIZE = 20 * 1024
MAX_METADATA_TOTAL_BYTES = 100 * 1024

METADATA_FILENAMES = {
    "pyproject.toml",
    "setup.cfg",
    "pytest.ini",
    "tox.ini",
    "requirements.txt",
    "requirements-dev.txt",
    "package.json",
    "tsconfig.json",
    "go.mod",
    "cargo.toml",
    "pom.xml",
    "build.gradle",
    "build.gradle.kts",
    "dockerfile",
    "docker-compose.yml",
    "docker-compose.yaml",
    "compose.yml",
    "compose.yaml",
    "makefile",
    "alembic.ini",
    "ruff.toml",
    ".ruff.toml",
    ".pre-commit-config.yaml",
}

SENSITIVE_FILENAMES = {
    ".env",
    "id_rsa",
    "id_ed25519",
    "credentials",
    "secrets",
}

SECRET_VALUE_PATTERN = re.compile(
    r"""
    (["']?\b
    (?:api[_-]?key|secret|token|password|passwd|client[_-]?secret|private[_-]?key)
    \b["']?\s*[:=]\s*["']?)
    (["']?[^"'\r\n,;]+)
    """,
    re.IGNORECASE | re.MULTILINE | re.VERBOSE,
)
CREDENTIAL_URL_PATTERN = re.compile(
    r"https?://[^\s/:@]+:[^\s/@]+@",
    re.IGNORECASE,
)


def discover_source_files(source_root: Path) -> list[str]:
    supported_extensions = get_supported_extensions()
    discovered = []

    for current_root, directories, filenames in os.walk(source_root):
        directories[:] = sorted(
            directory
            for directory in directories
            if directory not in IGNORED_DIRECTORIES
        )

        for filename in filenames:
            path = Path(current_root) / filename

            if path.suffix.lower() not in supported_extensions:
                continue

            relative_path = path.relative_to(source_root).as_posix()
            discovered.append(relative_path)

            if len(discovered) > MAX_SOURCE_FILES:
                raise ValueError(
                    f"Repository exceeds the limit of "
                    f"{MAX_SOURCE_FILES} source files."
                )

    return sorted(discovered)


def _parse_file(source_root: Path, relative_path: str) -> dict:
    relative = PurePosixPath(relative_path)

    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError("Invalid source file path.")

    absolute_path = source_root.joinpath(*relative.parts).resolve()

    if not absolute_path.is_relative_to(source_root):
        raise ValueError("Source file is outside the repository.")

    if not absolute_path.is_file():
        raise FileNotFoundError(relative_path)

    if absolute_path.stat().st_size > MAX_FILE_SIZE:
        raise ValueError("Source file exceeds the 5 MB limit.")

    source = absolute_path.read_bytes()

    result = parse_source(
        file_path=relative.as_posix(),
        source=source,
    )

    result["source_code"] = source.decode(
        "utf-8",
        errors="replace",
    )

    return result


def _build_symbol_index(parsed_files: list[dict]) -> list[dict]:
    """Flatten repository symbols while preserving their file paths."""
    symbol_index = []

    for parsed_file in parsed_files:
        file_path = parsed_file["file_path"]
        stack = list(reversed(parsed_file.get("symbols", [])))

        while stack:
            symbol = stack.pop()

            symbol_index.append(
                {
                    "file_path": file_path,
                    "name": symbol["name"],
                    "qualified_name": symbol["qualified_name"],
                    "kind": symbol["kind"],
                }
            )

            stack.extend(reversed(symbol.get("children", [])))

    return symbol_index


# ---------------------------------------------------------------------
# Python module and import resolution
# ---------------------------------------------------------------------


def _module_paths(
    module: str,
    current_path: str,
    level: int = 0,
) -> set[str]:
    """Generate possible repository paths for a Python module."""
    current_directory = PurePosixPath(current_path).parent

    if level:
        parts = list(current_directory.parts)

        for _ in range(max(0, level - 1)):
            if parts:
                parts.pop()

        base = PurePosixPath(*parts) if parts else PurePosixPath()
        module_parts = module.split(".") if module else []
        module_path = base.joinpath(*module_parts)
    else:
        module_path = (
            PurePosixPath(*module.split("."))
            if module
            else PurePosixPath()
        )

    paths = set()

    if str(module_path) not in {"", "."}:
        paths.add(f"{module_path.as_posix()}.py")
        paths.add(f"{module_path.as_posix()}/__init__.py")

    return paths


def _find_module_file(
    module: str,
    current_path: str,
    symbol_index: list[dict],
    level: int = 0,
) -> str | None:
    """Find a unique repository file corresponding to a Python module."""
    possible_paths = _module_paths(
        module,
        current_path,
        level,
    )

    matching_paths = {
        symbol["file_path"]
        for symbol in symbol_index
        if any(
            symbol["file_path"].replace("\\", "/").endswith(
                f"/{path}"
            )
            or symbol["file_path"].replace("\\", "/") == path
            for path in possible_paths
        )
    }

    if len(matching_paths) == 1:
        return next(iter(matching_paths))

    return None


def _get_python_import_aliases(
    source_code: str,
    current_path: str,
    symbol_index: list[dict],
) -> tuple[dict[str, dict], dict[str, str]]:
    """Resolve Python imported symbols and module aliases."""
    symbol_aliases = {}
    module_aliases = {}

    try:
        tree = ast.parse(source_code)
    except SyntaxError:
        return symbol_aliases, module_aliases

    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            module_file = _find_module_file(
                node.module or "",
                current_path,
                symbol_index,
                node.level,
            )

            if module_file is None:
                continue

            for imported in node.names:
                if imported.name == "*":
                    continue

                local_name = imported.asname or imported.name

                candidates = [
                    symbol
                    for symbol in symbol_index
                    if (
                        symbol["file_path"] == module_file
                        and symbol["name"] == imported.name
                    )
                ]

                if len(candidates) == 1:
                    symbol_aliases[local_name] = candidates[0]

        elif isinstance(node, ast.Import):
            for imported in node.names:
                module_file = _find_module_file(
                    imported.name,
                    current_path,
                    symbol_index,
                )

                if module_file is None:
                    continue

                local_name = (
                    imported.asname
                    or imported.name.split(".", maxsplit=1)[0]
                )

                module_aliases[local_name] = module_file

    return symbol_aliases, module_aliases


def _resolve_python_constructor(
    target_name: str,
    symbol_aliases: dict[str, dict],
    module_aliases: dict[str, str],
    symbol_index: list[dict],
    current_path: str,
) -> dict | None:
    """Resolve direct, aliased and module-qualified Python constructors."""
    imported_symbol = symbol_aliases.get(target_name)

    if imported_symbol and imported_symbol["kind"] == "class":
        return imported_symbol

    if "." in target_name:
        module_alias, imported_name = target_name.split(".", 1)
        module_file = module_aliases.get(module_alias)

        if module_file:
            candidates = [
                symbol
                for symbol in symbol_index
                if (
                    symbol["file_path"] == module_file
                    and symbol["name"] == imported_name
                    and symbol["kind"] == "class"
                )
            ]

            if len(candidates) == 1:
                return candidates[0]

    candidates = [
        symbol
        for symbol in symbol_index
        if (
            symbol["file_path"] == current_path
            and symbol["name"] == target_name
            and symbol["kind"] == "class"
        )
    ]

    return candidates[0] if len(candidates) == 1 else None


def _get_python_scope(node: ast.AST, parents: dict) -> str | None:
    """Get the enclosing Python class/function qualified scope."""
    scope_parts = []
    current = parents.get(node)

    while current is not None:
        if isinstance(
            current,
            (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef),
        ):
            scope_parts.append(current.name)

        current = parents.get(current)

    if not scope_parts:
        return None

    return ".".join(reversed(scope_parts))


def _get_python_variable_types(
    source_code: str,
    current_path: str,
    symbol_index: list[dict],
    symbol_aliases: dict[str, dict],
    module_aliases: dict[str, str],
) -> dict[tuple[str | None, str], dict]:
    """Infer variable types from Python constructor assignments."""
    variable_types = {}

    try:
        tree = ast.parse(source_code)
    except SyntaxError:
        return variable_types

    parents = {
        child: parent
        for parent in ast.walk(tree)
        for child in ast.iter_child_nodes(parent)
    }

    for node in ast.walk(tree):
        if not isinstance(node, (ast.Assign, ast.AnnAssign)):
            continue

        value = node.value

        if not isinstance(value, ast.Call):
            continue

        if isinstance(value.func, ast.Name):
            target_name = value.func.id

        elif isinstance(value.func, ast.Attribute):
            parts = []
            current = value.func

            while isinstance(current, ast.Attribute):
                parts.append(current.attr)
                current = current.value

            if not isinstance(current, ast.Name):
                continue

            parts.append(current.id)
            target_name = ".".join(reversed(parts))

        else:
            continue

        class_symbol = _resolve_python_constructor(
            target_name=target_name,
            symbol_aliases=symbol_aliases,
            module_aliases=module_aliases,
            symbol_index=symbol_index,
            current_path=current_path,
        )

        if class_symbol is None:
            continue

        targets = (
            node.targets
            if isinstance(node, ast.Assign)
            else [node.target]
        )

        scope = _get_python_scope(node, parents)

        for target in targets:
            if isinstance(target, ast.Name):
                variable_types[(scope, target.id)] = class_symbol

    return variable_types


# ---------------------------------------------------------------------
# Python inheritance and method resolution
# ---------------------------------------------------------------------


def _build_python_inheritance_map(
    parsed_files: list[dict],
    symbol_index: list[dict],
) -> dict[tuple[str, str], list[dict]]:
    """Build inheritance relationships using file-qualified class identities."""
    inheritance_map = {}

    for parsed_file in parsed_files:
        current_path = parsed_file["file_path"]
        source_code = parsed_file.get("source_code", "")

        symbol_aliases, module_aliases = _get_python_import_aliases(
            source_code,
            current_path,
            symbol_index,
        )

        for reference in parsed_file.get("references", []):
            if reference.get("reference_kind") != "inheritance":
                continue

            source_name = reference.get("source_symbol")
            target_name = reference.get("target_name")

            if not source_name or not target_name:
                continue

            source_classes = [
                symbol
                for symbol in symbol_index
                if (
                    symbol["file_path"] == current_path
                    and symbol["qualified_name"] == source_name
                    and symbol["kind"] == "class"
                )
            ]

            if len(source_classes) != 1:
                continue

            base_class = _resolve_python_constructor(
                target_name=target_name,
                symbol_aliases=symbol_aliases,
                module_aliases=module_aliases,
                symbol_index=symbol_index,
                current_path=current_path,
            )

            if base_class is None:
                candidates = [
                    symbol
                    for symbol in symbol_index
                    if (
                        symbol["kind"] == "class"
                        and (
                            symbol["qualified_name"] == target_name
                            or symbol["name"] == target_name
                        )
                    )
                ]

                local_candidates = [
                    symbol
                    for symbol in candidates
                    if symbol["file_path"] == current_path
                ]

                if local_candidates:
                    candidates = local_candidates

                if len(candidates) == 1:
                    base_class = candidates[0]

            if base_class is None:
                continue

            source_class = source_classes[0]
            identity = (
                source_class["file_path"],
                source_class["qualified_name"],
            )

            inheritance_map.setdefault(identity, []).append(
                base_class
            )

    return inheritance_map


def _find_inherited_methods(
    class_symbol: dict,
    method_name: str,
    symbol_index: list[dict],
    inheritance_map: dict[tuple[str, str], list[dict]],
    visited: set[tuple[str, str]] | None = None,
) -> list[dict]:
    """Find methods through the class hierarchy without name collisions."""
    if visited is None:
        visited = set()

    identity = (
        class_symbol["file_path"],
        class_symbol["qualified_name"],
    )

    if identity in visited:
        return []

    visited.add(identity)

    prefix = f"{class_symbol['qualified_name']}."

    methods = [
        symbol
        for symbol in symbol_index
        if (
            symbol["file_path"] == class_symbol["file_path"]
            and symbol["kind"] == "method"
            and symbol["name"] == method_name
            and symbol["qualified_name"].startswith(prefix)
        )
    ]

    if methods:
        return methods

    for base_class in inheritance_map.get(identity, []):
        inherited = _find_inherited_methods(
            class_symbol=base_class,
            method_name=method_name,
            symbol_index=symbol_index,
            inheritance_map=inheritance_map,
            visited=visited,
        )

        if inherited:
            return inherited

    return []


def _resolve_python_method(
    target_name: str,
    source_symbol: str | None,
    variable_types: dict[tuple[str | None, str], dict],
    symbol_index: list[dict],
    inheritance_map: dict[tuple[str, str], list[dict]],
) -> list[dict]:
    """Resolve Python instance methods using inferred types and inheritance."""
    if "." not in target_name:
        return []

    receiver, method_name = target_name.rsplit(".", 1)

    if not receiver or not method_name:
        return []

    class_symbol = None

    # Resolve self.method() and cls.method() from the enclosing class.
    if receiver in {"self", "cls"} and source_symbol:
        source_parts = source_symbol.split(".")

        for end in range(len(source_parts) - 1, 0, -1):
            possible_class_name = ".".join(source_parts[:end])

            candidates = [
                symbol
                for symbol in symbol_index
                if (
                    symbol["kind"] == "class"
                    and symbol["qualified_name"] == possible_class_name
                )
            ]

            if len(candidates) == 1:
                class_symbol = candidates[0]
                break

    # Resolve instance_variable.method() using inferred variable types.
    if class_symbol is None:
        scopes = []

        if source_symbol:
            parts = source_symbol.split(".")

            for end in range(len(parts), -1, -1):
                scope = ".".join(parts[:end]) or None

                if scope not in scopes:
                    scopes.append(scope)

        scopes.append(None)

        for scope in scopes:
            class_symbol = variable_types.get((scope, receiver))

            if class_symbol is not None:
                break

    if class_symbol is None:
        return []

    return _find_inherited_methods(
        class_symbol=class_symbol,
        method_name=method_name,
        symbol_index=symbol_index,
        inheritance_map=inheritance_map,
    )


# ---------------------------------------------------------------------
# Cross-file and cross-language import resolution
# ---------------------------------------------------------------------


def _extract_import_bindings(
    source_code: str,
    language: str,
) -> dict[str, dict[str, str]]:
    """
    Extract common import aliases from supported language syntaxes.

    Each binding contains:
        module: imported module or path
        imported: imported symbol, '*' or 'default'
    """
    bindings = {}
    language = language.lower()

    def add_binding(
        alias: str,
        module: str,
        imported: str,
    ) -> None:
        if alias and module:
            bindings[alias] = {
                "module": module.strip().strip("'\""),
                "imported": imported,
            }

    if language in {"javascript", "typescript", "tsx", "jsx"}:
        patterns = [
            (
                r"""import\s+([A-Za-z_$][\w$]*)\s+from\s+['"]([^'"]+)['"]""",
                "default",
            ),
            (
                r"""import\s+\*\s+as\s+([A-Za-z_$][\w$]*)\s+from\s+['"]([^'"]+)['"]""",
                "*",
            ),
        ]

        for pattern, imported in patterns:
            for match in re.finditer(pattern, source_code):
                add_binding(
                    match.group(1),
                    match.group(2),
                    imported,
                )

        named_import_pattern = (
            r"""import\s*\{([^}]+)\}\s*from\s*['"]([^'"]+)['"]"""
        )

        for match in re.finditer(named_import_pattern, source_code):
            module = match.group(2)

            for item in match.group(1).split(","):
                item = item.strip()

                if not item:
                    continue

                parts = re.split(r"\s+as\s+", item)
                imported = parts[0].strip()
                alias = parts[-1].strip()

                add_binding(alias, module, imported)

        require_pattern = (
            r"""(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*="""
            r"""\s*require\(\s*['"]([^'"]+)['"]\s*\)"""
        )

        for match in re.finditer(require_pattern, source_code):
            add_binding(match.group(1), match.group(2), "*")

    elif language == "java":
        pattern = r"""import\s+(?:static\s+)?([\w.]+)\s*;"""

        for match in re.finditer(pattern, source_code):
            imported_path = match.group(1)
            imported_name = imported_path.rsplit(".", 1)[-1]
            module = imported_path.rsplit(".", 1)[0]

            add_binding(
                imported_name,
                module,
                imported_name,
            )

    elif language in {"csharp", "c_sharp"}:
        alias_pattern = r"""using\s+(\w+)\s*=\s*([\w.]+)\s*;"""

        for match in re.finditer(alias_pattern, source_code):
            full_name = match.group(2)
            add_binding(
                match.group(1),
                full_name.rsplit(".", 1)[0],
                full_name.rsplit(".", 1)[-1],
            )

        namespace_pattern = r"""using\s+([\w.]+)\s*;"""

        for match in re.finditer(namespace_pattern, source_code):
            namespace = match.group(1)

            add_binding(
                namespace.rsplit(".", 1)[-1],
                namespace,
                "*",
            )

    elif language == "go":
        pattern = (
            r"""(?:(\w+)\s+)?["]([^"]+)["]"""
        )

        for match in re.finditer(pattern, source_code):
            module = match.group(2)
            alias = match.group(1) or module.rstrip("/").rsplit("/", 1)[-1]

            if alias != "_":
                add_binding(alias, module, "*")

    elif language == "rust":
        pattern = r"""use\s+([\w:]+)(?:\s+as\s+(\w+))?\s*;"""

        for match in re.finditer(pattern, source_code):
            full_path = match.group(1)
            alias = match.group(2) or full_path.rsplit("::", 1)[-1]
            parts = full_path.split("::")

            add_binding(
                alias,
                "::".join(parts[:-1]),
                parts[-1],
            )

    elif language in {"c", "cpp", "c++"}:
        pattern = r"""#\s*include\s*[<"]([^>"]+)[>"]"""

        for match in re.finditer(pattern, source_code):
            module = match.group(1)
            alias = PurePosixPath(module).stem

            add_binding(alias, module, "*")

    return bindings


def _normalise_module_path(value: str) -> str:
    """Normalize common module paths into repository-style paths."""
    value = value.replace("\\", "/").replace("::", "/")
    value = value.strip().strip("'\"")
    value = value.removeprefix("./").removeprefix("/")
    value = value.removesuffix(".py")

    if "." in value and "/" not in value:
        value = value.replace(".", "/")

    return value.rstrip("/")


def _module_matches_file(
    module: str,
    file_path: str,
    current_path: str,
) -> bool:
    """Check whether an imported module points to a repository file."""
    module_path = _normalise_module_path(module)

    if not module_path:
        return False

    candidate = file_path.replace("\\", "/")
    candidate_without_extension = str(
        PurePosixPath(candidate).with_suffix("")
    )

    candidate_without_index = candidate_without_extension

    for suffix in ("/index", "/__init__"):
        candidate_without_index = candidate_without_index.removesuffix(suffix)

    candidate_parent = (
        candidate.rsplit("/", 1)[0]
        if "/" in candidate
        else ""
    )

    candidates = {
        candidate_without_extension,
        candidate_without_index,
        candidate_parent,
    }

    current_directory = str(PurePosixPath(current_path).parent)

    if module.startswith(("./", "../")):
        relative_candidate = str(
            PurePosixPath(current_directory) / module
        )
        relative_candidate = str(
            PurePosixPath(relative_candidate)
        )

        candidates.add(
            _normalise_module_path(relative_candidate)
        )

    normalized_candidates = {
        _normalise_module_path(candidate_path)
        for candidate_path in candidates
        if candidate_path
    }

    return any(
        candidate_path == module_path
        or candidate_path.endswith("/" + module_path)
        for candidate_path in normalized_candidates
    )


def _resolve_imported_reference(
    target_name: str,
    current_path: str,
    import_bindings: dict[str, dict[str, str]],
    symbol_index: list[dict],
    reference_kind: str | None = None,
) -> list[dict]:
    """Resolve a reference through an imported module or symbol alias."""
    target_parts = target_name.split(".", 1)
    alias = target_parts[0]
    member = target_parts[1] if len(target_parts) > 1 else None

    binding = import_bindings.get(alias)

    if binding is None:
        return []

    module = binding["module"]
    imported = binding["imported"]

    if member:
        target_leaf = member.rsplit(".", 1)[-1]
        expected_name = target_leaf
    elif imported == "default" or imported == "*":
        expected_name = None
    else:
        expected_name = imported

    candidates = [
        symbol
        for symbol in symbol_index
        if (
            symbol["file_path"] != current_path
            and _module_matches_file(
                module,
                symbol["file_path"],
                current_path,
            )
            and (
                expected_name is None
                or symbol["name"] == expected_name
                or symbol["qualified_name"].endswith(
                    f".{expected_name}"
                )
            )
        )
    ]

    if reference_kind in {"constructor", "inheritance"}:
        candidates = [
            symbol
            for symbol in candidates
            if symbol["kind"] == "class"
        ]

    return candidates


def _resolve_cross_file_reference(
    reference: dict,
    current_path: str,
    symbol_index: list[dict],
    import_bindings: dict[str, dict[str, str]],
) -> list[dict]:
    """Resolve non-Python references using imported module information."""
    target_name = reference.get("target_name", "")
    reference_kind = reference.get("reference_kind")

    if not target_name:
        return []

    imported_candidates = _resolve_imported_reference(
        target_name=target_name,
        current_path=current_path,
        import_bindings=import_bindings,
        symbol_index=symbol_index,
        reference_kind=reference_kind,
    )

    if imported_candidates:
        return imported_candidates

    target_leaf = target_name.rsplit(".", 1)[-1]

    candidates = [
        symbol
        for symbol in symbol_index
        if (
            symbol["qualified_name"] == target_name
            or symbol["name"] == target_name
            or symbol["qualified_name"].endswith(
                f".{target_name}"
            )
            or (
                "." in target_name
                and symbol["name"] == target_leaf
            )
        )
    ]

    if reference_kind in {"constructor", "inheritance"}:
        candidates = [
            symbol
            for symbol in candidates
            if symbol["kind"] == "class"
        ]

    local_candidates = [
        symbol
        for symbol in candidates
        if symbol["file_path"] == current_path
    ]

    if local_candidates:
        return local_candidates

    # Do not guess when multiple files define the same symbol.
    if len(candidates) == 1:
        return candidates

    return candidates


# ---------------------------------------------------------------------
# Repository-wide symbol reference resolution
# ---------------------------------------------------------------------


def _resolve_symbol_references(parsed_files: list[dict]) -> None:
    """Resolve references using Python semantics and cross-file imports."""
    symbol_index = _build_symbol_index(parsed_files)

    inheritance_map = _build_python_inheritance_map(
        parsed_files,
        symbol_index,
    )

    for parsed_file in parsed_files:
        current_path = parsed_file["file_path"]
        source_code = parsed_file.get("source_code", "")
        language = parsed_file.get("language", "").lower()

        symbol_aliases = {}
        module_aliases = {}
        variable_types = {}

        if language == "python" and source_code:
            symbol_aliases, module_aliases = (
                _get_python_import_aliases(
                    source_code,
                    current_path,
                    symbol_index,
                )
            )

            variable_types = _get_python_variable_types(
                source_code=source_code,
                current_path=current_path,
                symbol_index=symbol_index,
                symbol_aliases=symbol_aliases,
                module_aliases=module_aliases,
            )

        import_bindings = _extract_import_bindings(
            source_code,
            language,
        )

        for reference in parsed_file.get("references", []):
            target_name = reference.get("target_name", "")
            reference_kind = reference.get("reference_kind")

            reference["resolution_status"] = "unresolved"
            reference["target_symbol"] = None
            reference["target_file_path"] = None

            candidates = []

            # Python: imported symbol aliases.
            if language == "python":
                imported_symbol = symbol_aliases.get(target_name)

                if imported_symbol is not None:
                    candidates = [imported_symbol]

                # Python: direct, aliased and module-qualified constructors.
                if not candidates:
                    constructor_target = _resolve_python_constructor(
                        target_name=target_name,
                        symbol_aliases=symbol_aliases,
                        module_aliases=module_aliases,
                        symbol_index=symbol_index,
                        current_path=current_path,
                    )

                    if constructor_target is not None:
                        candidates = [constructor_target]

                # Python: instance methods, self methods and inherited methods.
                if not candidates:
                    candidates = _resolve_python_method(
                        target_name=target_name,
                        source_symbol=reference.get("source_symbol"),
                        variable_types=variable_types,
                        symbol_index=symbol_index,
                        inheritance_map=inheritance_map,
                    )

                # Python: module_alias.Symbol references.
                if not candidates and "." in target_name:
                    module_alias, imported_name = target_name.split(
                        ".", 1
                    )
                    module_file = module_aliases.get(module_alias)

                    if module_file:
                        candidates = [
                            symbol
                            for symbol in symbol_index
                            if (
                                symbol["file_path"] == module_file
                                and (
                                    symbol["name"] == imported_name
                                    or symbol["qualified_name"].endswith(
                                        f".{imported_name}"
                                    )
                                )
                            )
                        ]

            # Other languages: resolve imported aliases and modules.
            else:
                candidates = _resolve_cross_file_reference(
                    reference=reference,
                    current_path=current_path,
                    symbol_index=symbol_index,
                    import_bindings=import_bindings,
                )

            # General fallback for unresolved references.
            if not candidates:
                target_leaf = target_name.rsplit(".", 1)[-1]

                candidates = [
                    symbol
                    for symbol in symbol_index
                    if (
                        symbol["qualified_name"] == target_name
                        or symbol["name"] == target_name
                        or symbol["qualified_name"].endswith(
                            f".{target_name}"
                        )
                        or (
                            "." in target_name
                            and symbol["name"] == target_leaf
                        )
                    )
                ]

            # Prefer local definitions only when the reference has not
            # already been resolved through an explicit imported alias.
            explicit_import = (
                target_name in symbol_aliases
                or target_name.split(".", 1)[0] in module_aliases
                or target_name.split(".", 1)[0] in import_bindings
            )

            if not explicit_import:
                local_candidates = [
                    symbol
                    for symbol in candidates
                    if symbol["file_path"] == current_path
                ]

                if local_candidates:
                    candidates = local_candidates

            # Avoid resolving a constructor or inheritance reference
            # to a function or method with the same name.
            if reference_kind in {"constructor", "inheritance"}:
                candidates = [
                    symbol
                    for symbol in candidates
                    if symbol["kind"] == "class"
                ]

            if len(candidates) == 1:
                target = candidates[0]

                reference["resolution_status"] = "resolved"
                reference["target_symbol"] = target["qualified_name"]
                reference["target_file_path"] = target["file_path"]

                if (
                    reference_kind == "call"
                    and target["kind"] == "class"
                ):
                    reference["reference_kind"] = "constructor"

            elif len(candidates) > 1:
                reference["resolution_status"] = "ambiguous"

            else:
                reference["resolution_status"] = "unresolved"


# ---------------------------------------------------------------------
# Repository indexing
# ---------------------------------------------------------------------


def _is_sensitive_repository_path(relative_path: str) -> bool:
    path = PurePosixPath(relative_path)
    name = path.name.lower()
    return (
        name in SENSITIVE_FILENAMES
        or name.startswith(".env.")
        or path.suffix.lower() in {
            ".pem", ".key", ".p12", ".pfx", ".crt", ".cer",
        }
        or any(part.lower() in {"secrets", "private_uploads"} for part in path.parts)
    )


def collect_repository_metadata(source_root: Path) -> dict:
    """Collect a bounded file inventory and safe project-manifest evidence."""

    file_paths = []
    manifest_files = []
    total_manifest_bytes = 0
    truncated = False

    for current_root, directories, filenames in os.walk(source_root):
        directories[:] = sorted(
            directory
            for directory in directories
            if directory not in IGNORED_DIRECTORIES
            and directory not in {".forgegraph", "private_uploads", "secrets"}
        )

        for filename in sorted(filenames):
            path = Path(current_root) / filename
            if path.is_symlink() or not path.is_file():
                continue

            relative_path = path.relative_to(source_root).as_posix()
            if _is_sensitive_repository_path(relative_path):
                continue

            if len(file_paths) < MAX_REPOSITORY_FILES:
                file_paths.append(relative_path)
            else:
                truncated = True
                continue

            if path.name.lower() not in METADATA_FILENAMES:
                continue

            try:
                size = path.stat().st_size
                if (
                    size <= 0
                    or size > MAX_METADATA_FILE_SIZE
                    or total_manifest_bytes + size > MAX_METADATA_TOTAL_BYTES
                ):
                    continue

                content = path.read_text(
                    encoding="utf-8",
                    errors="replace",
                )
                content = SECRET_VALUE_PATTERN.sub(r"\1[REDACTED]", content)
                content = CREDENTIAL_URL_PATTERN.sub(
                    "https://[REDACTED]@",
                    content,
                )
                encoded_size = len(content.encode("utf-8"))
                if total_manifest_bytes + encoded_size > MAX_METADATA_TOTAL_BYTES:
                    continue

                manifest_files.append(
                    {
                        "file_path": relative_path,
                        "content": content,
                        "content_truncated": False,
                    }
                )
                total_manifest_bytes += encoded_size
            except OSError:
                continue

    return {
        "file_paths": file_paths,
        "file_count": len(file_paths),
        "file_paths_truncated": truncated,
        "manifest_files": manifest_files,
        "manifest_count": len(manifest_files),
        "manifest_content_bytes": total_manifest_bytes,
    }


async def index_repository(
    source_root: str,
    changed_paths: list[str] | None = None,
    previous_parsed_files: list[dict] | None = None,
    max_concurrency: int = 4,
) -> dict:
    root = Path(source_root).resolve()

    if not root.is_dir():
        raise ValueError("Source root must be an existing directory.")

    if max_concurrency < 1:
        raise ValueError("max_concurrency must be at least 1.")

    source_files = discover_source_files(root)
    repository_metadata = await asyncio.to_thread(
        collect_repository_metadata,
        root,
    )

    normalized_changed_paths = (
        {
            PurePosixPath(path.replace("\\", "/")).as_posix()
            for path in changed_paths
        }
        if changed_paths is not None
        else None
    )

    previous_files = {
        file["file_path"]: file
        for file in (previous_parsed_files or [])
    }

    files_to_parse = [
        file_path
        for file_path in source_files
        if (
            normalized_changed_paths is None
            or file_path in normalized_changed_paths
            or file_path not in previous_files
        )
    ]

    semaphore = asyncio.Semaphore(max_concurrency)

    async def parse_with_limit(file_path: str):
        async with semaphore:
            return await asyncio.to_thread(
                _parse_file,
                root,
                file_path,
            )

    results = await asyncio.gather(
        *(parse_with_limit(file_path) for file_path in files_to_parse),
        return_exceptions=True,
    )

    parsed_changed_files = {}
    failed_files = []

    for file_path, result in zip(
        files_to_parse,
        results,
        strict=True,
    ):
        if isinstance(result, Exception):
            failed_files.append(
                {
                    "file_path": file_path,
                    "error": str(result),
                }
            )
            continue

        parsed_changed_files[file_path] = result

    parsed_files = []

    for file_path in source_files:
        parsed_file = parsed_changed_files.get(file_path)

        if parsed_file is None:
            parsed_file = previous_files.get(file_path)

        if parsed_file is not None:
            parsed_files.append(parsed_file)

    # Resolve against the complete repository, including unchanged files.
    _resolve_symbol_references(parsed_files)

    dependency_graph = analyze_dependencies(
        parsed_files=parsed_files,
        source_root=str(root),
    )

    impact_analysis = None

    if normalized_changed_paths:
        impact_analysis = analyze_impact(
            graph=dependency_graph,
            changed_files=sorted(normalized_changed_paths),
        )

    return {
        "status": "partial" if failed_files else "completed",
        "summary": {
            "discovered_files": len(source_files),
            "parsed_files": len(parsed_changed_files),
            "reused_files": sum(
                file["file_path"] not in parsed_changed_files
                for file in parsed_files
            ),
            "changed_files": len(parsed_changed_files),
            "failed_files": len(failed_files),
            "symbols": sum(
                file.get(
                    "symbol_count",
                    len(file.get("symbols", [])),
                )
                for file in parsed_files
            ),
            "dependencies": len(
                dependency_graph.get("edges", [])
            ),
            "unresolved_imports": len(
                dependency_graph.get("unresolved_imports", [])
            ),
            "symbol_references": sum(
                len(file.get("references", []))
                for file in parsed_files
            ),
            "resolved_symbol_references": sum(
                reference.get("resolution_status") == "resolved"
                for file in parsed_files
                for reference in file.get("references", [])
            ),
        },
        "parsed_files": parsed_files,
        "changed_parsed_files": list(parsed_changed_files.values()),
        "failed_files": failed_files,
        "dependency_graph": dependency_graph,
        "impact_analysis": impact_analysis,
        "repository_metadata": repository_metadata,
    }
