"""Counting engine for Build accounting (DOC-041 caliber).

Five categories, each independent semantic unit worth 1:

* **functions** -- source functions/methods with a *semantic* change (AST
  comparison excludes formatting), feature IDs added, and feature
  descriptions modified.  Pure moves/renames are paired and excluded;
  substantive deletions count.
* **tests** -- ``test_*`` cases added/modified, pytest fixtures, and
  test/script files (new test modules, modified runners, tool scripts).
  Parameterized runs count once; a ``parametrize``-only decorator change is
  not a modification.
* **config** -- configuration files with an independent effect.  A
  project-defined group (e.g. one version string synced to several files)
  counts once.
* **docs** -- documentation files, deduplicated by content; a project-defined
  group (a flow description + diagram + navigation) counts once.
* **actions** -- important execution actions explicitly configured and
  evidenced; repeated execution of the same process does not accumulate.

The task ledger, lock files, sync-conflict copies, caches, and test results
never count.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

from .candidates import candidates
from .config import VITEST_TEST_GLOBS, BuildConfig, GlobGroup, classify, matches
from .generic import (
    DEFAULT_BLOCK_STYLES,
    DEFAULT_PATTERNS,
    config_semantic_equal,
    extract_regex_functions,
)
from .gitio import Change, baseline_bytes, decode_text, target_bytes, tree_paths
from .manifest import CATEGORIES, action_candidates, review
from .models import (
    AccountingResult,
    ActionEntry,
    ConfigDelta,
    DocDelta,
    FeatureDelta,
    SourceDelta,
    TestDelta,
)
from .pyfuncs import (
    FunctionParseError,
    FunctionSpan,
    extract_python_fixtures,
    extract_python_functions,
    extract_python_tests,
    test_helper_key,
    unscored_module_key,
)
from .vitest import analyze_vitest, vitest_spans

__all__ = [
    "AccountingError",
    "AccountingResult",
    "ConfigDelta",
    "DocDelta",
    "FeatureDelta",
    "SourceDelta",
    "TestDelta",
    "compute",
    "parse_adjustments",
]


class AccountingError(RuntimeError):
    """A user-fixable problem (bad config, unreadable registry, bad baseline)."""

    def __init__(self, message: str, code: int = 1) -> None:
        super().__init__(message)
        self.code = code


def _warn(warnings: list[str], key: str, **kwargs: Any) -> None:
    warnings.append(f"{key}:{json.dumps(kwargs, ensure_ascii=False)}")


def _decode_pair(
    old_data: bytes | None,
    new_data: bytes | None,
    path: str,
    config: BuildConfig,
    warnings: list[str],
) -> tuple[str | None, str | None]:
    old_text, old_reason = decode_text(old_data, max_bytes=config.max_file_bytes)
    new_text, new_reason = decode_text(new_data, max_bytes=config.max_file_bytes)
    for reason in {old_reason, new_reason}:
        if reason is None:
            continue
        if reason == "binary":
            _warn(warnings, "binary_skipped", path=path)
        elif reason == "large":
            _warn(warnings, "large_skipped", path=path, limit=config.max_file_bytes)
        else:
            _warn(warnings, "decode_skipped", path=path)
    return old_text, new_text


def _generic_pattern(path: str, config: BuildConfig) -> tuple[str, str] | None:
    suffix = Path(path).suffix.lower()
    pattern = config.generic_function_patterns.get(suffix) or DEFAULT_PATTERNS.get(
        suffix
    )
    if not pattern:
        return None
    style = config.generic_block_styles.get(suffix) or DEFAULT_BLOCK_STYLES.get(
        suffix, "brace"
    )
    return pattern, style


def _extract_functions(
    path: str, text: str, config: BuildConfig
) -> tuple[dict[str, FunctionSpan] | None, str | None]:
    """Return ``(functions, error)``; ``functions`` is ``None`` for no parser."""
    if Path(path).suffix.lower() == ".py":
        try:
            return extract_python_functions(text), None
        except FunctionParseError as exc:
            return None, str(exc)
    pattern = _generic_pattern(path, config)
    if pattern is None:
        return None, None
    regex, style = pattern
    line_sensitive = Path(path).suffix.lower() in {
        ".js",
        ".jsx",
        ".cjs",
        ".mjs",
        ".ts",
        ".tsx",
    }
    return extract_regex_functions(
        text, regex, block_style=style, line_sensitive=line_sensitive
    ), None


def _function_deltas(
    entries: list[tuple[str, dict[str, FunctionSpan], dict[str, FunctionSpan]]],
    renamed: dict[str, str] | None = None,
) -> tuple[
    list[tuple[str, str]],
    list[tuple[str, str]],
    list[tuple[str, str]],
    list[tuple[str, str, str, str]],
    list[tuple[str, str]],
]:
    """Compare function maps globally, pairing pure moves/renames by body.

    Returns ``(added, modified, deleted, moved, format_only)``.  A function
    whose normalized AST body is identical on both sides but whose name or
    file changed is a *move* -- excluded from both added and deleted.  A
    function with identical text but a different name is also a rename.
    """
    added: list[tuple[str, str, FunctionSpan]] = []
    deleted: list[tuple[str, str, FunctionSpan]] = []
    modified: list[tuple[str, str]] = []
    format_only: list[tuple[str, str]] = []
    moved: list[tuple[str, str, str, str]] = []
    renamed = renamed or {}
    targets = {old_path: new_path for new_path, old_path in renamed.items()}
    for path, old, new in entries:
        old_path = renamed.get(path, path)
        for name, span in new.items():
            if name not in old:
                added.append((path, name, span))
            elif span.semantic_key != old[name].semantic_key:
                modified.append((path, name))
            elif old_path != path:
                moved.append((old_path, name, path, name))
            elif span.text != old[name].text:
                format_only.append((path, name))
        for name, span in old.items():
            if name not in new:
                deleted.append((old_path, name, span))

    old_by_body: dict[str, list[tuple[str, str]]] = {}
    new_by_body: dict[str, list[tuple[str, str]]] = {}
    for path, name, span in deleted:
        if span.move_key:
            old_by_body.setdefault(span.move_key, []).append((path, name))
    for path, name, span in added:
        if span.move_key:
            new_by_body.setdefault(span.move_key, []).append((path, name))

    paired_old: set[tuple[str, str]] = set()
    paired_new: set[tuple[str, str]] = set()
    for key in sorted(old_by_body.keys() & new_by_body.keys()):
        olds = sorted(old_by_body[key])
        news = sorted(new_by_body[key])
        for (old_path, old_name), (new_path, new_name) in zip(olds, news):
            paired_old.add((old_path, old_name))
            paired_new.add((new_path, new_name))
            moved.append((old_path, old_name, new_path, new_name))

    old_shapes: dict[tuple[str, str], list[str]] = {}
    new_shapes: dict[tuple[str, str], list[str]] = {}
    for records, paired, shapes in (
        (deleted, paired_old, old_shapes),
        (added, paired_new, new_shapes),
    ):
        for path, name, span in records:
            if (path, name) not in paired and span.shape_key:
                key = targets.get(path, path) if shapes is old_shapes else path
                shapes.setdefault((key, span.shape_key), []).append(name)
    for key in sorted(old_shapes.keys() & new_shapes.keys()):
        if len(old_shapes[key]) == len(new_shapes[key]) == 1:
            path, _ = key
            new_symbol = (path, new_shapes[key][0])
            paired_old.add((renamed.get(path, path), old_shapes[key][0]))
            paired_new.add(new_symbol)
            modified.append(new_symbol)

    for path, old, new in entries:
        old_path = renamed.get(path, path)
        for old_name, new_name in _revised_rename_pairs(old, new):
            if (old_path, old_name) not in paired_old and (
                path,
                new_name,
            ) not in paired_new:
                paired_old.add((old_path, old_name))
                paired_new.add((path, new_name))
                modified.append((path, new_name))

    added_out = [
        (path, name) for path, name, _ in added if (path, name) not in paired_new
    ]
    deleted_out = [
        (path, name) for path, name, _ in deleted if (path, name) not in paired_old
    ]
    return added_out, modified, deleted_out, moved, format_only


def _scope_symbols(spans: dict[str, FunctionSpan]) -> dict[str, list[str]]:
    scopes: dict[str, list[str]] = {}
    for name in sorted(spans, key=lambda name: (spans[name].start, name)):
        if spans[name].signature_key:
            scopes.setdefault(name.rpartition(".")[0], []).append(name)
    return scopes


def _revised_rename_pairs(
    old: dict[str, FunctionSpan],
    new: dict[str, FunctionSpan],
) -> list[tuple[str, str]]:
    before, after = _scope_symbols(old), _scope_symbols(new)
    pairs = []
    for scope in sorted(before.keys() & after.keys()):
        if len(before[scope]) != len(after[scope]):
            continue
        replaced = [
            (old_name, new_name)
            for old_name, new_name in zip(before[scope], after[scope])
            if old_name != new_name
        ]
        if len(replaced) != 1:
            continue
        old_name, new_name = replaced[0]
        if (
            old_name not in new
            and new_name not in old
            and old[old_name].signature_key == new[new_name].signature_key
        ):
            pairs.append((old_name, new_name))
    return pairs


def _per_file(
    *lists: list[tuple[str, str]],
) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {}
    for index, items in enumerate(lists):
        key = ("added", "modified", "deleted")[index]
        for path, _ in items:
            out.setdefault(path, {"added": 0, "modified": 0, "deleted": 0})[key] += 1
    return out


def _diff_source(
    repo: Path,
    ref: str,
    changes: list[Change],
    config: BuildConfig,
    warnings: list[str],
) -> SourceDelta:
    delta = SourceDelta()
    entries: list[tuple[str, dict[str, FunctionSpan], dict[str, FunctionSpan]]] = []
    residual_entries: list[
        tuple[str, dict[str, FunctionSpan], dict[str, FunctionSpan]]
    ] = []
    for change in changes:
        old_data = (
            baseline_bytes(repo, ref, change.baseline_path)
            if change.status != "A"
            else None
        )
        new_data = (
            target_bytes(repo, config.target_ref, change.path)
            if change.status != "D"
            else None
        )
        old_text, new_text = _decode_pair(
            old_data, new_data, change.path, config, warnings
        )
        if (old_data is not None and old_text is None) or (
            new_data is not None and new_text is None
        ):
            delta.unparsed.append(change.path)
            continue
        if (
            old_data is not None
            and new_data is not None
            and _normalized_script(change.path, old_data)
            == _normalized_script(change.path, new_data)
        ):
            delta.format_files.append(change.path)
        old_funcs, _ = (
            _extract_functions(change.path, old_text, config)
            if old_text is not None
            else ({}, None)
        )
        new_funcs, _ = (
            _extract_functions(change.path, new_text, config)
            if new_text is not None
            else ({}, None)
        )
        if old_funcs is None or new_funcs is None:
            _warn(warnings, "unparsed_source", path=change.path)
            delta.unparsed.append(change.path)
            name = Path(change.path).name
            old_funcs, new_funcs = (
                _unparsed_file_span(name, text) for text in (old_text, new_text)
            )
        elif Path(change.path).suffix.lower() == ".py":
            residuals = []
            for text in (old_text, new_text):
                key = unscored_module_key(text or "")
                residuals.append(
                    {"module": FunctionSpan("module", 0, 0, key, key, key, key)}
                    if key
                    else {}
                )
            residual_entries.append((change.path, *residuals))
        entries.append((change.path, old_funcs, new_funcs))

    renamed = {
        change.path: change.old_path
        for change in changes
        if change.old_path is not None
    }
    added, modified, deleted, moved, format_only = _function_deltas(entries, renamed)
    delta.added = added
    delta.modified = modified
    delta.deleted = deleted
    delta.moved = moved
    delta.format_only.extend(format_only)
    residual_added, residual_modified, residual_deleted, _, _ = _function_deltas(
        residual_entries
    )
    delta.residual_files = [
        (path, kind)
        for kind, records in (
            ("added", residual_added),
            ("modified", residual_modified),
            ("deleted", residual_deleted),
        )
        for path, _ in records
    ]
    delta.per_file = _per_file(delta.added, delta.modified, delta.deleted)
    return delta


def _unparsed_file_span(name: str, text: str | None) -> dict[str, FunctionSpan]:
    if text is None:
        return {}
    key = "unparsed-file:" + json.dumps(text.split(), ensure_ascii=False)
    return {name: FunctionSpan(name, 0, 0, text, key, key, key)}


def _diff_tests(
    repo: Path,
    ref: str,
    changes: list[Change],
    config: BuildConfig,
    warnings: list[str],
) -> TestDelta:
    delta = TestDelta()
    entries: list[tuple[str, dict[str, FunctionSpan], dict[str, FunctionSpan]]] = []
    fixture_entries: list[
        tuple[str, dict[str, FunctionSpan], dict[str, FunctionSpan]]
    ] = []
    helper_entries: list[
        tuple[str, dict[str, FunctionSpan], dict[str, FunctionSpan]]
    ] = []
    script_pairs = {}
    vitest_pairs: list[tuple[Change, str | None, str | None]] = []
    for change in changes:
        old_data = (
            baseline_bytes(repo, ref, change.baseline_path)
            if change.status != "A"
            else None
        )
        new_data = (
            target_bytes(repo, config.target_ref, change.path)
            if change.status != "D"
            else None
        )
        old_text, new_text = _decode_pair(
            old_data, new_data, change.path, config, warnings
        )
        if (old_data is not None and old_text is None) or (
            new_data is not None and new_text is None
        ):
            delta.unparsed.append(change.path)
            continue
        if (
            old_data is not None
            and new_data is not None
            and _normalized_script(change.path, old_data)
            == _normalized_script(change.path, new_data)
        ):
            delta.format_files.append(change.path)
        if matches(change.path, VITEST_TEST_GLOBS):
            vitest_pairs.append((change, old_text, new_text))
            continue
        if Path(change.path).suffix.lower() != ".py":
            script_pairs[change.path] = (change, old_data, new_data)
            _warn(warnings, "unparsed_source", path=change.path)
            continue
        try:
            old_tests = (
                extract_python_tests(old_text, config.test_name_prefix)
                if old_text is not None
                else {}
            )
            new_tests = (
                extract_python_tests(new_text, config.test_name_prefix)
                if new_text is not None
                else {}
            )
            old_fixtures = (
                extract_python_fixtures(old_text) if old_text is not None else {}
            )
            new_fixtures = (
                extract_python_fixtures(new_text) if new_text is not None else {}
            )
        except FunctionParseError as exc:
            delta.unparsed.append(change.path)
            _warn(warnings, "unparsed_source", path=change.path, error=str(exc))
            continue
        for name in old_fixtures:
            old_tests.pop(name, None)
        for name in new_fixtures:
            new_tests.pop(name, None)
        for name in old_tests.keys() & new_tests.keys():
            if (
                old_tests[name].semantic_key == new_tests[name].semantic_key
                and old_tests[name].raw_semantic_key != new_tests[name].raw_semantic_key
            ):
                delta.parametrize_only.append((change.path, name))
        entries.append((change.path, old_tests, new_tests))
        fixture_entries.append((change.path, old_fixtures, new_fixtures))
        if (
            change.status == "A"
            and config.count_new_test_file_as_script
            and (new_tests or new_fixtures)
        ):
            delta.new_test_files.append(change.path)
        if old_tests or new_tests or old_fixtures or new_fixtures:
            old_key = test_helper_key(
                old_text or "", set(old_tests) | set(old_fixtures)
            )
            new_key = test_helper_key(
                new_text or "", set(new_tests) | set(new_fixtures)
            )
            if change.status not in {"M", "R"} or old_key == new_key:
                continue
        else:
            old_key = test_helper_key(old_text or "", set())
            new_key = test_helper_key(new_text or "", set())
        empty_key = test_helper_key("", set())
        helper_entries.append(
            (
                change.path,
                *(
                    {"helper": FunctionSpan("helper", 0, 0, key, key, key, key)}
                    if key != empty_key
                    else {}
                    for key in (old_key, new_key)
                ),
            )
        )

    entries.extend(_vitest_entries(repo, vitest_pairs, delta, warnings))
    renamed = {
        change.path: change.old_path
        for change in changes
        if change.old_path is not None
    }
    added, modified, deleted, moved, format_only = _function_deltas(entries, renamed)
    delta.added = added
    delta.modified = modified
    delta.deleted = deleted
    delta.moved = moved
    delta.format_only.extend(
        item for item in format_only if item not in delta.parametrize_only
    )
    (
        delta.fixtures_added,
        delta.fixtures_modified,
        delta.fixtures_deleted,
        delta.fixtures_moved,
        delta.fixtures_format_only,
    ) = _function_deltas(fixture_entries, renamed)
    helper_added, helper_modified, helper_deleted, helper_moved, _ = _function_deltas(
        helper_entries
    )
    added_paths = {change.path for change in changes if change.status == "A"}
    for path, _ in helper_added + helper_modified + helper_deleted:
        (
            delta.new_test_files
            if path in added_paths
            else delta.changed_test_files_without_delta
        ).append(path)
    delta.helper_moved = [
        (old_path, new_path) for old_path, _, new_path, _ in helper_moved
    ]
    script_files, script_formats, script_moves = _file_deltas(script_pairs, "tests")
    for path in script_files:
        (
            delta.new_test_files
            if path in added_paths
            else delta.changed_test_files_without_delta
        ).append(path)
    delta.format_only.extend((path, Path(path).name) for path in script_formats)
    delta.helper_moved.extend(script_moves)
    delta.per_file = _per_file(added, modified, deleted)
    return delta


def _vitest_entries(
    repo: Path,
    pairs: list[tuple[Change, str | None, str | None]],
    delta: TestDelta,
    warnings: list[str],
) -> list[tuple[str, dict[str, FunctionSpan], dict[str, FunctionSpan]]]:
    files = [
        (path, text)
        for change, before, after in pairs
        for path, text in ((change.baseline_path, before), (change.path, after))
        if text is not None
    ]
    reports = iter(analyze_vitest(repo, files))
    entries = []
    for change, before, after in pairs:
        old = next(reports) if before is not None else {}
        new = next(reports) if after is not None else {}
        error = old.get("error") or new.get("error")
        if error:
            if before == after and change.is_pure_rename:
                continue
            delta.vitest_review.append(change.path)
            _warn(warnings, "vitest_needs_review", path=change.path, error=error)
            continue
        old_tests, new_tests = vitest_spans(old), vitest_spans(new)
        normalized_same = (
            before is not None
            and after is not None
            and old.get("moduleKey") == new.get("moduleKey")
        )
        if normalized_same:
            delta.format_files.append(change.path)
        elif (
            old.get("unresolved")
            or new.get("unresolved")
            or not (old_tests or new_tests)
        ):
            delta.vitest_review.append(change.path)
            _warn(
                warnings,
                "vitest_needs_review",
                path=change.path,
                error="no statically identifiable definition or some definitions are dynamic",
            )
        for name in old_tests.keys() & new_tests.keys():
            if (
                old_tests[name].semantic_key == new_tests[name].semantic_key
                and old_tests[name].raw_semantic_key != new_tests[name].raw_semantic_key
            ):
                delta.parametrize_only.append((change.path, name))
        entries.append((change.path, old_tests, new_tests))
    return entries


def _feature_list(data: Any, config: BuildConfig, path: str) -> list[dict[str, Any]]:
    if config.feature_registry is None or data is None:
        return []
    key = config.feature_registry.list_key
    if key is None:
        if isinstance(data, list):
            return data
        raise AccountingError(f"feature_registry_shape\x00{path}", code=2)
    if not isinstance(data, dict) or not isinstance(data.get(key), list):
        raise AccountingError(f"feature_registry_shape\x00{path}", code=2)
    return data[key]


def _feature_map(
    data: Any, config: BuildConfig, path: str
) -> dict[str, dict[str, Any]]:
    registry = config.feature_registry
    assert registry is not None
    out: dict[str, dict[str, Any]] = {}
    for entry in _feature_list(data, config, path):
        if not isinstance(entry, dict):
            continue
        feature_id = entry.get(registry.id_field)
        if isinstance(feature_id, str) and feature_id:
            out[feature_id] = entry
    return out


def _load_json_bytes(data: bytes | None, path: str) -> Any:
    if data is None:
        return None
    try:
        return json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AccountingError(
            f"feature_registry_invalid\x00{path}\x00{exc}", code=2
        ) from exc


def _diff_features(
    repo: Path,
    ref: str,
    config: BuildConfig,
    change: Change,
) -> FeatureDelta:
    registry = config.feature_registry
    if registry is None:
        return FeatureDelta()
    old_data, new_data = _file_pair(repo, ref, config, change)
    delta = FeatureDelta(
        path=change.path, baseline_path=change.baseline_path, available=True
    )
    old_path, new_path = change.baseline_path, change.path
    old_map = _feature_map(_load_json_bytes(old_data, old_path), config, old_path)
    new_map = _feature_map(_load_json_bytes(new_data, new_path), config, new_path)
    delta.added = sorted(set(new_map) - set(old_map))
    delta.removed = sorted(set(old_map) - set(new_map))
    for feature_id in sorted(set(old_map) & set(new_map)):
        old_entry = old_map[feature_id]
        new_entry = new_map[feature_id]
        if old_entry.get(registry.description_field) != new_entry.get(
            registry.description_field
        ):
            delta.description_modified.append(feature_id)
        elif old_entry != new_entry:
            delta.other_modified.append(feature_id)
    return delta


def _file_pair(
    repo: Path, ref: str, config: BuildConfig, change: Change
) -> tuple[bytes | None, bytes | None]:
    return (
        baseline_bytes(repo, ref, change.baseline_path)
        if change.status != "A"
        else None,
        target_bytes(repo, config.target_ref, change.path)
        if change.status != "D"
        else None,
    )


def _normalized_script(path: str, data: bytes) -> str | bytes:
    import ast

    if Path(path).suffix == ".py":
        try:
            return ast.dump(ast.parse(data))
        except (SyntaxError, ValueError):
            pass
    return data.replace(b"\r\n", b"\n").rstrip(b"\n")


def _document_key(path: str, text: str) -> str:
    lines = []
    literal = False
    markdown = Path(path).suffix.lower() == ".md"
    for line in text.splitlines():
        bare = line.lstrip()
        fence = markdown and bare.startswith(("```", "~~~"))
        if fence:
            literal = not literal
        trailing = len(line) - len(line.rstrip(" "))
        if literal and not fence:
            lines.append(line)
        elif markdown and trailing >= 2 and bare:
            lines.append(line.rstrip() + "  ")
        else:
            lines.append(line.rstrip())
    return "\n".join(lines).strip("\n")


def _file_deltas(
    pairs: dict[str, tuple[Change, bytes | None, bytes | None]],
    category: str,
) -> tuple[list[str], list[str], list[tuple[str, str]]]:
    active, unchanged, moved = [], [], []
    removed: dict[bytes, list[str]] = {}
    for path, (change, old, new) in sorted(pairs.items()):
        if old is not None and new is None:
            removed.setdefault(old, []).append(path)
        same = old == new
        if not same and old is not None and new is not None:
            if category == "tests":
                same = _normalized_script(path, old) == _normalized_script(path, new)
            else:
                try:
                    before, after = old.decode(), new.decode()
                    same = (
                        _document_key(path, before) == _document_key(path, after)
                        if category == "docs"
                        else config_semantic_equal(path, before, after)
                    )
                except UnicodeDecodeError:
                    pass
        if same:
            if change.old_path is not None:
                moved.append((change.old_path, path))
            else:
                unchanged.append(path)
        else:
            active.append(path)
    dropped = set()
    for path in active:
        _, old, new = pairs[path]
        if old is None and new in removed and removed[new]:
            old_path = removed[new].pop(0)
            moved.append((old_path, path))
            dropped.update((old_path, path))
    return [path for path in active if path not in dropped], unchanged, moved


def _file_groups(
    files: list[str],
    rules: tuple[GlobGroup, ...],
    duplicates: list[tuple[str, str]],
) -> list[tuple[str, list[str]]]:
    components = [({path}, []) for path in sorted(files)]
    edges = [
        (set(path for path in files if matches(path, rule.globs)), rule.name)
        for rule in rules
    ]
    edges.extend(({kept, duplicate}, None) for kept, duplicate in duplicates)
    for paths, name in edges:
        if not paths:
            continue
        combined = set(paths)
        labels = [name] if name is not None else []
        separate = []
        for members, names in components:
            if paths & members:
                combined.update(members)
                labels.extend(names)
            else:
                separate.append((members, names))
        components = [*separate, (combined, labels)]
    return [
        (" + ".join(sorted(set(names))) if names else min(members), sorted(members))
        for members, names in sorted(
            components, key=lambda component: min(component[0])
        )
    ]


def _document_duplicates(
    files: list[str],
    pairs: dict[str, tuple[Change, bytes | None, bytes | None]],
) -> list[tuple[str, str]]:
    seen: dict[tuple[bool, bytes], str] = {}
    duplicates = []
    for path in files:
        _, old, new = pairs[path]
        content = new if new is not None else old
        try:
            normalized = _document_key(path, (content or b"").decode()).encode()
        except UnicodeDecodeError:
            normalized = content or b""
        key = (new is None, hashlib.sha256(normalized).digest())
        kept = seen.setdefault(key, path)
        if kept != path:
            duplicates.append((kept, path))
    return duplicates


def _copies_of_unchanged_docs(
    repo: Path,
    baseline: str,
    changes: list[Change],
    config: BuildConfig,
    files: list[str],
    pairs: dict[str, tuple[Change, bytes | None, bytes | None]],
) -> list[tuple[str, str]]:
    additions = {path: pairs[path][2] for path in files if pairs[path][0].status == "A"}
    if not additions:
        return []
    contents = set(additions.values())
    changed = {
        path for change in changes for path in (change.path, change.baseline_path)
    }
    originals = {}
    for path in tree_paths(repo, baseline):
        if path in changed or classify(path, config) != "doc":
            continue
        data = baseline_bytes(repo, baseline, path)
        if data is not None and data in contents:
            originals.setdefault(data, path)
            if len(originals) == len(contents):
                break
    return [
        (originals[data], path) for path, data in additions.items() if data in originals
    ]


def _project_config_lines(
    pairs: dict[str, dict[str, tuple[Change, bytes | None, bytes | None]]],
    config: BuildConfig,
) -> None:
    patterns: dict[str, list[re.Pattern[bytes]]] = {}
    for group in config.config_groups:
        for path, pattern in group.line_patterns.items():
            patterns.setdefault(path, []).append(re.compile(pattern.encode()))
    for path, selectors in patterns.items():
        if path not in pairs["doc"]:
            continue
        change, old, new = pairs["doc"][path]
        selected, rest = [], []
        for data in (old, new):
            lines = data.splitlines(keepends=True) if data is not None else []
            selected.append(
                b"".join(
                    line
                    for line in lines
                    if any(pattern.search(line) for pattern in selectors)
                )
            )
            rest.append(
                b"".join(
                    line
                    for line in lines
                    if not any(pattern.search(line) for pattern in selectors)
                )
            )
        if selected[0] != selected[1]:
            pairs["config"][path] = (change, *selected)
        if old is None or new is None:
            if not any(rest):
                del pairs["doc"][path]
                continue
            rest = [
                before if original is not None else None
                for before, original in zip(rest, (old, new))
            ]
        pairs["doc"][path] = (change, *rest)


def _baseline_build_from_subject(subject: str) -> int | None:
    match = re.search(r"Build\s*(\d+)", subject)
    return int(match.group(1)) if match else None


def parse_adjustments(items: list[str]) -> list[tuple[str, int, str]]:
    """Parse ``category=±N`` items into ``(category, delta, reason)``."""
    from .locales import CATEGORY_ALIASES

    parsed: list[tuple[str, int, str]] = []
    for item in items:
        match = re.fullmatch(r"\s*([^=]+?)\s*=\s*([+-]?\d+)\s*", item)
        if not match:
            raise AccountingError(f"adjustment_bad\x00{item}", code=2)
        raw_name, raw_delta = match.groups()
        category = CATEGORY_ALIASES.get(raw_name.strip())
        if category is None:
            choices = ", ".join(sorted(set(CATEGORY_ALIASES.values())))
            raise AccountingError(
                f"unknown_category\x00{raw_name.strip()}\x00{choices}", code=2
            )
        parsed.append((category, int(raw_delta), ""))
    return parsed


def compute(
    *,
    repo: Path,
    ref: str,
    baseline_commit: str,
    baseline_subject: str,
    baseline_build: int,
    target_commit: str,
    target_dirty: bool,
    target_ref: str | None,
    changes: list[Change],
    config: BuildConfig,
    actions: list[ActionEntry],
    adjustments: list[tuple[str, int, str]],
    fingerprint: str,
    manifest: tuple[str, Any] | None = None,
    build_override: int | None = None,
    build_override_reason: str = "",
) -> AccountingResult:
    """Run every counter and assemble the final result."""
    warnings: list[str] = []
    buckets: dict[str, list[str]] = {
        "source": [],
        "test": [],
        "fixture": [],
        "script": [],
        "config": [],
        "doc": [],
        "feature_registry": [],
        "other": [],
        "excluded": [],
    }
    scoped = []
    for change in changes:
        if change.old_path and (classify(change.path, config) is None) != (
            classify(change.old_path, config) is None
        ):
            scoped.extend((Change("D", change.old_path), Change("A", change.path)))
        else:
            scoped.append(change)
    by_bucket: dict[str, list[Change]] = {key: [] for key in buckets}
    for change in scoped:
        bucket = classify(change.path, config) or "excluded"
        if (
            change.status == "R"
            and change.old_path is not None
            and classify(change.old_path, config) == "feature_registry"
        ):
            bucket = "feature_registry"
        buckets[bucket].append(change.path)
        by_bucket[bucket].append(change)

    source = _diff_source(repo, baseline_commit, by_bucket["source"], config, warnings)
    tests = _diff_tests(repo, baseline_commit, by_bucket["test"], config, warnings)
    registry = config.feature_registry
    features = FeatureDelta()
    if registry and classify(registry.path, config) == "feature_registry":
        if by_bucket["feature_registry"]:
            change = next(
                (
                    entry
                    for entry in by_bucket["feature_registry"]
                    if entry.path == registry.path
                ),
                by_bucket["feature_registry"][0],
            )
            features = _diff_features(repo, baseline_commit, config, change)
        elif baseline_bytes(repo, baseline_commit, registry.path) is None:
            _warn(warnings, "feature_registry_missing", path=registry.path)

    if config.count_feature_registry_as_doc and features.path:
        by_bucket["doc"].extend(by_bucket["feature_registry"])
    pairs = {
        bucket: {
            change.path: (change, *_file_pair(repo, baseline_commit, config, change))
            for change in by_bucket[bucket]
        }
        for bucket in ("script", "fixture", "config", "doc")
    }
    _project_config_lines(pairs, config)
    scripts, script_format, script_moves = _file_deltas(pairs["script"], "tests")
    tests.fixture_files, tests.fixture_files_format_only, tests.fixture_files_moved = (
        _file_deltas(pairs["fixture"], "fixture")
    )
    config_files, config_format, config_moves = _file_deltas(pairs["config"], "config")
    doc_files, doc_format, doc_moves = _file_deltas(pairs["doc"], "docs")
    config_groups = _file_groups(config_files, config.config_groups, [])
    unchanged_copies = _copies_of_unchanged_docs(
        repo, baseline_commit, scoped, config, doc_files, pairs["doc"]
    )
    copies = {duplicate for _, duplicate in unchanged_copies}
    independent_docs = [path for path in doc_files if path not in copies]
    doc_duplicates = _document_duplicates(independent_docs, pairs["doc"])
    doc_groups = _file_groups(independent_docs, config.doc_groups, doc_duplicates)

    result = AccountingResult(
        baseline_ref=ref,
        baseline_commit=baseline_commit,
        baseline_subject=baseline_subject,
        baseline_build=baseline_build,
        target_ref=target_ref,
        target_commit=target_commit,
        target_dirty=target_dirty,
        changes=scoped,
        buckets=buckets,
        source=source,
        tests=tests,
        features=features,
        config=ConfigDelta(
            config_files, config_groups, config_format, config_moves, len(config_groups)
        ),
        scripts=scripts,
        scripts_format_only=script_format,
        scripts_moved=script_moves,
        new_test_files=list(tests.new_test_files),
        changed_test_files_without_delta=list(tests.changed_test_files_without_delta),
        docs=DocDelta(
            doc_files,
            doc_groups,
            unchanged_copies + doc_duplicates,
            doc_format,
            doc_moves,
            len(doc_groups),
        ),
        actions=[],
        duplicate_actions=[],
        items=[],
        excluded_items=[],
        duplicate_items=[],
        adjustments=adjustments,
        warnings=warnings,
        counts={},
        total=0,
        computed_build=0,
        adopted_build=0,
        build_override_reason=build_override_reason,
        count_deleted=config.count_deleted_functions,
        fingerprint=fingerprint,
    )
    result.items = candidates(result)
    if manifest is not None:
        result.from_manifest, raw = manifest
        result.items = review(result, raw)
    action_items, result.actions, result.duplicate_actions = action_candidates(actions)
    result.items.extend(action_items)
    result.excluded_items = [
        entry for entry in result.items if entry.status == "excluded"
    ]
    included_by_key = {}
    category_keys = {key: category for category, key in CATEGORIES.items()}
    counts = dict.fromkeys(CATEGORIES, 0)
    for entry in result.items:
        if entry.status == "included":
            if entry.dedup_key in included_by_key:
                raise AccountingError(
                    f"duplicate scoring key: {entry.dedup_key}", code=2
                )
            included_by_key[entry.dedup_key] = entry.id
            counts[category_keys[entry.category]] += 1
    result.duplicate_items = [
        (included_by_key[entry.dedup_key], entry.id)
        for entry in result.excluded_items
        if entry.dedup_key in included_by_key
    ]
    for category, delta, reason in adjustments:
        if category == "actions" or not reason.strip():
            raise AccountingError(
                "--adjust requires --adjust-reason and cannot alter action scores",
                code=2,
            )
        counts[category] += delta
        if counts[category] < 0:
            raise AccountingError(
                f"adjustment_negative\x00{category}{delta:+d}", code=2
            )
    result.counts = counts
    result.total = sum(counts.values())
    result.computed_build = baseline_build + result.total
    result.adopted_build = (
        build_override if build_override is not None else result.computed_build
    )
    return result


def snapshot_fingerprint(
    repo: Path,
    changes: list[Change],
    config: BuildConfig,
    baseline_commit: str,
    target_commit: str,
    baseline_build: int,
) -> str:
    rules = asdict(
        replace(
            config,
            baseline_ref="",
            target_ref=None,
            baseline_build=None,
            include_untracked=config.include_untracked
            if config.target_ref is None
            else False,
        )
    )
    digest = hashlib.sha256(json.dumps(rules, sort_keys=True).encode())
    digest.update(json.dumps((baseline_commit, target_commit, baseline_build)).encode())
    for change in changes:
        digest.update(json.dumps(asdict(change), sort_keys=True).encode())
        if (
            config.target_ref is None
            and change.status != "D"
            and classify(change.path, config) is not None
        ):
            data = target_bytes(repo, None, change.path)
            digest.update(b"missing" if data is None else hashlib.sha256(data).digest())
    return digest.hexdigest()


def build_from_subject(subject: str) -> int | None:
    """Public helper used by the CLI to auto-detect the baseline Build."""
    return _baseline_build_from_subject(subject)
