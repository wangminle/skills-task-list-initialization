"""Candidate review and validation for DOC-041 snapshots."""

from __future__ import annotations

import json
import unicodedata
from dataclasses import replace
from pathlib import Path
from typing import Any

from .config import BuildConfig
from .models import COMPLETED_ACTION_STATUSES, AccountingResult, ActionEntry, ScoreItem

CATEGORIES = {
    "functions": "code_feature",
    "tests": "test_script",
    "config": "config",
    "docs": "doc",
    "actions": "action",
}


class ManifestError(ValueError):
    pass


def item(
    category: str,
    kind: str,
    identity: str,
    title: str,
    change_type: str,
    rule: str,
    files: tuple[str, ...] = (),
    *,
    status: str = "included",
    reason: str = "",
    evidence: tuple[str, ...] = (),
    dedup_key: str = "",
) -> ScoreItem:
    ident = f"{kind}:{identity}"
    return ScoreItem(
        ident,
        CATEGORIES.get(category, category),
        kind,
        change_type,
        title,
        dedup_key or ident,
        status,
        f"DOC-041#{rule}",
        reason or rule,
        evidence or files,
        files,
    )


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise ManifestError(f"{path}: {exc}") from exc


def _mapping(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ManifestError(f"{label}: expected an object")
    return value


def _array(value: Any, label: str) -> list[Any]:
    if not isinstance(value, list):
        raise ManifestError(f"{label}: expected an array")
    return value


def _text(value: Any, label: str) -> str:
    if (
        not isinstance(value, str)
        or not value.strip()
        or any(
            char not in "\t\r\n" and unicodedata.category(char) in {"Cc", "Cf", "Cs"}
            for char in value
        )
    ):
        raise ManifestError(
            f"{label}: expected non-empty text without control characters"
        )
    return value.strip()


def _evidence(value: Any, label: str) -> tuple[str, ...]:
    if isinstance(value, str):
        value = [value]
    entries = tuple(_text(entry, label) for entry in _array(value, label))
    if not entries:
        raise ManifestError(f"{label}: evidence is required")
    return entries


def parse_actions(raw: Any, config: BuildConfig) -> list[ActionEntry]:
    catalog = {spec.id: spec for spec in config.action_catalog}
    if isinstance(raw, dict):
        raw = raw.get("actions")
    entries = []
    for record in _array(raw, "actions"):
        action = _mapping(record, "actions entry")
        ident = _text(action.get("process_id"), "action.process_id")
        if ident not in catalog:
            raise ManifestError(f"action {ident}: process is not in action_catalog")
        status = _text(action.get("status"), f"action {ident}.status")
        if status not in COMPLETED_ACTION_STATUSES:
            raise ManifestError(f"action {ident}: status must be completed or 已完成")
        evidence = _evidence(action.get("evidence"), f"action {ident}.evidence")
        note = action.get("note", "")
        if not isinstance(note, str):
            raise ManifestError(f"action {ident}.note: expected text")
        entries.append(ActionEntry(ident, catalog[ident].name, status, evidence, note))
    return entries


def action_candidates(
    actions: list[ActionEntry],
) -> tuple[list[ScoreItem], list[ActionEntry], list[ActionEntry]]:
    items, kept, repeated = [], [], []
    seen: dict[str, int] = {}
    for action in actions:
        ident = action.process_id
        sequence = seen.get(ident, 0)
        seen[ident] = sequence + 1
        (repeated if sequence else kept).append(action)
        items.append(
            item(
                "actions",
                "action-rerun" if sequence else "act",
                f"{ident}:{sequence}" if sequence else ident,
                action.name,
                "executed",
                "action-rerun" if sequence else "completed-process",
                evidence=action.evidence,
                status="excluded" if sequence else "included",
                dedup_key=f"act:{ident}",
            )
        )
    return items, kept, repeated


def snapshot(result: AccountingResult) -> dict[str, Any]:
    return {
        "baseline_commit": result.baseline_commit,
        "baseline_build": result.baseline_build,
        "target_commit": result.target_commit,
        "mode": "commit" if result.target_ref else "worktree",
        "fingerprint": result.fingerprint,
    }


def manifest_data(
    result: AccountingResult, actions: list[ActionEntry]
) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "snapshot": snapshot(result),
        "items": [
            entry.to_dict() for entry in result.items if entry.category != "action"
        ],
        "decisions": {},
        "groups": [],
        "splits": [],
        "features": [],
        "actions": [entry.to_dict() for entry in actions],
    }


def review(result: AccountingResult, raw: Any) -> list[ScoreItem]:
    manifest = _mapping(raw, "manifest")
    if (
        type(manifest.get("schema_version")) is not int
        or manifest["schema_version"] != 1
    ):
        raise ManifestError("manifest.schema_version must be 1")
    if manifest.get("snapshot") != snapshot(result):
        raise ManifestError("manifest snapshot or project rules changed; rerun scan")
    candidates = {entry.id: entry for entry in result.items}
    if manifest.get("items") != [entry.to_dict() for entry in candidates.values()]:
        raise ManifestError(
            "manifest.items must match scan output; use decisions, groups or splits"
        )
    for ident, record in _mapping(manifest.get("decisions", {}), "decisions").items():
        decision = _mapping(record, f"decision {ident}")
        current = candidates.get(ident)
        if current is None or current.status == "excluded":
            raise ManifestError(
                f"decision {ident}: unknown or automatically excluded candidate"
            )
        reason = _text(decision.get("reason"), f"decision {ident}.reason")
        status = decision.get("status")
        if status not in ("included", "excluded") or (
            status == "included" and current.category == "unclassified"
        ):
            raise ManifestError(f"decision {ident}: invalid status for this candidate")
        evidence = (
            _evidence(decision["evidence"], ident)
            if "evidence" in decision
            else current.evidence
        )
        candidates[ident] = replace(
            current, status=status, reason=reason, evidence=evidence
        )
    for record in _array(manifest.get("groups", []), "groups"):
        group = _mapping(record, "group")
        ident = _text(group.get("id"), "group.id")
        category = group.get("category")
        if category == "docs":
            category = "doc"
        if category not in ("config", "doc"):
            raise ManifestError(
                f"group {ident}: only config or doc groups are supported"
            )
        reason = _text(group.get("reason"), f"group {ident}.reason")
        refs = [
            _text(key, ident)
            for key in _array(group.get("items"), f"group {ident}.items")
        ]
        members = [candidates.get(key) for key in refs]
        if (
            len(set(refs)) != len(refs)
            or len(refs) < 2
            or any(
                member is None
                or member.status != "included"
                or member.category != category
                or member.kind.startswith("manifest-")
                for member in members
            )
        ):
            raise ManifestError(
                f"group {ident}: select distinct, included candidates from {category} once"
            )
        files = tuple(
            sorted({path for member in members if member for path in member.files})
        )
        evidence = _evidence(group["evidence"], ident) if "evidence" in group else files
        entry = item(
            category,
            "manifest-group",
            ident,
            ident,
            "group",
            "confirmed-group",
            files,
            reason=reason,
            evidence=evidence,
        )
        if entry.id in candidates:
            raise ManifestError(f"duplicate group: {ident}")
        candidates[entry.id] = entry
        for member in members:
            candidates[member.id] = replace(
                member,
                status="excluded",
                reason=f"{reason} → {entry.id}",
                dedup_key=entry.dedup_key,
            )
    for record in _array(manifest.get("splits", []), "splits"):
        split = _mapping(record, "split")
        ident = _text(split.get("item"), "split.item")
        current = candidates.get(ident)
        if (
            current is None
            or current.status != "included"
            or current.kind != "cfg"
            or len(current.files) != 1
            or current.change_type == "group"
        ):
            raise ManifestError(
                f"split {ident}: select an included, ungrouped single-file config item"
            )
        parts = _array(split.get("parts"), f"split {ident}.parts")
        if len(parts) < 2:
            raise ManifestError(
                f"split {ident}: expected at least two independent settings"
            )
        seen_evidence = set()
        for record_part in parts:
            part = _mapping(record_part, f"split {ident}.part")
            name = _text(part.get("id"), "split part.id")
            reason = _text(part.get("reason"), f"split {name}.reason")
            evidence = _evidence(part.get("evidence"), f"split {name}.evidence")
            entry = item(
                "config",
                "manifest-split",
                json.dumps([ident, name]),
                name,
                current.change_type,
                "independent-setting",
                current.files,
                reason=reason,
                evidence=evidence,
            )
            if entry.id in candidates or seen_evidence.intersection(evidence):
                raise ManifestError(f"split {ident}: duplicate part or evidence")
            seen_evidence.update(evidence)
            candidates[entry.id] = entry
        candidates[ident] = replace(
            current, status="excluded", reason="replaced by independent settings"
        )
    for record in _array(manifest.get("features", []), "features"):
        feature = _mapping(record, "feature")
        ident = _text(feature.get("id"), "feature.id")
        reference = _text(feature.get("item"), f"feature {ident}.item")
        current = candidates.get(reference)
        if (
            current is None
            or current.status != "needs_review"
            or current.category not in ("unclassified", "code_feature")
            or (current.change_type == "deleted" and not result.count_deleted)
        ):
            raise ManifestError(
                f"feature {ident}: select an unresolved code or unclassified candidate once"
            )
        reason = _text(feature.get("reason"), f"feature {ident}.reason")
        evidence = _evidence(feature.get("evidence"), f"feature {ident}.evidence")
        entry = item(
            "functions",
            "manifest-feature",
            ident,
            ident,
            current.change_type,
            "independent-feature",
            current.files,
            reason=reason,
            evidence=evidence,
        )
        if entry.id in candidates:
            raise ManifestError(f"duplicate feature: {ident}")
        candidates[entry.id] = entry
        candidates[reference] = replace(
            current,
            status="excluded",
            reason=f"{reason} → {entry.id}",
            dedup_key=entry.dedup_key,
        )
    return list(candidates.values())


def manifest_snapshot(raw: Any) -> dict[str, Any]:
    manifest = _mapping(raw, "manifest")
    if (
        type(manifest.get("schema_version")) is not int
        or manifest["schema_version"] != 1
    ):
        raise ManifestError("manifest.schema_version must be 1")
    data = _mapping(manifest.get("snapshot"), "manifest.snapshot")
    for key in ("baseline_commit", "target_commit"):
        commit = data.get(key)
        if (
            not isinstance(commit, str)
            or len(commit) not in (40, 64)
            or any(char not in "0123456789abcdef" for char in commit)
        ):
            raise ManifestError(f"manifest.snapshot.{key}: expected a full commit SHA")
    if (
        data.get("mode") not in ("commit", "worktree")
        or type(data.get("baseline_build")) is not int
        or data["baseline_build"] < 0
    ):
        raise ManifestError("manifest.snapshot: invalid mode or baseline Build")
    return data
