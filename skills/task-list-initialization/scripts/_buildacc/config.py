"""Configuration model for DOC-041 Build accounting.

The CLI is config-driven: every repository may keep a ``build-accounting.json``
(or pass flags) to define file buckets, config/doc deduplication groups,
allowed execution processes (``action_catalog``), and an optional feature
registry.

Glob semantics match ``fleet``: ``*`` crosses path separators, and a leading
``**/`` matches zero or more directories so ``**/*.py`` matches both ``a.py``
and ``pkg/a.py``.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

__all__ = [
    "ActionSpec",
    "BuildConfig",
    "ConfigError",
    "FeatureRegistryConfig",
    "GlobGroup",
    "classify",
    "load_config",
    "matches",
]


class ConfigError(ValueError):
    """Raised when a config file or flag combination is unusable."""


DEFAULT_SOURCE_GLOBS = (
    "**/*.py",
    "**/*.js",
    "**/*.jsx",
    "**/*.mjs",
    "**/*.cjs",
    "**/*.ts",
    "**/*.tsx",
    "**/*.go",
    "**/*.rs",
    "**/*.java",
    "**/*.kt",
    "**/*.cs",
    "**/*.rb",
    "**/*.php",
)
VITEST_TEST_GLOBS = tuple(
    f"**/*.{label}.{suffix}"
    for label in ("test", "spec")
    for suffix in ("js", "jsx", "mjs", "cjs", "ts", "tsx", "mts", "cts")
)
DEFAULT_TEST_GLOBS = (
    "**/test_*.py",
    "**/*_test.py",
    "**/conftest.py",
) + VITEST_TEST_GLOBS
DEFAULT_FIXTURE_GLOBS = (
    "**/tests/fixtures/**",
    "**/test/fixtures/**",
)
DEFAULT_SCRIPT_GLOBS = (
    "**/run_*.py",
    "**/tools/**/*.py",
    "**/scripts/__init__.py",
    "**/tests/**/helpers.py",
    "**/tests/**/helper*.py",
)
DEFAULT_CONFIG_GLOBS = (
    "**/pyproject.toml",
    "**/setup.cfg",
    "**/tox.ini",
    "**/pytest.ini",
    "**/requirements*.txt",
    "**/package.json",
    "**/tsconfig*.json",
    "**/.claude/settings*.json",
    "**/VERSION",
    "**/Makefile",
    "**/Dockerfile",
    "**/.gitignore",
    "**/*.toml",
    "**/*.ini",
    "**/*.cfg",
    "**/*.yaml",
    "**/*.yml",
)
DEFAULT_DOC_GLOBS = (
    "**/*.md",
    "**/*.svg",
    "**/*.rst",
)
MANDATORY_EXCLUDE_GLOBS = (
    "task-list.md",
    "**/task-list.md",
    "task-list-archive-*.md",
    "**/task-list-archive-*.md",
    "task-list*.bak",
    "**/task-list*.bak",
    "*sync-conflict*",
    "**/*sync-conflict*",
    "*冲突*",
    "**/*冲突*",
    "*.lock",
    "**/*.lock",
    "package-lock.json",
    "**/package-lock.json",
    "pnpm-lock.yaml",
    "**/pnpm-lock.yaml",
    "**/npm-shrinkwrap.json",
    "**/bun.lockb",
    "**/go.sum",
    "**/packages.lock.json",
    "**/flake.lock",
    ".git/**",
    "**/.git/**",
)
DEFAULT_EXCLUDE_GLOBS = MANDATORY_EXCLUDE_GLOBS + (
    "__pycache__/**",
    "**/__pycache__/**",
    ".pytest_cache/**",
    "**/.pytest_cache/**",
    ".ruff_cache/**",
    "**/.ruff_cache/**",
    "tests/results/**",
    "**/tests/results/**",
    "experiments/**",
    "**/experiments/**",
    "node_modules/**",
    "**/node_modules/**",
    ".venv/**",
    "**/.venv/**",
    "venv/**",
    "**/venv/**",
    "dist/**",
    "**/dist/**",
    "build/**",
    "**/build/**",
    ".coverage",
    "**/.coverage*",
    ".DS_Store",
    "**/.DS_Store",
)


@dataclass(frozen=True)
class FeatureRegistryConfig:
    """Where feature IDs and their descriptions live in a project."""

    path: str
    list_key: str | None = "features"
    id_field: str = "id"
    description_field: str = "description"


@dataclass(frozen=True)
class GlobGroup:
    """A project-defined dedup group (one Build point for every match).

    DOC-041: a version value synced to several positions counts once, and a
    flow description + diagram + navigation with the same content counts once.
    When ``cross_bucket`` is ``True`` on a config group, matching files are
    pulled from any non-excluded bucket (e.g. ``VERSION`` + ``README.md`` +
    ``SKILL.md``) into that single config dedup item.
    """

    name: str
    globs: tuple[str, ...]
    cross_bucket: bool = False
    line_patterns: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ActionSpec:
    """One project-approved execution process eligible for DOC-041 scoring."""

    id: str
    name: str
    description: str = ""
    require_evidence: bool = True


@dataclass(frozen=True)
class BuildConfig:
    """Everything the counters and manifest validator need."""

    baseline_ref: str = "HEAD"
    target_ref: str | None = None
    baseline_build: int | None = None
    source_globs: tuple[str, ...] = DEFAULT_SOURCE_GLOBS
    test_globs: tuple[str, ...] = DEFAULT_TEST_GLOBS
    fixture_globs: tuple[str, ...] = DEFAULT_FIXTURE_GLOBS
    script_globs: tuple[str, ...] = DEFAULT_SCRIPT_GLOBS
    config_globs: tuple[str, ...] = DEFAULT_CONFIG_GLOBS
    doc_globs: tuple[str, ...] = DEFAULT_DOC_GLOBS
    exclude_globs: tuple[str, ...] = DEFAULT_EXCLUDE_GLOBS
    feature_registry: FeatureRegistryConfig | None = None
    config_groups: tuple[GlobGroup, ...] = ()
    doc_groups: tuple[GlobGroup, ...] = ()
    action_catalog: tuple[ActionSpec, ...] = ()
    require_action_catalog: bool = False
    count_feature_registry_as_doc: bool = False
    count_new_test_file_as_script: bool = False
    count_deleted_functions: bool = True
    test_name_prefix: str = "test_"
    max_file_bytes: int = 4 * 1024 * 1024
    include_untracked: bool = True
    generic_function_patterns: dict[str, str] = field(default_factory=dict)
    generic_block_styles: dict[str, str] = field(default_factory=dict)


def _as_str_tuple(value: Any, key: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    if not isinstance(value, (list, tuple)) or not all(
        isinstance(item, str) for item in value
    ):
        raise ConfigError(f"config key {key!r} must be a string or a list of strings")
    return tuple(value)


def _feature_registry(value: Any) -> FeatureRegistryConfig | None:
    if value is None or value is False:
        return None
    if isinstance(value, str):
        return FeatureRegistryConfig(path=value)
    if not isinstance(value, dict):
        raise ConfigError("config key 'feature_registry' must be a path or an object")
    path = value.get("path")
    if not isinstance(path, str) or not path:
        raise ConfigError(
            "config key 'feature_registry.path' must be a non-empty string"
        )
    list_key = value.get("list_key", "features")
    if list_key is not None and not isinstance(list_key, str):
        raise ConfigError(
            "config key 'feature_registry.list_key' must be a string or null"
        )
    return FeatureRegistryConfig(
        path=path,
        list_key=list_key,
        id_field=str(value.get("id_field", "id")),
        description_field=str(value.get("description_field", "description")),
    )


def _string_map(value: Any, key: str) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in value.items()
    ):
        raise ConfigError(f"config key {key!r} must be an object of strings")
    return dict(value)


def _groups(value: Any, key: str) -> tuple[GlobGroup, ...]:
    if value is None:
        return ()
    if not isinstance(value, list):
        raise ConfigError(f"config key {key!r} must be a list of groups")
    groups: list[GlobGroup] = []
    names: set[str] = set()
    selectors: dict[str, str] = {}
    for entry in value:
        if not isinstance(entry, dict):
            raise ConfigError(f"config key {key!r} entries must be objects")
        name = entry.get("name")
        globs = entry.get("globs")
        if not isinstance(name, str) or not name.strip():
            raise ConfigError(f"config key {key!r} entry needs a non-empty 'name'")
        name = name.strip()
        if name in names:
            raise ConfigError(f"config key {key!r} has duplicate group name {name!r}")
        names.add(name)
        patterns = _string_map(entry.get("line_patterns"), f"{key}.line_patterns")
        globs = _as_str_tuple(globs, f"{key}.globs")
        if patterns and (key != "config_groups" or not entry.get("cross_bucket")):
            raise ConfigError("line_patterns requires a cross_bucket config group")
        for path, pattern in patterns.items():
            if not matches(path, globs) or not pattern:
                raise ConfigError(
                    f"line_patterns path must match the group globs: {path}"
                )
            if selectors.setdefault(path, pattern) != pattern:
                raise ConfigError(
                    f"conflicting line_patterns for {path}; use manifest splits"
                )
            try:
                re.compile(pattern)
            except re.error as exc:
                raise ConfigError(
                    f"invalid line_patterns regex for {path}: {exc}"
                ) from exc
        groups.append(
            GlobGroup(
                name=name,
                globs=globs,
                cross_bucket=bool(entry.get("cross_bucket", False)),
                line_patterns=patterns,
            )
        )
    return tuple(groups)


def _action_catalog(value: Any) -> tuple[ActionSpec, ...]:
    if value is None:
        return ()
    if not isinstance(value, list):
        raise ConfigError("config key 'action_catalog' must be a list of action specs")
    specs: list[ActionSpec] = []
    for entry in value:
        if isinstance(entry, str) and entry.strip():
            ident = entry.strip()
            specs.append(ActionSpec(id=ident, name=ident))
            continue
        if not isinstance(entry, dict):
            raise ConfigError(
                "config key 'action_catalog' entries must be strings or objects"
            )
        ident = entry.get("id") or entry.get("process_id") or entry.get("name")
        if not isinstance(ident, str) or not ident.strip():
            raise ConfigError(
                "config key 'action_catalog' entry needs a non-empty 'id'"
            )
        name = entry.get("name") or ident
        if not isinstance(name, str) or not name.strip():
            raise ConfigError(
                "config key 'action_catalog' entry 'name' must be a string"
            )
        specs.append(
            ActionSpec(
                id=ident.strip(),
                name=name.strip(),
                description=str(entry.get("description", "")),
                require_evidence=bool(entry.get("require_evidence", True)),
            )
        )
    if len({spec.id for spec in specs}) != len(specs):
        raise ConfigError("action_catalog contains duplicate process IDs")
    return tuple(specs)


def load_config(
    path: str | Path | None, warnings: list[str] | None = None
) -> BuildConfig:
    """Load a JSON config file, layering it over the defaults."""
    if path is None:
        return BuildConfig()
    config_path = Path(path)
    if not config_path.is_file():
        raise ConfigError(f"config_missing\x00{config_path}")
    try:
        raw = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ConfigError(f"config_invalid\x00{config_path}\x00{exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError(
            f"config_invalid\x00{config_path}\x00top-level must be an object"
        )

    known = {
        "baseline_ref",
        "target_ref",
        "baseline_build",
        "source_globs",
        "test_globs",
        "fixture_globs",
        "script_globs",
        "config_globs",
        "doc_globs",
        "exclude_globs",
        "feature_registry",
        "config_groups",
        "doc_groups",
        "action_catalog",
        "require_action_catalog",
        "count_feature_registry_as_doc",
        "count_new_test_file_as_script",
        "count_deleted_functions",
        "test_name_prefix",
        "max_file_bytes",
        "include_untracked",
        "generic_function_patterns",
        "generic_block_styles",
    }
    if warnings is not None:
        for key in raw:
            if key not in known:
                warnings.append(f"config_unknown_key:{key}")

    baseline_build = raw.get("baseline_build")
    if baseline_build is not None and (
        type(baseline_build) is not int or baseline_build < 0
    ):
        raise ConfigError(
            "config key 'baseline_build' must be a non-negative integer or null"
        )

    target_ref = raw.get("target_ref")
    if target_ref is not None and (
        not isinstance(target_ref, str) or not target_ref.strip()
    ):
        raise ConfigError("config key 'target_ref' must be a non-empty string or null")

    max_file_bytes = raw.get("max_file_bytes", BuildConfig.max_file_bytes)
    if (
        not isinstance(max_file_bytes, int)
        or isinstance(max_file_bytes, bool)
        or max_file_bytes <= 0
    ):
        raise ConfigError("config key 'max_file_bytes' must be a positive integer")

    patterns = _string_map(
        raw.get("generic_function_patterns"), "generic_function_patterns"
    )
    for suffix, pattern in patterns.items():
        try:
            compiled = re.compile(pattern, re.MULTILINE)
        except (re.error, OverflowError, RecursionError) as exc:
            raise ConfigError(
                f"config_invalid\x00{config_path}\x00generic_function_patterns[{suffix!r}]: {exc}"
            ) from exc
        if not compiled.groups:
            raise ConfigError(
                f"config_invalid\x00{config_path}\x00generic_function_patterns[{suffix!r}]: expected a name capture group"
            )

    return BuildConfig(
        baseline_ref=str(raw.get("baseline_ref", "HEAD")),
        target_ref=target_ref.strip() if isinstance(target_ref, str) else None,
        baseline_build=baseline_build,
        source_globs=_as_str_tuple(
            raw.get("source_globs", DEFAULT_SOURCE_GLOBS), "source_globs"
        ),
        test_globs=_as_str_tuple(
            raw.get("test_globs", DEFAULT_TEST_GLOBS), "test_globs"
        ),
        fixture_globs=_as_str_tuple(
            raw.get("fixture_globs", DEFAULT_FIXTURE_GLOBS), "fixture_globs"
        ),
        script_globs=_as_str_tuple(
            raw.get("script_globs", DEFAULT_SCRIPT_GLOBS), "script_globs"
        ),
        config_globs=_as_str_tuple(
            raw.get("config_globs", DEFAULT_CONFIG_GLOBS), "config_globs"
        ),
        doc_globs=_as_str_tuple(raw.get("doc_globs", DEFAULT_DOC_GLOBS), "doc_globs"),
        exclude_globs=_as_str_tuple(
            raw.get("exclude_globs", DEFAULT_EXCLUDE_GLOBS), "exclude_globs"
        ),
        feature_registry=_feature_registry(raw.get("feature_registry")),
        config_groups=_groups(raw.get("config_groups"), "config_groups"),
        doc_groups=_groups(raw.get("doc_groups"), "doc_groups"),
        action_catalog=_action_catalog(raw.get("action_catalog")),
        require_action_catalog=bool(raw.get("require_action_catalog", False)),
        count_feature_registry_as_doc=bool(
            raw.get("count_feature_registry_as_doc", False)
        ),
        count_new_test_file_as_script=bool(
            raw.get("count_new_test_file_as_script", False)
        ),
        count_deleted_functions=bool(raw.get("count_deleted_functions", True)),
        test_name_prefix=str(raw.get("test_name_prefix", "test_")),
        max_file_bytes=max_file_bytes,
        include_untracked=bool(raw.get("include_untracked", True)),
        generic_function_patterns=patterns,
        generic_block_styles=_string_map(
            raw.get("generic_block_styles"), "generic_block_styles"
        ),
    )


@lru_cache(maxsize=512)
def _compile_glob(pattern: str) -> re.Pattern[str]:
    """Translate a fleet-style glob to a regex."""
    out: list[str] = ["^"]
    index = 0
    while index < len(pattern):
        if pattern.startswith("**/", index):
            out.append("(?:.*/)?")
            index += 3
        elif pattern.startswith("**", index):
            out.append(".*")
            index += 2
        elif pattern[index] == "*":
            out.append(".*")
            index += 1
        elif pattern[index] == "?":
            out.append(".")
            index += 1
        else:
            out.append(re.escape(pattern[index]))
            index += 1
    out.append("$")
    return re.compile("".join(out), re.DOTALL)


def matches(path: str, patterns: tuple[str, ...] | list[str]) -> bool:
    """True when ``path`` (repo-relative POSIX) matches any glob."""
    return any(_compile_glob(pattern).match(path) for pattern in patterns)


def classify(path: str, config: BuildConfig) -> str | None:
    """Bucket a changed file.

    Returns ``None`` for excluded files, otherwise one of ``source``, ``test``,
    ``fixture``, ``script``, ``config``, ``doc``, ``feature_registry`` or
    ``other``.  Precedence: exclude -> cross-bucket config_groups ->
    feature_registry -> fixture -> test -> script -> config -> doc -> source ->
    other.
    """
    if matches(path, MANDATORY_EXCLUDE_GLOBS) or matches(path, config.exclude_globs):
        return None
    for group in config.config_groups:
        if (
            group.cross_bucket
            and path not in group.line_patterns
            and matches(path, group.globs)
        ):
            return "config"
    if config.feature_registry is not None and path == config.feature_registry.path:
        return "feature_registry"
    if matches(path, config.fixture_globs):
        return "fixture"
    if matches(path, config.test_globs):
        return "test"
    if matches(path, config.script_globs):
        return "script"
    if matches(path, config.config_globs):
        return "config"
    if matches(path, config.doc_globs):
        return "doc"
    if matches(path, config.source_globs):
        return "source"
    return "other"
