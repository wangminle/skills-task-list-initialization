"""Python AST extraction for DOC-041 Build accounting.

Caliber rules enforced here:

* **Semantic change only**: AST comparison excludes formatting, indentation,
  line wrapping, blank lines, and comments.
* **No nested double-counting**: when computing a function's ``semantic_key``
  and ``move_key``, nested function bodies are stubbed so editing an inner
  helper does not falsely mark the outer function as modified too.
* **Pure moves & renames excluded**: ``move_key`` blanks the function name while
  preserving decorators (for tests, ``parametrize`` decorators are excluded from
  both ``semantic_key`` and ``move_key``).  A rename that also alters a
  meaningful decorator is NOT treated as a pure rename.
* **Tests**: supports both pytest (``test_*`` functions, ``Test*`` classes) and
  ``unittest`` (subclasses of ``*TestCase`` / ``*Test`` or classes named
  ``*Test`` / ``*TestCase``).  Parameterized tests count once, and changes to
  only a ``parametrize`` decorator are NOT counted.
* **Non-test residual AST**: :func:`test_helper_key` strips test functions,
  fixtures, and ``parametrize`` decorators so we can tell with AST precision
  whether a test file has substantive helper/runner edits vs. only formatting
  or ``parametrize`` edits.
"""

from __future__ import annotations

import ast
import copy
import textwrap
from dataclasses import dataclass, replace

__all__ = [
    "FunctionParseError",
    "FunctionSpan",
    "extract_python_fixtures",
    "extract_python_functions",
    "extract_python_tests",
    "normalize_block",
    "test_helper_key",
    "unscored_module_key",
]


class FunctionParseError(ValueError):
    """Raised when a Python source file cannot be parsed."""


@dataclass(frozen=True)
class FunctionSpan:
    """A function's qualified name and comparison keys."""

    qualname: str
    start: int
    end: int
    text: str
    semantic_key: str = ""
    body_key: str = ""
    move_key: str = ""
    raw_semantic_key: str = ""
    shape_key: str = ""
    signature_key: str = ""


def normalize_block(text: str) -> str:
    """Make display text independent of indentation/line endings."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    normalized = textwrap.dedent(normalized)
    lines = [line.rstrip() for line in normalized.split("\n")]
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines)


def _span(node: ast.AST, lines: list[str]) -> tuple[int, int, str]:
    decorators = getattr(node, "decorator_list", [])
    start = min([getattr(node, "lineno", 1)] + [d.lineno for d in decorators])
    end = getattr(node, "end_lineno", None) or start
    return start, end, "\n".join(lines[start - 1 : end])


def _stub_nested_functions(node: ast.AST) -> None:
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
            child.body = [ast.Pass()]
        else:
            _stub_nested_functions(child)


def _clone_without_nested_bodies(node: ast.AST) -> ast.AST:
    clone = copy.deepcopy(node)
    if isinstance(clone, (ast.FunctionDef, ast.AsyncFunctionDef)):
        _stub_nested_functions(clone)
    return clone


def _is_parametrize(decorator: ast.AST) -> bool:
    target = decorator.func if isinstance(decorator, ast.Call) else decorator
    if isinstance(target, ast.Attribute):
        return target.attr == "parametrize"
    return isinstance(target, ast.Name) and target.id == "parametrize"


def _is_fixture(node: ast.AST) -> bool:
    for decorator in getattr(node, "decorator_list", []):
        target = decorator.func if isinstance(decorator, ast.Call) else decorator
        if isinstance(target, ast.Attribute) and target.attr == "fixture":
            return True
        if isinstance(target, ast.Name) and target.id == "fixture":
            return True
    return False


def _base_name(base: ast.expr) -> str:
    if isinstance(base, ast.Attribute):
        return base.attr
    if isinstance(base, ast.Name):
        return base.id
    return ""


def _is_test_class(node: ast.ClassDef, name_prefix: str = "test_") -> bool:
    """Recognize pytest ``Test*`` and unittest ``*TestCase``/``*Test`` classes."""
    if node.name.startswith("Test"):
        return True
    if node.name.endswith("Test") or node.name.endswith("TestCase"):
        return True
    for base in node.bases:
        bname = _base_name(base)
        if (
            bname in {"TestCase", "IsolatedAsyncioTestCase"}
            or bname.endswith("TestCase")
            or bname.endswith("Test")
        ):
            return True
    # Fallback: a class containing test_* methods with explicit TestCase-like base
    return False


def _make_span(node: ast.AST, lines: list[str], *, test_mode: bool) -> FunctionSpan:
    start, end, text = _span(node, lines)
    raw_semantic = ast.dump(
        _clone_without_nested_bodies(node), include_attributes=False
    )

    body_clone = _clone_without_nested_bodies(node)
    if isinstance(body_clone, (ast.FunctionDef, ast.AsyncFunctionDef)):
        body_clone.name = ""
        body_clone.decorator_list = []
    shape_key = ast.dump(body_clone, include_attributes=False)
    body_clone.body = []
    signature_key = ast.dump(body_clone, include_attributes=False)

    move_clone = _clone_without_nested_bodies(node)
    if isinstance(move_clone, (ast.FunctionDef, ast.AsyncFunctionDef)):
        move_clone.name = ""
        if test_mode:
            move_clone.decorator_list = [
                d for d in move_clone.decorator_list if not _is_parametrize(d)
            ]
    move_key = ast.dump(move_clone, include_attributes=False)

    if test_mode:
        sem_clone = _clone_without_nested_bodies(node)
        if isinstance(sem_clone, (ast.FunctionDef, ast.AsyncFunctionDef)):
            sem_clone.decorator_list = [
                d for d in sem_clone.decorator_list if not _is_parametrize(d)
            ]
        semantic_key = ast.dump(sem_clone, include_attributes=False)
    else:
        semantic_key = raw_semantic

    return FunctionSpan(
        qualname=getattr(node, "name", ""),
        start=start,
        end=end,
        text=normalize_block(text),
        semantic_key=semantic_key,
        body_key=move_key,
        move_key=move_key,
        raw_semantic_key=raw_semantic,
        shape_key=shape_key,
        signature_key=signature_key,
    )


def _walk_functions(
    body: list[ast.AST], prefix: str, lines: list[str], out: dict[str, FunctionSpan]
) -> None:
    for node in body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            qualname = f"{prefix}{node.name}"
            for decorator in node.decorator_list:
                if (
                    isinstance(decorator, ast.Attribute)
                    and decorator.attr in {"getter", "setter", "deleter"}
                    and isinstance(decorator.value, ast.Name)
                    and decorator.value.id == node.name
                ):
                    qualname = f"{qualname}@{decorator.attr}"
                    break
            span = _make_span(node, lines, test_mode=False)
            out[qualname] = replace(span, qualname=qualname)
            _walk_functions(node.body, f"{qualname}.", lines, out)
        elif isinstance(node, ast.ClassDef):
            _walk_functions(node.body, f"{prefix}{node.name}.", lines, out)
        else:
            _walk_functions(list(ast.iter_child_nodes(node)), prefix, lines, out)


def extract_python_functions(source: str) -> dict[str, FunctionSpan]:
    """Every ``def``/``async def`` in ``source`` keyed by qualified name."""
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        raise FunctionParseError(str(exc)) from exc
    lines = source.splitlines()
    out: dict[str, FunctionSpan] = {}
    _walk_functions(tree.body, "", lines, out)
    return out


class _ModuleResidual(ast.NodeTransformer):
    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        return None

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        return None

    def visit_ClassDef(self, node: ast.ClassDef) -> ast.ClassDef | None:
        self.generic_visit(node)
        return (
            node
            if node.body or node.bases or node.keywords or node.decorator_list
            else None
        )


def unscored_module_key(source: str) -> str | None:
    """AST key for possible independent behavior outside counted functions."""
    if not source:
        return None
    tree = ast.parse(source)
    _ModuleResidual().visit(tree)
    tree.body = [
        node for node in tree.body if not isinstance(node, (ast.Import, ast.ImportFrom))
    ]
    if (
        tree.body
        and isinstance(tree.body[0], ast.Expr)
        and isinstance(tree.body[0].value, ast.Constant)
    ):
        if isinstance(tree.body[0].value.value, str):
            tree.body.pop(0)
    return ast.dump(tree) if tree.body else None


def test_helper_key(source: str, collected: set[str]) -> str:
    tree = ast.parse(source)
    remaining = []
    for node in tree.body:
        if (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name in collected
        ):
            continue
        if isinstance(node, ast.ClassDef):
            members = [
                member
                for member in node.body
                if not (
                    isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and f"{node.name}.{member.name}" in collected
                )
            ]
            if len(members) != len(node.body):
                if not members:
                    continue
                node.body = members
        remaining.append(node)
    if collected and all(
        isinstance(node, (ast.Import, ast.ImportFrom)) for node in remaining
    ):
        remaining = []
    return ast.dump(ast.Module(body=remaining, type_ignores=[]))


def extract_python_tests(
    source: str, name_prefix: str = "test_"
) -> dict[str, FunctionSpan]:
    """Collectible pytest & unittest tests keyed by ``name`` or ``Class.name``."""
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        raise FunctionParseError(str(exc)) from exc
    lines = source.splitlines()
    out: dict[str, FunctionSpan] = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name.startswith(name_prefix):
                span = _make_span(node, lines, test_mode=True)
                out[node.name] = span
        elif isinstance(node, ast.ClassDef) and _is_test_class(node, name_prefix):
            for member in node.body:
                if isinstance(
                    member, (ast.FunctionDef, ast.AsyncFunctionDef)
                ) and member.name.startswith(name_prefix):
                    qualname = f"{node.name}.{member.name}"
                    span = _make_span(member, lines, test_mode=True)
                    out[qualname] = replace(span, qualname=qualname)
    return out


def extract_python_fixtures(source: str) -> dict[str, FunctionSpan]:
    """Functions decorated as pytest fixtures (test support, one point each)."""
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        raise FunctionParseError(str(exc)) from exc
    lines = source.splitlines()
    out: dict[str, FunctionSpan] = {}
    for node in tree.body:
        candidates: list[ast.AST] = []
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            candidates = [node]
        elif isinstance(node, ast.ClassDef):
            candidates = list(node.body)
        for member in candidates:
            if not isinstance(
                member, (ast.FunctionDef, ast.AsyncFunctionDef)
            ) or not _is_fixture(member):
                continue
            prefix = f"{node.name}." if isinstance(node, ast.ClassDef) else ""
            qualname = f"{prefix}{member.name}"
            span = _make_span(member, lines, test_mode=False)
            out[qualname] = replace(span, qualname=qualname)
    return out
