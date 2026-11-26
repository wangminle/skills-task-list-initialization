"""Markdown / JSON rendering for Build accounting results (DOC-041).

The Markdown table is preview-safe: no blank lines between data rows, literal
``|`` escaped, and every code span balanced (a file name containing backticks
gets a longer fence).  Excluded and deduplicated files stay in the JSON payload
and are listed per item in the Markdown item-evidence section; they never
score.
"""

from __future__ import annotations

import json
import re
from typing import Any

from .counters import AccountingResult
from .locales import get_messages
from .manifest import CATEGORIES

__all__ = ["render_json", "render_markdown", "render_text"]


def _code_span(text: str) -> str:
    """Backtick fence longer than any run inside ``text`` (CommonMark-safe)."""
    text = text.replace("\r", "\\r").replace("\n", "\\n")
    if "`" not in text:
        return f"`{text}`" if text else "`-`"
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * (longest + 1)
    return f"{fence} {text} {fence}"


def _cell(text: str) -> str:
    """Escape a table cell; raw pipes would split the row."""
    return text.replace("|", "\\|").strip()


def _module_breakdown(
    per_file: dict[str, dict[str, int]], lang: str, count_deleted: bool
) -> str:
    m = get_messages(lang)
    totals: dict[str, dict[str, int]] = {}
    for path, counts in per_file.items():
        module = path
        bucket = totals.setdefault(module, {"added": 0, "modified": 0, "deleted": 0})
        for key in bucket.keys() - (set() if count_deleted else {"deleted"}):
            bucket[key] += counts.get(key, 0)
    rows = []
    for module, counts in sorted(
        totals.items(), key=lambda item: (-sum(item[1].values()), item[0])
    ):
        total = sum(counts.values())
        if total <= 0:
            continue
        rows.append(
            m["module_row"].format(
                name=_code_span(module),
                total=total,
                added=counts["added"],
                modified=counts["modified"],
                deleted=counts["deleted"],
            )
        )
    return m["list_sep"].join(rows)


def _functions_detail(result: AccountingResult, lang: str) -> str:
    m = get_messages(lang)
    source = result.source
    first = m["functions_detail"].format(
        count=len(source.added)
        + len(source.modified)
        + (len(source.deleted) if result.count_deleted else 0),
        added=len(source.added),
        modified=len(source.modified),
    )
    if source.deleted and result.count_deleted:
        first += m["functions_deleted"].format(deleted=len(source.deleted))
    modules = _module_breakdown(source.per_file, lang, result.count_deleted)
    if modules:
        first += m["functions_modules"].format(modules=modules)
    parts = [first]
    features = result.features
    if features.added:
        parts.append(
            m["features_added"].format(
                count=len(features.added),
                ids=m["list_sep"].join(_code_span(ident) for ident in features.added),
            )
        )
    modified = len(features.description_modified) + len(features.other_modified)
    if modified:
        parts.append(m["features_modified"].format(count=modified))
    if features.removed and result.count_deleted:
        parts.append(m["features_removed"].format(count=len(features.removed)))
    return m["clause_sep"].join(parts) if len(parts) > 1 else parts[0]


def _tests_detail(result: AccountingResult, lang: str) -> str:
    m = get_messages(lang)
    tests = result.tests
    parts = [
        m["tests_detail"].format(added=len(tests.added), modified=len(tests.modified))
    ]
    if tests.deleted and result.count_deleted:
        parts[0] += m["tests_deleted"].format(deleted=len(tests.deleted))
    fixture_items = (
        tests.fixtures_added
        + tests.fixtures_modified
        + (tests.fixtures_deleted if result.count_deleted else [])
    )
    fixture_files = [
        entry.title
        for entry in result.items
        if entry.kind == "fixture-data" and entry.status == "included"
    ]
    fixtures = len(fixture_items) + len(fixture_files)
    if fixtures:
        parts.append(
            m["fixtures_detail"].format(
                count=fixtures,
                names=m["list_sep"].join(
                    _code_span(name)
                    for name in [
                        *(f"{path}:{symbol}" for path, symbol in fixture_items),
                        *fixture_files,
                    ]
                ),
            )
        )
    new_helpers = set(tests.new_test_files)
    included_scripts = [
        entry
        for entry in result.items
        if entry.kind in {"script", "test-helper"} and entry.status == "included"
    ]
    new_scripts = [
        entry.title
        for entry in included_scripts
        if entry.kind == "test-helper" and entry.title in new_helpers
    ]
    if new_scripts:
        names = m["list_sep"].join(_code_span(path) for path in new_scripts)
        parts.append(m["tests_new_scripts"].format(count=len(new_scripts), names=names))
    scripts = [
        entry.title
        for entry in included_scripts
        if entry.kind != "test-helper" or entry.title not in new_helpers
    ]
    if scripts:
        names = m["list_sep"].join(_code_span(path) for path in scripts)
        parts.append(m["scripts_detail"].format(count=len(scripts), names=names))
    return m["clause_sep"].join(parts)


def _config_detail(result: AccountingResult, lang: str) -> str:
    if not result.config.groups:
        return "-"
    m = get_messages(lang)
    parts = []
    for name, files in result.config.groups:
        if len(files) == 1 and files[0].endswith(name):
            parts.append(_code_span(name))
        else:
            parts.append(
                f"{_code_span(name)}（{m['list_sep'].join(_code_span(f) for f in files)}）"
            )
    return m["list_sep"].join(parts)


def _docs_detail(result: AccountingResult, lang: str) -> str:
    if not result.docs.groups:
        return "-"
    m = get_messages(lang)
    return m["list_sep"].join(_code_span(name) for name, _files in result.docs.groups)


def _actions_detail(result: AccountingResult, lang: str) -> str:
    if not result.actions:
        return "-"
    m = get_messages(lang)
    return m["clause_sep"].join(
        _code_span(f"{action.name} ({action.process_id})") for action in result.actions
    )


def _dedup_lines(result: AccountingResult, lang: str) -> list[str]:
    m = get_messages(lang)
    lines: list[str] = []
    for old_path, old_name, new_path, new_name in result.source.moved:
        lines.append(
            m["moved_line"].format(
                old=f"{old_path}:{old_name}", new=f"{new_path}:{new_name}"
            )
        )
    for old_path, old_name, new_path, new_name in result.tests.moved:
        lines.append(
            m["moved_line"].format(
                old=f"{old_path}:{old_name}", new=f"{new_path}:{new_name}"
            )
        )
    for path, name in result.source.format_only + result.tests.format_only:
        lines.append(m["format_only_line"].format(item=f"{path}:{name}"))
    for action in result.duplicate_actions:
        lines.append(
            m["duplicate_action_line"].format(
                item=f"{action.process_id}: {', '.join(action.evidence)}"
            )
        )
    for kept, duplicate in result.docs.duplicates:
        lines.append(m["duplicate_doc_line"].format(kept=kept, duplicate=duplicate))
    return lines


def render_markdown(result: AccountingResult, lang: str = "zh") -> str:
    """Render the full report (header, table, adjustments, dedup, warnings)."""
    m = get_messages(lang)
    short = result.baseline_commit[:7] or result.baseline_ref
    target = result.target_commit[:7] or "-"
    buckets = result.buckets
    scope = m["scope_line"].format(
        total=len(result.changes),
        **{bucket: len(paths) for bucket, paths in buckets.items()},
    )
    lines = [
        f"## {m['title']}",
        "",
        f"- {m['head_baseline']}：{_code_span(short)} {_code_span(result.baseline_subject)}".rstrip(),
        f"- {m['head_baseline_build']}：{result.baseline_build}",
        (
            f"- {m['head_target']}：{_code_span(target)}"
            f"（{_code_span(result.target_ref) if result.target_ref else m['dirty' if result.target_dirty else 'clean']}）"
        ),
        f"- {m['head_scope']}：{scope}",
        f"- {m['head_caliber']}：{m['caliber']}",
        "",
        f"| {m['head_table_category']} | {m['head_table_count']} | {m['head_table_detail']} |",
        "| --- | --- | --- |",
        (
            f"| **{m['label_total']}** | **{result.total}** | "
            f"{m['total_detail'].format(baseline=result.baseline_build, delta=result.total, new_build=result.computed_build)} |"
        ),
    ]
    details = (
        _functions_detail,
        _tests_detail,
        _config_detail,
        _docs_detail,
        _actions_detail,
    )
    rows = []
    for category, render in zip(CATEGORIES, details):
        detail = (
            m["list_sep"].join(
                _code_span(entry.title)
                for entry in result.items
                if entry.category == CATEGORIES[category] and entry.status == "included"
            )
            or "-"
            if result.from_manifest
            else render(result, lang)
        )
        rows.append(
            f"| {m[f'label_{category}']} | {result.counts[category]} | {_cell(detail)} |"
        )
    lines[-1:-1] = rows
    if result.build_override_reason:
        lines.extend(
            [
                "",
                m["build_override_line"].format(
                    computed=result.computed_build,
                    adopted=result.adopted_build,
                    reason=_code_span(result.build_override_reason),
                ),
            ]
        )
    if result.adjustments:
        lines.extend(["", f"### {m['adjustments_title']}", ""])
        for category, delta, reason in result.adjustments:
            label = m[f"label_{category}"]
            lines.append(f"- {label} {delta:+d}（{_code_span(reason)}）")
    dedup = _dedup_lines(result, lang)
    if dedup:
        lines.extend(["", f"### {m['dedup_title']}", ""])
        lines.extend(f"- {_code_span(line)}" for line in dedup)
    if result.warnings:
        lines.extend(["", f"### {m['warnings_title']}", ""])
        lines.extend(f"- {_code_span(warning)}" for warning in result.warnings)
    if buckets["other"]:
        lines.extend(["", f"### {m['unclassified_title']}", ""])
        lines.extend(f"- {_code_span(path)}" for path in buckets["other"])
    if result.items:
        lines.extend(["", "### 逐项依据" if lang == "zh" else "### Item evidence", ""])
        statuses = (
            {"included": "计分", "excluded": "排除", "needs_review": "待核对"}
            if lang == "zh"
            else {}
        )
        for entry in result.items:
            lines.append(
                f"- {statuses.get(entry.status, entry.status)} {_code_span(entry.id)} · "
                f"{_code_span(entry.rule)} · {_code_span(entry.reason)} · "
                f"{m['list_sep'].join(_code_span(value) for value in entry.evidence)}"
            )
    return "\n".join(lines) + "\n"


def _details(result: AccountingResult) -> dict[str, Any]:
    return {
        "functions": {
            "count": result.counts["functions"],
            "source_functions": {
                "added": len(result.source.added),
                "modified": len(result.source.modified),
                "deleted": len(result.source.deleted),
                "items": {
                    "added": [f"{path}:{name}" for path, name in result.source.added],
                    "modified": [
                        f"{path}:{name}" for path, name in result.source.modified
                    ],
                    "deleted": [
                        f"{path}:{name}" for path, name in result.source.deleted
                    ],
                },
                "per_file": result.source.per_file,
            },
            "feature_ids_added": result.features.added,
            "feature_descriptions_modified": result.features.description_modified,
            "feature_ids_removed": result.features.removed,
            "feature_other_fields_modified": result.features.other_modified,
        },
        "tests": {
            "count": result.counts["tests"],
            "test_cases": {
                "added": len(result.tests.added),
                "modified": len(result.tests.modified),
                "deleted": len(result.tests.deleted),
                "items": {
                    "added": [f"{path}:{name}" for path, name in result.tests.added],
                    "modified": [
                        f"{path}:{name}" for path, name in result.tests.modified
                    ],
                    "deleted": [
                        f"{path}:{name}" for path, name in result.tests.deleted
                    ],
                },
                "per_file": result.tests.per_file,
            },
            "fixtures": {
                "added": [
                    f"{path}:{name}" for path, name in result.tests.fixtures_added
                ],
                "modified": [
                    f"{path}:{name}" for path, name in result.tests.fixtures_modified
                ],
                "deleted": [
                    f"{path}:{name}" for path, name in result.tests.fixtures_deleted
                ],
                "files": result.tests.fixture_files,
            },
            "new_test_scripts": result.new_test_files,
            "changed_test_scripts": result.changed_test_files_without_delta,
            "scripts": result.scripts,
        },
        "config": {
            "count": result.counts["config"],
            "files": result.config.files,
            "groups": [
                {"name": name, "files": files} for name, files in result.config.groups
            ],
        },
        "docs": {
            "count": result.counts["docs"],
            "files": result.docs.files,
            "groups": [
                {"name": name, "files": files} for name, files in result.docs.groups
            ],
            "duplicates": [
                {"kept": kept, "duplicate": duplicate}
                for kept, duplicate in result.docs.duplicates
            ],
        },
        "actions": {
            "count": result.counts["actions"],
            "items": [action.to_dict() for action in result.actions],
        },
    }


def render_json(result: AccountingResult, lang: str = "zh") -> str:
    """Machine-readable payload (stable keys; no localized prose)."""
    payload = {
        "baseline": {
            "ref": result.baseline_ref,
            "commit": result.baseline_commit,
            "subject": result.baseline_subject,
            "build": result.baseline_build,
        },
        "target": {
            "commit": result.target_commit,
            "ref": result.target_ref,
            "mode": "commit" if result.target_ref else "worktree",
            "working_tree_dirty": result.target_dirty,
        },
        "scope": {
            "changed_files": len(result.changes),
            **{bucket: len(paths) for bucket, paths in result.buckets.items()},
        },
        "categories": _details(result),
        "dedup": {
            "moved_functions": [
                {"old": f"{op}:{on}", "new": f"{np}:{nn}"}
                for op, on, np, nn in result.source.moved
                + result.tests.moved
                + result.tests.fixtures_moved
            ],
            "format_only": [
                f"{path}:{name}"
                for path, name in result.source.format_only + result.tests.format_only
            ],
            "parametrize_only": [
                f"{path}:{name}" for path, name in sorted(result.tests.parametrize_only)
            ],
            "duplicate_actions": [
                action.to_dict() for action in result.duplicate_actions
            ],
            "duplicate_items": [
                {"kept": kept, "duplicate": duplicate}
                for kept, duplicate in result.duplicate_items
            ],
            "duplicate_docs": [
                {"kept": kept, "duplicate": duplicate}
                for kept, duplicate in result.docs.duplicates
            ],
        },
        "adjustments": [
            {"category": category, "delta": delta, "reason": reason}
            for category, delta, reason in result.adjustments
        ],
        "total": result.total,
        "items": [entry.to_dict() for entry in result.items],
        "manifest": result.from_manifest,
        "snapshot_fingerprint": result.fingerprint,
        "computed_build": result.computed_build,
        "adopted_build": result.adopted_build,
        "build_override_reason": result.build_override_reason,
        "warnings": result.warnings,
        "unclassified": result.buckets["other"],
        "excluded": result.buckets["excluded"],
    }
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def render_text(result: AccountingResult, lang: str = "zh") -> str:
    """Short terminal summary."""
    m = get_messages(lang)
    lines = [
        f"{m['label_functions']}: {result.counts['functions']}",
        f"{m['label_tests']}: {result.counts['tests']}",
        f"{m['label_config']}: {result.counts['config']}",
        f"{m['label_docs']}: {result.counts['docs']}",
        f"{m['label_actions']}: {result.counts['actions']}",
        f"{m['label_total']}: {result.total}",
        f"{m['summary_key_build']}: {result.baseline_build} + {result.total} = {result.computed_build}",
    ]
    if result.build_override_reason:
        lines.append(
            m["build_override_line"].format(
                computed=result.computed_build,
                adopted=result.adopted_build,
                reason=result.build_override_reason or "-",
            )
        )
    for entry in result.items:
        lines.append(
            f"{entry.status}: {entry.id} [{entry.rule}] {entry.reason}: {', '.join(entry.evidence)}"
        )
    return "\n".join(lines) + "\n"
