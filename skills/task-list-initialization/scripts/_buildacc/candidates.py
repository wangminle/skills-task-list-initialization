"""Convert counter observations into the single DOC-041 scoring inventory."""

from __future__ import annotations

from pathlib import Path

from .manifest import item
from .models import AccountingResult, ScoreItem

CHANGE_TYPES = {"A": "added", "D": "deleted"}


def candidates(result: AccountingResult) -> list[ScoreItem]:
    items: list[ScoreItem] = []
    changes = {change.path: change for change in result.changes}

    def file_item(category, kind, path, rule, status="included"):
        change = changes[path]
        return item(
            category,
            kind,
            path,
            path,
            CHANGE_TYPES.get(change.status, "modified"),
            rule,
            (path,),
            status=status,
        )

    def symbols(category, kind, added, modified, deleted):
        for change_type, entries in (
            ("added", added),
            ("modified", modified),
            ("deleted", deleted),
        ):
            for path, name in entries:
                key = f"{path}:{name}"
                excluded = change_type == "deleted" and not result.count_deleted
                items.append(
                    item(
                        category,
                        kind,
                        key,
                        key,
                        change_type,
                        "deletion-disabled" if excluded else "semantic-diff",
                        (path,),
                        status="excluded" if excluded else "included",
                        evidence=(key,),
                    )
                )

    def ignored_symbols(category, kind, entries, rule):
        for path, name in entries:
            key = f"{path}:{name}"
            items.append(
                item(
                    category,
                    f"{kind}-{rule}",
                    key,
                    key,
                    "modified",
                    rule,
                    (path,),
                    status="excluded",
                    evidence=(key,),
                )
            )

    def moves(category, kind, entries):
        for old_path, old_name, new_path, new_name in entries:
            old_key, new_key = f"{old_path}:{old_name}", f"{new_path}:{new_name}"
            items.append(
                item(
                    category,
                    f"{kind}-move",
                    new_key,
                    f"{old_key} → {new_key}",
                    "modified",
                    "pure-move-or-rename",
                    tuple(dict.fromkeys((old_path, new_path))),
                    status="excluded",
                    evidence=(old_key, new_key),
                )
            )

    source, tests, features = result.source, result.tests, result.features
    for category, kind, lists, moved, formats in (
        (
            "functions",
            "fn",
            (source.added, source.modified, source.deleted),
            source.moved,
            source.format_only,
        ),
        (
            "tests",
            "test",
            (tests.added, tests.modified, tests.deleted),
            tests.moved,
            tests.format_only,
        ),
        (
            "tests",
            "fixture",
            (tests.fixtures_added, tests.fixtures_modified, tests.fixtures_deleted),
            tests.fixtures_moved,
            tests.fixtures_format_only,
        ),
    ):
        symbols(category, kind, *lists)
        moves(category, kind, moved)
        ignored_symbols(category, kind, formats, "format-only")
    ignored_symbols("tests", "test", sorted(tests.parametrize_only), "parametrize-only")

    if features.path:
        symbols(
            "functions",
            "feature",
            [(features.path, name) for name in features.added],
            [
                (features.path, name)
                for name in features.description_modified + features.other_modified
            ],
            [
                (features.baseline_path or features.path, name)
                for name in features.removed
            ],
        )

    for category, kind, paths in (
        ("tests", "script", result.scripts),
        (
            "tests",
            "test-helper",
            sorted(
                set(result.new_test_files + result.changed_test_files_without_delta)
            ),
        ),
        ("tests", "fixture-data", tests.fixture_files),
    ):
        for path in paths:
            excluded = changes[path].status == "D" and not result.count_deleted
            items.append(
                file_item(
                    category,
                    kind,
                    path,
                    "deletion-disabled" if excluded else kind,
                    "excluded" if excluded else "included",
                )
            )

    for category, kind, data in (
        ("config", "cfg", result.config),
        ("docs", "doc", result.docs),
    ):
        for name, files in data.groups:
            if len(files) == 1 and name == files[0]:
                items.append(file_item(category, kind, files[0], "substantive-file"))
                continue
            kept = item(
                category,
                f"{kind}-group",
                files[0],
                name,
                "group",
                "project-or-content-group",
                tuple(files),
            )
            items.append(kept)
            for path in files:
                items.append(
                    item(
                        category,
                        kind,
                        path,
                        path,
                        CHANGE_TYPES.get(changes[path].status, "modified"),
                        "group-member",
                        (path,),
                        status="excluded",
                        dedup_key=kept.dedup_key,
                    )
                )

    for category, kind, formats, moved in (
        ("tests", "script", result.scripts_format_only, result.scripts_moved),
        (
            "tests",
            "fixture-data",
            tests.fixture_files_format_only,
            tests.fixture_files_moved,
        ),
        ("tests", "test-helper", [], tests.helper_moved),
        ("config", "cfg", result.config.format_only, result.config.moved),
        ("docs", "doc", result.docs.format_only, result.docs.moved),
    ):
        for path in formats:
            items.append(
                file_item(category, f"{kind}-format", path, "format-only", "excluded")
            )
        moves(
            category,
            kind,
            [(old, Path(old).name, new, Path(new).name) for old, new in moved],
        )

    for path in tests.vitest_review:
        disabled = changes[path].status == "D" and not result.count_deleted
        items.append(
            file_item(
                "tests",
                "vitest-review",
                path,
                "deletion-disabled" if disabled else "vitest-unresolved",
                "excluded" if disabled else "needs_review",
            )
        )

    for path, change_type in source.residual_files:
        disabled = change_type == "deleted" and not result.count_deleted
        items.append(
            item(
                "functions",
                "source-residual",
                path,
                path,
                change_type,
                "deletion-disabled" if disabled else "independent-module-change",
                (path,),
                status="excluded" if disabled else "needs_review",
            )
        )

    for original, duplicate in result.docs.duplicates:
        if original not in result.docs.files:
            items.append(
                item(
                    "docs",
                    "doc",
                    duplicate,
                    duplicate,
                    "added",
                    "unchanged-document-copy",
                    (duplicate,),
                    status="excluded",
                    evidence=(original, duplicate),
                    dedup_key=f"doc:{original}",
                )
            )

    covered = {path for entry in items for path in entry.files}
    if features.path and features.baseline_path in covered:
        covered.add(features.path)
    for bucket, category in (
        ("excluded", "excluded"),
        ("other", "unclassified"),
        ("source", "functions"),
        ("test", "tests"),
        ("feature_registry", "functions"),
    ):
        for path in result.buckets[bucket]:
            if path in covered and bucket not in {"excluded", "other"}:
                continue
            change = changes[path]
            if bucket == "excluded":
                rule, status = "excluded-path", "excluded"
            elif (
                change.status == "D" and bucket != "other" and not result.count_deleted
            ):
                rule, status = "deletion-disabled", "excluded"
            elif change.status == "R" and change.similarity == 100:
                rule, status = "pure-move-or-rename", "excluded"
            elif path in tests.format_files or path in source.format_files:
                rule, status = "format-only", "excluded"
            else:
                rule, status = (
                    "unclassified" if bucket == "other" else "unresolved-file",
                    "needs_review",
                )
            items.append(file_item(category, f"{bucket}-file", path, rule, status))
    return sorted(items, key=lambda entry: (entry.category, entry.id))
