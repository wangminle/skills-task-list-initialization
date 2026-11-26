"""Command-line interface for Build accounting.

Resolve and scan a Git interval, optionally review a manifest, and report the
five DOC-041 categories without writing the task ledger.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import sys
import tempfile
from pathlib import Path

from .config import BuildConfig, ConfigError, load_config
from .counters import (
    AccountingError,
    build_from_subject,
    compute,
    parse_adjustments,
    snapshot_fingerprint,
)
from .gitio import (
    GitError,
    baseline_subject,
    changed_entries,
    head_commit,
    is_dirty,
    is_git_metadata,
    repo_root,
    resolve_ref,
    tracked_path,
)
from .locales import get_messages
from .manifest import (
    ManifestError,
    manifest_data,
    manifest_snapshot,
    parse_actions,
    read_json,
)
from .report import render_json, render_markdown, render_text

__all__ = ["build_parser", "main"]


def _nonnegative_build(value: str) -> int:
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Build 号必须是非负整数") from exc
    if number < 0:
        raise argparse.ArgumentTypeError("Build 号必须是非负整数")
    return number


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "按 DOC-041 核算 Build：代码与功能、测试与脚本、配置、文档、重要执行动作"
        )
    )
    parser.add_argument(
        "mode",
        choices=["scan", "count"],
        nargs="?",
        default="count",
        help="扫描候选或汇总计分",
    )
    parser.add_argument("--repo", default=".", help="Git 仓库路径（默认当前目录）")
    parser.add_argument(
        "--baseline",
        default=None,
        help="基线 Git 引用（默认取配置的 baseline_ref，否则 HEAD）",
    )
    parser.add_argument("--target", help="固定目标 Git 引用（默认工作区）")
    parser.add_argument("--manifest", help="由 scan 导出的待确认清单（count 使用）")
    parser.add_argument(
        "--output", help="候选清单输出路径（scan 使用，省略时输出到终端）"
    )
    parser.add_argument(
        "--baseline-build",
        type=_nonnegative_build,
        default=None,
        help="基线 Build 号（默认从基线提交标题的 Build<数字> 解析）",
    )
    parser.add_argument("--config", help="配置 JSON 路径（build-accounting.json）")
    parser.add_argument(
        "--action",
        action="append",
        default=[],
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--actions-file",
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--actions-json", help="动作 JSON 文件，需项目工序、完成状态和证据"
    )
    parser.add_argument(
        "--adjust",
        action="append",
        default=[],
        help="人工校准 类别=±N（可重复；不允许校准动作，需注明理由）",
    )
    parser.add_argument("--adjust-reason", default="", help="人工校准原因")
    parser.add_argument("--feature-registry", help="功能编号表 JSON 路径")
    parser.add_argument(
        "--no-feature-registry",
        action="store_true",
        help="禁用功能编号表核算",
    )
    parser.add_argument(
        "--format",
        choices=["md", "json", "text"],
        default="md",
        help="输出格式：md（默认）、json、text",
    )
    parser.add_argument("--report", help="同时把报告写入该路径")
    parser.add_argument(
        "--lang", choices=["zh", "en"], default="zh", help="报告语言（默认中文）"
    )
    parser.add_argument(
        "--build-override",
        type=_nonnegative_build,
        default=None,
        help="人工指定 Build 号（同时保留计算值与采用理由）",
    )
    parser.add_argument(
        "--build-override-reason",
        default="",
        help="人工指定 Build 号的理由（与 --build-override 同时使用）",
    )
    parser.add_argument(
        "--count-deleted",
        action="store_true",
        help="兼容旧参数：删除项默认计分（DOC-041），无需再传",
    )
    parser.add_argument(
        "--no-count-deleted",
        action="store_true",
        help="不把删除的函数/用例计入（默认按 DOC-041 计分）",
    )
    parser.add_argument(
        "--no-untracked",
        action="store_true",
        help="不包含未跟踪文件（默认包含）",
    )
    parser.add_argument(
        "--max-file-bytes", type=int, default=None, help="单文件大小上限"
    )
    parser.add_argument(
        "--source-glob",
        action="append",
        default=None,
        help="源码 glob（可重复，覆盖默认）",
    )
    parser.add_argument(
        "--test-glob",
        action="append",
        default=None,
        help="测试 glob（可重复，覆盖默认）",
    )
    parser.add_argument(
        "--fixture-glob", action="append", help="夹具数据 glob（可重复，覆盖默认）"
    )
    parser.add_argument(
        "--script-glob",
        action="append",
        default=None,
        help="脚本 glob（可重复，覆盖默认）",
    )
    parser.add_argument(
        "--config-glob",
        action="append",
        default=None,
        help="配置 glob（可重复，覆盖默认）",
    )
    parser.add_argument(
        "--doc-glob",
        action="append",
        default=None,
        help="文档 glob（可重复，覆盖默认）",
    )
    parser.add_argument(
        "--exclude-glob",
        action="append",
        default=None,
        help="排除 glob（可重复，覆盖默认）",
    )
    return parser


def _localize(exc: BaseException, lang: str) -> str:
    """Turn a NUL-delimited keyed error (``key\\0detail…``) into a message.

    NUL is the separator so paths containing ``:`` (Windows drive letters) or
    spaces survive intact.
    """
    m = get_messages(lang)
    parts = str(exc).split("\x00")
    key = parts[0]
    detail = parts[1] if len(parts) > 1 else ""
    if key == "not_git_repo":
        return m["not_git_repo"].format(path=detail or ".")
    if key == "baseline_missing":
        return m["baseline_missing"].format(ref=detail)
    if key == "target_missing":
        return m["target_missing"].format(ref=detail)
    if key == "baseline_build_missing":
        return m["baseline_build_missing"]
    if key == "build_override_reason_missing":
        return m["build_override_reason_missing"]
    if key == "config_missing":
        return m["config_missing"].format(path=detail)
    if key == "config_invalid":
        reason = parts[2] if len(parts) > 2 else detail
        return m["config_invalid"].format(path=detail, reason=reason)
    if key == "config_unknown_key":
        return m["config_unknown_key"].format(key=detail)
    if key == "feature_registry_invalid":
        reason = parts[2] if len(parts) > 2 else detail
        return m["feature_registry_invalid"].format(path=detail, reason=reason)
    if key == "feature_registry_missing":
        return m["feature_registry_missing"].format(path=detail)
    if key == "feature_registry_shape":
        return m["feature_registry_shape"].format(key="features", path=detail)
    if key == "report_is_input":
        return m["report_is_input"].format(path=detail)
    if key == "report_write_failed":
        reason = parts[2] if len(parts) > 2 else detail
        return m["report_write_failed"].format(path=detail, reason=reason)
    if key == "actions_file_missing":
        return m["actions_file_missing"].format(path=detail)
    if key == "adjustment_bad":
        return m["adjustment_bad"].format(value=detail)
    if key == "adjustment_negative":
        return m["adjustment_negative"].format(value=detail)
    if key == "unknown_category":
        choices = parts[2] if len(parts) > 2 else ""
        return m["unknown_category"].format(name=detail, choices=choices)
    return str(exc)


def _config_with_overrides(
    args: argparse.Namespace, warnings: list[str]
) -> BuildConfig:
    config = load_config(args.config, warnings=warnings)
    overrides: dict[str, object] = {}
    if args.baseline:
        overrides["baseline_ref"] = args.baseline
    if args.target:
        overrides["target_ref"] = args.target
    if args.baseline_build is not None:
        overrides["baseline_build"] = args.baseline_build
    if args.source_glob:
        overrides["source_globs"] = tuple(args.source_glob)
    if args.test_glob:
        overrides["test_globs"] = tuple(args.test_glob)
    if args.fixture_glob:
        overrides["fixture_globs"] = tuple(args.fixture_glob)
    if args.script_glob:
        overrides["script_globs"] = tuple(args.script_glob)
    if args.config_glob:
        overrides["config_globs"] = tuple(args.config_glob)
    if args.doc_glob:
        overrides["doc_globs"] = tuple(args.doc_glob)
    if args.exclude_glob:
        overrides["exclude_globs"] = tuple(args.exclude_glob)
    if args.feature_registry:
        from .config import FeatureRegistryConfig

        overrides["feature_registry"] = FeatureRegistryConfig(
            path=args.feature_registry
        )
    if args.no_feature_registry:
        overrides["feature_registry"] = None
    if args.no_count_deleted:
        overrides["count_deleted_functions"] = False
    elif args.count_deleted:
        overrides["count_deleted_functions"] = True
    if args.no_untracked:
        overrides["include_untracked"] = False
    if args.max_file_bytes is not None:
        if args.max_file_bytes <= 0:
            raise AccountingError("--max-file-bytes must be positive", code=2)
        overrides["max_file_bytes"] = args.max_file_bytes
    if overrides:
        config = dataclasses.replace(config, **overrides)
    return config


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.link(temp_name, path)
    finally:
        os.unlink(temp_name)


def _report_clashes(report: Path, inputs: list[Path]) -> Path | None:
    identity = report.resolve()
    for candidate in inputs:
        try:
            if candidate.resolve() == identity or (
                report.exists() and candidate.exists() and report.samefile(candidate)
            ):
                return candidate
        except OSError:
            continue
    return None


def _render(result, fmt: str, lang: str) -> str:
    if fmt == "json":
        return render_json(result, lang)
    if fmt == "text":
        return render_text(result, lang)
    return render_markdown(result, lang)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    lang = args.lang
    warnings: list[str] = []
    try:
        repo = repo_root(Path(args.repo).resolve())
        if (
            args.mode == "scan"
            and (
                args.manifest
                or args.report
                or args.adjust
                or args.build_override is not None
            )
        ) or (args.mode == "count" and args.output):
            raise ManifestError(
                "use --output with scan and --manifest/--report/adjustments with count"
            )
        if args.action or args.actions_file:
            if args.actions_file and not Path(args.actions_file).is_file():
                raise AccountingError(
                    f"actions_file_missing\x00{args.actions_file}", code=2
                )
            raise ManifestError(
                "legacy --action/--actions-file cannot count; use --actions-json or manifest.actions"
            )
        config = _config_with_overrides(args, warnings)
        raw = read_json(Path(args.manifest)) if args.manifest else None
        selectors = manifest_snapshot(raw) if args.manifest else None
        ref = (
            args.baseline
            or (selectors["baseline_commit"] if selectors else config.baseline_ref)
            or "HEAD"
        )
        baseline_commit = resolve_ref(repo, ref)
        subject = baseline_subject(repo, baseline_commit)
        target_ref = (
            args.target
            or (selectors["target_commit"] if selectors["mode"] == "commit" else None)
            if selectors
            else config.target_ref
        )
        target_commit = (
            resolve_ref(repo, target_ref, key="target_missing")
            if target_ref
            else head_commit(repo)
        )
        config = dataclasses.replace(
            config, target_ref=target_commit if target_ref else None
        )
        baseline_build = (
            args.baseline_build
            if args.baseline_build is not None
            else (selectors["baseline_build"] if selectors else config.baseline_build)
        )
        if baseline_build is None:
            baseline_build = build_from_subject(subject)
        if baseline_build is None:
            raise AccountingError("baseline_build_missing", code=2)
        input_paths = [
            Path(name)
            for name in (args.config, args.manifest, args.actions_json)
            if name
        ]
        manifest_path = Path(args.manifest).resolve() if args.manifest else None

        def scope():
            return [
                change
                for change in changed_entries(
                    repo,
                    baseline_commit,
                    target_ref=config.target_ref,
                    include_untracked=config.include_untracked,
                )
                if not (
                    change.untracked
                    and manifest_path is not None
                    and (repo / change.path).absolute() == manifest_path
                )
            ]

        changes = scope()
        fingerprint = snapshot_fingerprint(
            repo, changes, config, baseline_commit, target_commit, baseline_build
        )
        if args.build_override is not None and not args.build_override_reason.strip():
            raise AccountingError("build_override_reason_missing", code=2)
        manifest = None
        actions = []
        if args.manifest:
            manifest = (args.manifest, raw)
            if isinstance(raw, dict):
                actions.extend(parse_actions(raw.get("actions", []), config))
        if args.actions_json:
            actions.extend(parse_actions(read_json(Path(args.actions_json)), config))
        adjustments = parse_adjustments(args.adjust)
        if args.adjust_reason:
            adjustments = [
                (category, delta, args.adjust_reason)
                for category, delta, _ in adjustments
            ]
        result = compute(
            repo=repo,
            ref=ref,
            baseline_commit=baseline_commit,
            baseline_subject=subject,
            baseline_build=baseline_build,
            target_commit=target_commit,
            target_ref=target_ref,
            target_dirty=False if target_ref else is_dirty(repo),
            changes=changes,
            config=config,
            actions=actions,
            adjustments=adjustments,
            fingerprint=fingerprint,
            manifest=manifest,
            build_override=args.build_override,
            build_override_reason=args.build_override_reason.strip(),
        )
        if not target_ref and (
            target_commit != head_commit(repo)
            or fingerprint
            != snapshot_fingerprint(
                repo, scope(), config, baseline_commit, target_commit, baseline_build
            )
        ):
            raise ManifestError(
                "working tree changed during accounting; retry on a stable snapshot"
            )
        result.warnings.extend(warnings)
        rendered = (
            json.dumps(manifest_data(result, actions), ensure_ascii=True, indent=2)
            + "\n"
            if args.mode == "scan"
            else _render(result, args.format, lang)
        )
        destination = args.output if args.mode == "scan" else args.report
        if destination:
            report_path = Path(destination)
            if not report_path.is_absolute():
                report_path = repo / report_path
            inputs = input_paths + [
                repo / path
                for change in changes
                for path in (change.path, change.baseline_path)
            ]
            if config.feature_registry is not None:
                inputs.append(repo / config.feature_registry.path)
            resolved = report_path.resolve()
            inside = resolved == repo or repo in resolved.parents
            relative = resolved.relative_to(repo).as_posix() if inside else ""
            if (
                report_path.is_symlink()
                or resolved.exists()
                or _report_clashes(report_path, inputs)
                or (
                    inside
                    and (
                        relative == ".git"
                        or relative.startswith(".git/")
                        or tracked_path(repo, relative)
                    )
                )
                or is_git_metadata(repo, resolved)
            ):
                raise AccountingError(f"report_is_input\x00{report_path}", code=2)
            try:
                _atomic_write(resolved, rendered)
            except FileExistsError as exc:
                raise AccountingError(
                    f"report_is_input\x00{report_path}", code=2
                ) from exc
            except OSError as exc:
                raise AccountingError(
                    f"report_write_failed\x00{report_path}\x00{exc}", code=2
                ) from exc
            print(
                get_messages(lang)["report_written"].format(path=report_path),
                file=sys.stderr,
            )
        if args.mode != "scan" or not destination:
            print(rendered, end="")
        return 0
    except ManifestError as exc:
        print(f"{get_messages(lang)['manifest_invalid']}：{exc}", file=sys.stderr)
        return 2
    except (AccountingError, ConfigError) as exc:
        print(_localize(exc, lang), file=sys.stderr)
        return getattr(exc, "code", 2)
    except GitError as exc:
        print(_localize(exc, lang), file=sys.stderr)
        return 1
    except OSError as exc:
        print(str(exc), file=sys.stderr)
        return 1
