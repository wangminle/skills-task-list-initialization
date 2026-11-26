"""Bilingual user-facing messages and report labels for the Build accounting CLI.

The Build accounting methodology is Chinese-first (DOC-041 was confirmed in a
Chinese task ledger), so ``zh`` is the default.  Labels live here rather than
in ``report.py`` so the report and every error message switch together with
``--lang``.
"""

from __future__ import annotations

MESSAGES = {
    "zh": {
        "not_git_repo": "不是 Git 仓库：{path}",
        "baseline_missing": "基线引用不存在或不可解析：{ref}",
        "target_missing": "目标引用不存在或不可解析：{ref}",
        "manifest_invalid": "核算清单或输入校验失败",
        "baseline_build_missing": (
            "无法确定基线 Build 号：请传 --baseline-build，"
            "或让基线提交标题包含 Build<数字>"
        ),
        "build_override_reason_missing": (
            "--build-override 必须同时提供 --build-override-reason（保留计算值与采用理由）"
        ),
        "config_missing": "配置文件不存在：{path}",
        "config_invalid": "配置文件不是合法 JSON：{path}（{reason}）",
        "config_unknown_key": "配置项未识别，已忽略：{key}",
        "feature_registry_invalid": "功能编号表不是合法 JSON：{path}（{reason}）",
        "feature_registry_missing": "功能编号表不存在：{path}",
        "feature_registry_shape": "功能编号表的 {key} 不是数组，无法按编号核算：{path}",
        "report_is_input": "输出路径已存在或属于项目输入，已拒绝写入：{path}",
        "report_write_failed": "报告写入失败：{path}（{reason}）",
        "binary_skipped": "跳过二进制文件：{path}",
        "large_skipped": "跳过超过 {limit} 字节的文件：{path}",
        "decode_skipped": "跳过无法按 UTF-8 解码的文件：{path}",
        "unparsed_source": "无法解析源码，按文件级计 1：{path}",
        "vitest_needs_review": "Vitest 用例需要核对（不按文件补计）：{path}；{error}",
        "no_changed_files": "基线 {ref} 与当前工作区没有差异。",
        "report_written": "报告已写入：{path}",
        "adjustment_bad": "无法解析校准项：{value}（格式 类别=±N）",
        "adjustment_negative": "校准后计数不能为负：{value}",
        "unknown_category": "未知类别：{name}（可选：{choices}）",
        "actions_file_missing": "重要执行动作文件不存在：{path}",
        "label_functions": "代码与功能",
        "label_tests": "测试与脚本",
        "label_config": "配置",
        "label_docs": "文档",
        "label_actions": "重要执行动作",
        "label_total": "合计",
        "title": "Build 核算",
        "head_baseline": "基线",
        "head_baseline_build": "基线 Build",
        "head_target": "目标快照",
        "head_scope": "变更文件",
        "head_caliber": "口径",
        "head_table_category": "类别",
        "head_table_count": "计数",
        "head_table_detail": "明细",
        "caliber": (
            "代码与功能、测试与脚本、配置、文档、重要执行动作逐项计 1；"
            "纯搬迁/重命名/纯格式排除，实质删除计分；"
            "台账、锁文件、冲突副本与测试结果不计。"
        ),
        "scope_line": (
            "{total} 个文件（源码 {source}、用例 {test}、夹具 {fixture}、脚本 {script}、"
            "配置 {config}、文档 {doc}、功能登记表 {feature_registry}、其他 {other}；排除 {excluded}）"
        ),
        "dirty": "工作区有未提交变更",
        "clean": "工作区干净",
        "functions_detail": "源码函数 {count}（新增 {added}、修改 {modified}）",
        "functions_deleted": "、删除 {deleted}",
        "functions_modules": "：{modules}",
        "module_row": "{name} {total}（新增 {added}、修改 {modified}、删除 {deleted}）",
        "list_sep": "、",
        "clause_sep": "；",
        "features_added": "新增编号 {count}（{ids}）",
        "features_modified": "功能条目修改 {count}",
        "features_removed": "功能条目删除 {count}",
        "tests_detail": "新增用例 {added}、修改 {modified}",
        "tests_deleted": "、删除 {deleted}",
        "fixtures_detail": "夹具 {count}（{names}）",
        "tests_new_scripts": "新增测试脚本 {count}（{names}）",
        "scripts_detail": "脚本 {count}（{names}）",
        "actions_detail": "{count} 项：{items}",
        "total_detail": "{baseline} + {delta} = **{new_build}**",
        "build_override_line": (
            "人工指定号：计算值 {computed}，采用值 **{adopted}**（{reason}）"
        ),
        "adjustments_title": "人工校准",
        "adjustments_line": "{category} {delta:+d}（{reason}）",
        "dedup_title": "去重与排除",
        "moved_line": "纯搬迁/重命名（未计）：{old} → {new}",
        "format_only_line": "纯格式（未计）：{item}",
        "duplicate_action_line": "重复执行动作（未计）：{item}",
        "duplicate_doc_line": "同内容文档（未计）：{kept} = {duplicate}",
        "warnings_title": "告警",
        "unclassified_title": "未归类文件（未计入）",
        "excluded_title": "已排除文件",
        "no_detail": "-",
        "summary_key_functions": "代码与功能",
        "summary_key_tests": "测试与脚本",
        "summary_key_config": "配置",
        "summary_key_docs": "文档",
        "summary_key_actions": "重要执行动作",
        "summary_key_total": "合计",
        "summary_key_build": "Build",
        "json_baseline": "baseline",
    },
    "en": {
        "not_git_repo": "Not a Git repository: {path}",
        "baseline_missing": "Baseline ref does not exist or cannot be resolved: {ref}",
        "target_missing": "Target ref does not exist or cannot be resolved: {ref}",
        "manifest_invalid": "Invalid accounting manifest or input",
        "baseline_build_missing": (
            "Cannot determine the baseline Build number: pass --baseline-build, "
            "or make the baseline subject contain Build<number>"
        ),
        "build_override_reason_missing": (
            "--build-override requires --build-override-reason "
            "(the computed value and the adopted value must both be preserved)"
        ),
        "config_missing": "Config file does not exist: {path}",
        "config_invalid": "Config file is not valid JSON: {path} ({reason})",
        "config_unknown_key": "Unrecognized config key ignored: {key}",
        "feature_registry_invalid": "Feature registry is not valid JSON: {path} ({reason})",
        "feature_registry_missing": "Feature registry does not exist: {path}",
        "feature_registry_shape": "Feature registry key {key} is not a list: {path}",
        "report_is_input": "Refusing to write to an existing or protected input path: {path}",
        "report_write_failed": "Failed to write report: {path} ({reason})",
        "binary_skipped": "Skipped binary file: {path}",
        "large_skipped": "Skipped file larger than {limit} bytes: {path}",
        "decode_skipped": "Skipped file that is not valid UTF-8: {path}",
        "unparsed_source": "Could not parse source; counted as one file: {path}",
        "vitest_needs_review": "Vitest definitions need review (no file-level point): {path}; {error}",
        "no_changed_files": "No diff between baseline {ref} and the working tree.",
        "report_written": "Report written: {path}",
        "adjustment_bad": "Cannot parse adjustment: {value} (expected category=±N)",
        "adjustment_negative": "Adjusted count cannot be negative: {value}",
        "unknown_category": "Unknown category: {name} (expected one of: {choices})",
        "actions_file_missing": "Actions file does not exist: {path}",
        "label_functions": "Code and features",
        "label_tests": "Tests and scripts",
        "label_config": "Configuration",
        "label_docs": "Documentation",
        "label_actions": "Important execution actions",
        "label_total": "Total",
        "title": "Build accounting",
        "head_baseline": "Baseline",
        "head_baseline_build": "Baseline Build",
        "head_target": "Target snapshot",
        "head_scope": "Changed files",
        "head_caliber": "Caliber",
        "head_table_category": "Category",
        "head_table_count": "Count",
        "head_table_detail": "Detail",
        "caliber": (
            "Code/features, tests/scripts, config, docs, and important execution "
            "actions each count 1; pure moves/renames/formatting are excluded, "
            "substantive deletions count; the ledger, lock files, conflict copies, "
            "and test results do not count."
        ),
        "scope_line": (
            "{total} files (source {source}, tests {test}, fixtures {fixture}, scripts {script}, "
            "config {config}, docs {doc}, feature registry {feature_registry}, other {other}; excluded {excluded})"
        ),
        "dirty": "working tree has uncommitted changes",
        "clean": "working tree clean",
        "functions_detail": "{count} source functions (added {added}, modified {modified})",
        "functions_deleted": ", deleted {deleted}",
        "functions_modules": ": {modules}",
        "module_row": "{name} {total} (added {added}, modified {modified}, deleted {deleted})",
        "list_sep": ", ",
        "clause_sep": "; ",
        "features_added": "{count} feature IDs added ({ids})",
        "features_modified": "{count} feature entries modified",
        "features_removed": "{count} feature entries removed",
        "tests_detail": "{added} test cases added, {modified} modified",
        "tests_deleted": ", {deleted} deleted",
        "fixtures_detail": "{count} fixtures ({names})",
        "tests_new_scripts": "{count} new test scripts ({names})",
        "scripts_detail": "{count} scripts ({names})",
        "actions_detail": "{count} items: {items}",
        "total_detail": "{baseline} + {delta} = **{new_build}**",
        "build_override_line": (
            "Manual override: computed {computed}, adopted **{adopted}** ({reason})"
        ),
        "adjustments_title": "Manual adjustments",
        "adjustments_line": "{category} {delta:+d} ({reason})",
        "dedup_title": "Deduplicated and excluded",
        "moved_line": "Pure move/rename (not counted): {old} -> {new}",
        "format_only_line": "Formatting only (not counted): {item}",
        "duplicate_action_line": "Repeated action (not counted): {item}",
        "duplicate_doc_line": "Identical document (not counted): {kept} = {duplicate}",
        "warnings_title": "Warnings",
        "unclassified_title": "Unclassified files (not counted)",
        "excluded_title": "Excluded files",
        "no_detail": "-",
        "summary_key_functions": "Code/features",
        "summary_key_tests": "Tests/scripts",
        "summary_key_config": "Config",
        "summary_key_docs": "Docs",
        "summary_key_actions": "Execution actions",
        "summary_key_total": "Total",
        "summary_key_build": "Build",
        "json_baseline": "baseline",
    },
}

CATEGORY_ALIASES = {
    "functions": "functions",
    "function": "functions",
    "code_feature": "functions",
    "代码": "functions",
    "功能": "functions",
    "功能模块": "functions",
    "代码与功能": "functions",
    "函数/功能模块": "functions",
    "tests": "tests",
    "test": "tests",
    "test_script": "tests",
    "用例": "tests",
    "测试": "tests",
    "脚本": "tests",
    "测试与脚本": "tests",
    "用例/脚本": "tests",
    "config": "config",
    "配置": "config",
    "docs": "docs",
    "doc": "docs",
    "文档": "docs",
    "文档变更数": "docs",
    "actions": "actions",
    "action": "actions",
    "执行动作": "actions",
    "重要执行动作": "actions",
}


def get_messages(lang: str) -> dict[str, str]:
    """Return the message table for ``lang`` (falling back to Chinese)."""
    return MESSAGES.get(lang, MESSAGES["zh"])


def category_label(category: str, lang: str) -> str:
    """Human label for a counting category."""
    return get_messages(lang)[f"label_{category}"]
