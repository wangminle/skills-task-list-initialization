"""Best-effort function extraction and semantic-text comparison for non-Python files.

Python is counted exactly through :mod:`_buildacc.pyfuncs`.  Other languages
use a documented regex + block-slicing fallback:
* ``semantic_key`` strips line/block comments and collapses whitespace so
  formatting/comment-only edits are excluded.
* ``move_key`` also blanks the declared function name so pure renames/moves
  pair and get excluded.
* :func:`config_semantic_equal` compares JSON (and TOML when ``tomllib`` is
  available) structurally so formatting-only config edits do not score.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from .pyfuncs import FunctionSpan, normalize_block

try:
    import tomllib  # type: ignore[import-not-found]
except ImportError:  # Python < 3.11
    tomllib = None  # type: ignore[assignment]

__all__ = [
    "DEFAULT_BLOCK_STYLES",
    "DEFAULT_PATTERNS",
    "config_semantic_equal",
    "extract_regex_functions",
]

DEFAULT_PATTERNS: dict[str, str] = {
    ".js": (
        r"(?:^|\n)\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s+"
        r"([A-Za-z_$][\w$]*)"
        r"|(?:^|\n)\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)"
        r"\s*=\s*(?:async\s*)?\("
    ),
    ".jsx": (
        r"(?:^|\n)\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s+"
        r"([A-Za-z_$][\w$]*)"
        r"|(?:^|\n)\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)"
        r"\s*=\s*(?:async\s*)?\("
    ),
    ".mjs": (
        r"(?:^|\n)\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s+"
        r"([A-Za-z_$][\w$]*)"
        r"|(?:^|\n)\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)"
        r"\s*=\s*(?:async\s*)?\("
    ),
    ".cjs": (
        r"(?:^|\n)\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s+"
        r"([A-Za-z_$][\w$]*)"
        r"|(?:^|\n)\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)"
        r"\s*=\s*(?:async\s*)?\("
    ),
    ".ts": (
        r"(?:^|\n)\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s+"
        r"([A-Za-z_$][\w$]*)"
        r"|(?:^|\n)\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)"
        r"\s*=\s*(?:async\s*)?\("
    ),
    ".tsx": (
        r"(?:^|\n)\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s+"
        r"([A-Za-z_$][\w$]*)"
        r"|(?:^|\n)\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)"
        r"\s*=\s*(?:async\s*)?\("
    ),
    ".go": r"(?m)^\s*func\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)",
    ".rs": r"(?m)^\s*(?:pub\s+)?(?:async\s+)?fn\s+([A-Za-z_]\w*)",
    ".java": (
        r"(?m)^\s*(?:(?:public|private|protected|static|final|synchronized|"
        r"abstract|native)\s+)+[\w<>\[\],\s?]+\s+([A-Za-z_]\w*)\s*\("
    ),
    ".kt": r"(?m)^\s*(?:fun)\s+([A-Za-z_]\w*)",
    ".cs": (
        r"(?m)^\s*(?:(?:public|private|protected|internal|static|async|"
        r"virtual|override|sealed)\s+)+[\w<>\[\],\s?]+\s+([A-Za-z_]\w*)\s*\("
    ),
    ".rb": r"(?m)^\s*def\s+([A-Za-z_]\w*[!?]?)",
    ".php": r"(?m)^\s*(?:public\s+|private\s+|protected\s+|static\s+)*"
    r"function\s+([A-Za-z_]\w*)",
}

DEFAULT_BLOCK_STYLES: dict[str, str] = {
    ".js": "brace",
    ".jsx": "brace",
    ".mjs": "brace",
    ".cjs": "brace",
    ".ts": "brace",
    ".tsx": "brace",
    ".go": "brace",
    ".rs": "brace",
    ".java": "brace",
    ".kt": "brace",
    ".cs": "brace",
    ".rb": "indent",
    ".php": "brace",
}


@dataclass(frozen=True)
class _Block:
    start: int
    end: int


def _strip_c_comments(text: str) -> str:
    """Strip ``//`` and ``/* ... */`` comments outside string literals."""
    out: list[str] = []
    i = 0
    n = len(text)
    in_string: str | None = None
    in_block = False
    while i < n:
        ch = text[i]
        if in_block:
            if text.startswith("*/", i):
                in_block = False
                i += 2
            else:
                if ch == "\n":
                    out.append(ch)
                i += 1
            continue
        if in_string is not None:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if ch == in_string:
                in_string = None
            i += 1
            continue
        if text.startswith("//", i):
            nl = text.find("\n", i)
            if nl == -1:
                break
            out.append("\n")
            i = nl + 1
            continue
        if text.startswith("/*", i):
            in_block = True
            out.append(" ")
            i += 2
            continue
        if ch in {'"', "'", "`"}:
            in_string = ch
        out.append(ch)
        i += 1
    return "".join(out)


def _strip_hash_comments(text: str) -> str:
    return re.sub(
        r"""("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')|#[^\n]*""",
        lambda match: match.group(1) or "",
        text,
    )


def _token_key(text: str, line_sensitive: bool) -> str:
    tokens = []
    end = 0
    restricted = {"return", "throw", "break", "continue", "yield", "async"}
    for match in re.finditer(
        r""""(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`|[\w$]+|\+\+|--|=>|[^\s]""",
        text,
    ):
        token = match.group()
        if (
            line_sensitive
            and tokens
            and "\n" in text[end : match.start()]
            and (
                (tokens[-1] in restricted and token not in {";", "}"})
                or token in {"++", "--", "=>"}
            )
        ):
            tokens.append("\n")
        tokens.append(token)
        end = match.end()
    return json.dumps(tokens, ensure_ascii=False)


def _brace_end(lines: list[str], start_index: int) -> int:
    """Index (0-based, inclusive) of the line closing the first brace block."""
    depth = 0
    seen_open = False
    in_block_comment = False
    for index in range(start_index, len(lines)):
        line = lines[index]
        i = 0
        in_string: str | None = None
        while i < len(line):
            char = line[i]
            if in_block_comment:
                if line.startswith("*/", i):
                    in_block_comment = False
                    i += 2
                    continue
                i += 1
                continue
            if in_string is not None:
                if char == "\\":
                    i += 2
                    continue
                if char == in_string:
                    in_string = None
                i += 1
                continue
            if line.startswith("//", i):
                break
            if line.startswith("/*", i):
                in_block_comment = True
                i += 2
                continue
            if char in {'"', "'", "`"}:
                in_string = char
            elif char == "{":
                depth += 1
                seen_open = True
            elif char == "}":
                depth -= 1
                if seen_open and depth <= 0:
                    return index
            i += 1
    return len(lines) - 1


def _indent_end(lines: list[str], start_index: int) -> int:
    base = len(lines[start_index]) - len(lines[start_index].lstrip())
    end = start_index
    for index in range(start_index + 1, len(lines)):
        line = lines[index]
        if not line.strip():
            end = index
            continue
        indent = len(line) - len(line.lstrip())
        if indent <= base:
            break
        end = index
    return end


def _slice_block(lines: list[str], start_index: int, style: str) -> _Block:
    if style == "line":
        return _Block(start_index, start_index)
    if style == "indent":
        return _Block(start_index, _indent_end(lines, start_index))
    return _Block(start_index, _brace_end(lines, start_index))


def extract_regex_functions(
    source: str,
    pattern: str,
    *,
    block_style: str = "brace",
    line_sensitive: bool = False,
) -> dict[str, FunctionSpan]:
    """Extract named blocks with a regular expression."""
    lines = source.splitlines()
    out: dict[str, FunctionSpan] = {}
    for match in re.finditer(pattern, source, re.MULTILINE):
        group = next(
            (index for index, value in enumerate(match.groups(), start=1) if value),
            None,
        )
        if group is None:
            continue
        name = match.group(group)
        if name in out:
            continue
        name_offset = match.start(group)
        start = source.count("\n", 0, name_offset) + 1
        block = _slice_block(lines, start - 1, block_style)
        text = "\n".join(lines[block.start : block.end + 1])
        clean = _strip_hash_comments if block_style == "indent" else _strip_c_comments
        column = name_offset - source.rfind("\n", 0, name_offset) - 1
        sem_key = _token_key(clean(text), line_sensitive)
        move_key = _token_key(
            clean(text[:column] + " " + text[column + len(name) :]), line_sensitive
        )
        out[name] = FunctionSpan(
            qualname=name,
            start=block.start + 1,
            end=block.end + 1,
            text=normalize_block(text),
            semantic_key=sem_key,
            body_key=move_key,
            move_key=move_key,
            raw_semantic_key=sem_key,
        )
    return out


def config_semantic_equal(
    path: str, old_text: str | None, new_text: str | None
) -> bool:
    """True when two config texts represent the exact same configuration."""
    if old_text is None or new_text is None:
        return False
    suffix = Path(path).suffix.lower()
    if suffix == ".json":
        try:
            return _typed_equal(json.loads(old_text), json.loads(new_text))
        except (ValueError, RecursionError):
            return old_text == new_text
    if suffix == ".toml" and tomllib is not None:
        try:
            return _typed_equal(tomllib.loads(old_text), tomllib.loads(new_text))
        except (ValueError, RecursionError):
            return old_text == new_text
    if suffix in {".yaml", ".yml"}:
        try:
            import yaml
        except ImportError:
            return old_text == new_text
        try:
            return _typed_equal(
                list(yaml.safe_load_all(old_text)), list(yaml.safe_load_all(new_text))
            )
        except (yaml.YAMLError, ValueError, OverflowError, RecursionError):
            return old_text == new_text
    return old_text.replace("\r\n", "\n").rstrip("\n") == new_text.replace(
        "\r\n", "\n"
    ).rstrip("\n")


def _typed_equal(old, new) -> bool:
    if type(old) is not type(new):
        return False
    if isinstance(old, dict):
        old_keys = {(type(key), key) for key in old}
        new_keys = {(type(key), key) for key in new}
        return old_keys == new_keys and all(
            _typed_equal(old[key], new[key]) for key in old
        )
    if isinstance(old, (list, tuple)):
        return len(old) == len(new) and all(
            _typed_equal(before, after) for before, after in zip(old, new)
        )
    return old == new
