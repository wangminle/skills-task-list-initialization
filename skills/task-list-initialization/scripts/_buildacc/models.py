"""Core data models for DOC-041 Build accounting.

Every scored point, deduplicated/excluded item, and review candidate is
represented as a structured :class:`ScoreItem` so the CLI can explain the exact
rule and evidence behind every single point -- both in direct mode and in the
two-stage ``scan`` -> confirmed manifest -> ``count`` workflow.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .gitio import Change

__all__ = [
    "AccountingResult",
    "ActionEntry",
    "CATEGORY_ORDER",
    "COMPLETED_ACTION_STATUSES",
    "ConfigDelta",
    "DocDelta",
    "FeatureDelta",
    "ITEM_STATUSES",
    "ScoreItem",
    "SourceDelta",
    "TestDelta",
]

CATEGORY_ORDER = ("functions", "tests", "config", "docs", "actions")

ITEM_STATUSES = frozenset({"included", "excluded", "needs_review"})

COMPLETED_ACTION_STATUSES = frozenset({"completed", "已完成"})


@dataclass(frozen=True)
class ActionEntry:
    """A structured execution-process record (DOC-041 category 5)."""

    process_id: str
    name: str
    status: str = "completed"
    evidence: tuple[str, ...] = ()
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "process_id": self.process_id,
            "name": self.name,
            "status": self.status,
            "evidence": list(self.evidence),
            "note": self.note,
        }


@dataclass(frozen=True)
class ScoreItem:
    """One auditable scoring or exclusion entry with rule and evidence."""

    id: str
    category: str
    kind: str
    change_type: str
    title: str
    dedup_key: str
    status: str = "included"
    rule: str = ""
    reason: str = ""
    evidence: tuple[str, ...] = ()
    files: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "category": self.category,
            "kind": self.kind,
            "change_type": self.change_type,
            "title": self.title,
            "dedup_key": self.dedup_key,
            "status": self.status,
            "rule": self.rule,
            "reason": self.reason,
            "evidence": list(self.evidence),
            "files": list(self.files),
        }


@dataclass
class SourceDelta:
    added: list[tuple[str, str]] = field(default_factory=list)
    modified: list[tuple[str, str]] = field(default_factory=list)
    deleted: list[tuple[str, str]] = field(default_factory=list)
    moved: list[tuple[str, str, str, str]] = field(default_factory=list)
    format_only: list[tuple[str, str]] = field(default_factory=list)
    per_file: dict[str, dict[str, int]] = field(default_factory=dict)
    unparsed: list[str] = field(default_factory=list)
    format_files: list[str] = field(default_factory=list)
    residual_files: list[tuple[str, str]] = field(default_factory=list)

    @property
    def counted(self) -> int:
        return len(self.added) + len(self.modified)


@dataclass
class TestDelta:
    added: list[tuple[str, str]] = field(default_factory=list)
    modified: list[tuple[str, str]] = field(default_factory=list)
    deleted: list[tuple[str, str]] = field(default_factory=list)
    moved: list[tuple[str, str, str, str]] = field(default_factory=list)
    format_only: list[tuple[str, str]] = field(default_factory=list)
    parametrize_only: list[tuple[str, str]] = field(default_factory=list)
    vitest_review: list[str] = field(default_factory=list)
    fixtures_added: list[tuple[str, str]] = field(default_factory=list)
    fixtures_modified: list[tuple[str, str]] = field(default_factory=list)
    fixtures_deleted: list[tuple[str, str]] = field(default_factory=list)
    fixtures_moved: list[tuple[str, str, str, str]] = field(default_factory=list)
    fixtures_format_only: list[tuple[str, str]] = field(default_factory=list)
    fixture_files: list[str] = field(default_factory=list)
    fixture_files_format_only: list[str] = field(default_factory=list)
    fixture_files_moved: list[tuple[str, str]] = field(default_factory=list)
    helper_moved: list[tuple[str, str]] = field(default_factory=list)
    per_file: dict[str, dict[str, int]] = field(default_factory=dict)
    new_test_files: list[str] = field(default_factory=list)
    changed_test_files_without_delta: list[str] = field(default_factory=list)
    unparsed: list[str] = field(default_factory=list)
    format_files: list[str] = field(default_factory=list)

    @property
    def counted(self) -> int:
        return (
            len(self.added)
            + len(self.modified)
            + len(self.fixtures_added)
            + len(self.fixtures_modified)
        )


@dataclass
class ConfigDelta:
    files: list[str] = field(default_factory=list)
    groups: list[tuple[str, list[str]]] = field(default_factory=list)
    format_only: list[str] = field(default_factory=list)
    moved: list[tuple[str, str]] = field(default_factory=list)
    count: int = 0


@dataclass
class DocDelta:
    files: list[str] = field(default_factory=list)
    groups: list[tuple[str, list[str]]] = field(default_factory=list)
    duplicates: list[tuple[str, str]] = field(default_factory=list)
    format_only: list[str] = field(default_factory=list)
    moved: list[tuple[str, str]] = field(default_factory=list)
    count: int = 0


@dataclass
class FeatureDelta:
    path: str | None = None
    baseline_path: str | None = None
    available: bool = False
    added: list[str] = field(default_factory=list)
    description_modified: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    other_modified: list[str] = field(default_factory=list)

    @property
    def counted(self) -> int:
        return len(self.added) + len(self.description_modified)


@dataclass
class AccountingResult:
    baseline_ref: str
    baseline_commit: str
    baseline_subject: str
    baseline_build: int
    target_ref: str | None
    target_commit: str
    target_dirty: bool
    changes: list[Change]
    buckets: dict[str, list[str]]
    source: SourceDelta
    tests: TestDelta
    features: FeatureDelta
    config: ConfigDelta
    scripts: list[str]
    scripts_format_only: list[str]
    scripts_moved: list[tuple[str, str]]
    new_test_files: list[str]
    changed_test_files_without_delta: list[str]
    docs: DocDelta
    actions: list[ActionEntry]
    duplicate_actions: list[ActionEntry]
    items: list[ScoreItem]
    excluded_items: list[ScoreItem]
    duplicate_items: list[tuple[str, str]]
    adjustments: list[tuple[str, int, str]]
    warnings: list[str]
    counts: dict[str, int]
    total: int
    computed_build: int
    adopted_build: int
    build_override_reason: str
    count_deleted: bool = True
    from_manifest: str | None = None
    fingerprint: str = ""
