
import threading
from pathlib import PurePosixPath

import tree_sitter
from tree_sitter_language_pack import get_language

LANGUAGE_BY_EXTENSION = {
    ".py": "python",
    ".pyi": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".java": "java",
    ".c": "c",
    ".h": "c",
    ".cpp": "cpp",
    ".cc": "cpp",
    ".cxx": "cpp",
    ".hpp": "cpp",
    ".hh": "cpp",
    ".hxx": "cpp",
    ".go": "go",
    ".rs": "rust",
}

SUPPORTED_EXTENSIONS = frozenset(LANGUAGE_BY_EXTENSION)

_thread_local = threading.local()


def get_language_for_path(file_path: str) -> str | None:
    extension = PurePosixPath(file_path).suffix.lower()
    return LANGUAGE_BY_EXTENSION.get(extension)


def get_parser_for_language(language: str) -> tree_sitter.Parser:
    # Each thread maintains its own parser instances.
    parsers = getattr(_thread_local, "parsers", None)

    if parsers is None:
        parsers = {}
        _thread_local.parsers = parsers

    if language not in parsers:
        parser = tree_sitter.Parser()
        parser.language = get_language(language)
        parsers[language] = parser

    return parsers[language]


def get_parser_for_path(file_path: str) -> tree_sitter.Parser:
    language = get_language_for_path(file_path)

    if language is None:
        raise ValueError(f"Unsupported file extension: {file_path}")

    return get_parser_for_language(language)


def get_supported_extensions() -> frozenset[str]:
    return SUPPORTED_EXTENSIONS
