"""Tests for the independent Build accounting CLI.

Each test builds a throwaway Git repository, commits a baseline, edits the
working tree, and runs ``build_accounting_cli.py`` as a subprocess -- the same
entry point operators use.  The Python/JS fixtures pin the counting caliber
(function vs test vs script vs doc) so a refactor cannot silently shift the
Build number.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BUILD_CLI = (
    ROOT / "skills" / "task-list-initialization" / "scripts" / "build_accounting_cli.py"
)


def has_vitest_parser():
    if not shutil.which("node"):
        return False
    return (
        subprocess.run(
            ["node", "-e", "require.resolve('typescript')"],
            capture_output=True,
        ).returncode
        == 0
    )


class BuildAccountingTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self._tmp.name)
        self.git("init", "-q")
        self.git("config", "user.email", "test@example.com")
        self.git("config", "user.name", "Test User")
        self.git("config", "commit.gpgsign", "false")
        self.git("config", "core.quotepath", "false")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    # -- helpers ---------------------------------------------------------
    def git(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", "-C", str(self.repo), *args],
            check=True,
            capture_output=True,
            text=True,
        )

    def write(self, relative: str, text: str) -> Path:
        path = self.repo / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        return path

    def commit(self, message: str = "V0.1.0-Build10-20260101") -> None:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)

    def run_cli(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(BUILD_CLI), "--repo", str(self.repo), *args],
            text=True,
            capture_output=True,
        )

    def report(self, *args: str) -> dict:
        result = self.run_cli("--format", "json", *args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def json_file(self, relative: str, payload: object) -> str:
        return str(self.write(relative, json.dumps(payload)))

    @unittest.skipUnless(
        has_vitest_parser(), "Node.js and TypeScript parser are required"
    )
    def test_vitest_counts_definitions_not_files_or_parameter_rows(self) -> None:
        self.write("README.md", "# Project\n")
        self.commit()
        source = (
            "import { describe, test, it as check } from 'vitest';\n"
            "describe('books', () => {\n"
            "  test('lists', () => { expect(1).toBe(1); });\n"
            "  check.each([1, 2, 3])('counts %i', value => { expect(value).toBeGreaterThan(0); });\n"
            "  check('keeps', () => { expect(true).toBe(true); });\n"
            "});\n"
        )
        path = "frontend/src/books.test.ts"
        self.write(path, source)
        report = self.report()
        self.assertEqual(report["categories"]["tests"]["count"], 3)
        self.assertEqual(report["categories"]["tests"]["test_cases"]["added"], 3)
        self.assertEqual(report["categories"]["functions"]["count"], 0)
        self.commit("Build13")

        self.write(path, source.replace("[1, 2, 3]", "[1, 2, 3, 4]"))
        report = self.report()
        self.assertEqual(report["total"], 0)
        self.assertEqual(len(report["dedup"]["parametrize_only"]), 1)

        changed = source.replace("[1, 2, 3]", "[1, 2, 3, 4]").replace(
            "toBeGreaterThan(0)", "toBeGreaterThan(-1)"
        )
        self.write(path, changed)
        report = self.report()
        self.assertEqual(report["categories"]["tests"]["test_cases"]["modified"], 1)
        self.assertEqual(report["total"], 1)

    @unittest.skipUnless(
        has_vitest_parser(), "Node.js and TypeScript parser are required"
    )
    def test_vitest_formatting_move_and_distinct_suite_titles(self) -> None:
        path = self.write(
            "frontend/specs/catalog.spec.js",
            "describe('public', () => { it('lists', () => expect([1]).toEqual([1])); });\n"
            "describe('private', () => { it('lists', () => expect(2).toBe(2)); });\n",
        )
        self.commit()
        path.rename(self.repo / "frontend/specs/books.spec.js")
        moved = self.report()
        self.assertEqual(moved["total"], 0)
        self.assertEqual(len(moved["dedup"]["moved_functions"]), 2)
        self.commit("Build10")
        self.write(
            "frontend/specs/books.spec.js",
            "describe('public', () => {\n  it(\"lists\", () => expect([1,]).toEqual([1,]))\n});\n"
            "describe('private', () => { it('lists', () => expect(2).toBe(3)); });\n",
        )
        report = self.report()
        self.assertEqual(report["total"], 1)
        self.assertEqual(report["categories"]["tests"]["test_cases"]["modified"], 1)

    @unittest.skipUnless(
        has_vitest_parser(), "Node.js and TypeScript parser are required"
    )
    def test_vitest_unresolved_cases_are_reported_without_a_file_point(self) -> None:
        self.write("README.md", "# Project\n")
        self.commit()
        self.write(
            "dynamic.test.ts", "it('known', () => {}); it(importedTitle, () => {});\n"
        )

        self.write("broken.spec.ts", "it('broken', () => {\n")
        report = self.report()
        self.assertEqual(report["categories"]["tests"]["count"], 1)
        self.assertEqual(
            {
                path
                for item in report["items"]
                if item["status"] == "needs_review"
                for path in item["files"]
            },
            {"dynamic.test.ts", "broken.spec.ts"},
        )

    def test_unparseable_vitest_file_does_not_receive_a_fallback_point(self) -> None:
        self.write("README.md", "# Project\n")
        self.commit()
        self.write("frontend/demo.test.ts", "it('broken', () => {\n")
        report = self.report()
        self.assertEqual(report["total"], 0)
        self.assertEqual(
            [(item["status"], item["rule"]) for item in report["items"]],
            [("needs_review", "DOC-041#vitest-unresolved")],
        )

    def test_bug_113_report_preserves_ignored_project_files(self) -> None:
        self.write(".gitignore", "task-list.md\nVERSION\nlocal.txt\n")
        self.commit()
        for relative in ("task-list.md", "VERSION", "local.txt"):
            path = self.write(relative, "original\n")
            with self.subTest(path=relative):
                result = self.run_cli("--report", f"sub/../{relative}")
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(path.read_bytes(), b"original\n")
        metadata = self.repo / ".git"
        linked = self.repo / "linked"
        self.git("worktree", "add", "-q", "--detach", str(linked), "HEAD")
        for destination in (
            metadata / "custom.lock",
            metadata / "worktrees/linked/custom.lock",
        ):
            with self.subTest(destination=destination):
                result = self.run_cli(
                    "--repo", str(linked), "--report", str(destination)
                )
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertFalse(destination.exists())
        alias = self.repo / ".GIT"
        if alias.exists() and alias.samefile(metadata):
            result = self.run_cli("--report", ".GIT/alias.lock")
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertFalse((alias / "alias.lock").exists())

    def test_bug_114_accounting_leaves_index_bytes_unchanged(self) -> None:
        path = self.write("source.py", "def answer(): return 42\n")
        self.commit()
        index = self.repo / ".git/index"
        before = index.read_bytes()
        changed = path.stat().st_mtime + 60
        os.utime(path, (changed, changed))
        self.assertEqual(self.report()["total"], 0)
        self.assertEqual(index.read_bytes(), before)

    def test_bug_115_property_getter_and_setter_are_separate(self) -> None:
        source = (
            "class Example:\n    @property\n    def value(self):\n"
            "        return 1\n\n    @value.setter\n    def value(self, new):\n"
            "        self._value = new\n"
        )
        self.write("source.py", source)
        self.commit()
        self.write("source.py", source.replace("return 1", "return 2"))
        result = self.report()
        self.assertEqual(result["total"], 1)
        self.assertEqual(
            result["categories"]["functions"]["source_functions"]["items"]["modified"],
            ["source.py:Example.value"],
        )
        self.write(
            "source.py", source.replace("self._value = new", "self._value = new + 1")
        )
        result = self.report()
        self.assertEqual(result["total"], 1)
        self.assertEqual(
            result["categories"]["functions"]["source_functions"]["items"]["modified"],
            ["source.py:Example.value@setter"],
        )

    def test_bug_116_javascript_return_linebreak_is_substantive(self) -> None:
        self.write("source.js", "function answer() {\n  return 1;\n}\n")
        self.commit()
        self.write("source.js", "function answer() {\n  return\n    1;\n}\n")
        self.assertEqual(self.report()["total"], 1)
        self.write("source.js", "function answer() {\n  return /*\n  */ 1;\n}\n")
        self.assertEqual(self.report()["total"], 1)
        self.write("source.js", "function answer() {\n  return /* note */ 1;\n}\n")
        self.assertEqual(self.report()["total"], 0)

    def test_bug_117_non_python_test_move_is_staging_independent(self) -> None:
        path = self.write("test_a.js", "assert.equal(1, 1);\n")
        self.commit()
        path.rename(self.repo / "test_b.js")
        self.assertEqual(self.report("--test-glob", "test_*.js")["total"], 0)
        self.git("add", "-A")
        self.assertEqual(self.report("--test-glob", "test_*.js")["total"], 0)

    def test_bug_118_replacing_tracked_directory_with_file(self) -> None:
        before = self.write("module.py/old.py", "def old(): return 1\n")
        self.commit()
        before.unlink()
        before.parent.rmdir()
        self.write("module.py", "def new(): return 2\n")
        self.assertEqual(self.report()["total"], 2)

    def test_bug_119_new_doc_copy_of_unchanged_original_is_excluded(self) -> None:
        self.write("docs/original.md", "# Guide\n")
        self.commit()
        baseline = self.git("rev-parse", "HEAD").stdout.strip()
        self.write("docs/copy.md", "# Guide\n")
        for args in ((), ("--baseline", baseline, "--target", "HEAD")):
            if args:
                self.commit()
            result = self.report(*args)
            self.assertEqual(result["total"], 0)
            self.assertIn(
                {"kept": "docs/original.md", "duplicate": "docs/copy.md"},
                result["dedup"]["duplicate_docs"],
            )
            self.assertTrue(
                any(
                    item["rule"] == "DOC-041#unchanged-document-copy"
                    and item["status"] == "excluded"
                    for item in result["items"]
                )
            )

    def test_bug_120_renamed_registry_compares_both_snapshot_paths(self) -> None:
        features = [
            {"id": f"feature-{number}", "description": f"work {number}"}
            for number in range(10)
        ]
        self.json_file("features.json", {"features": features})
        self.commit()
        baseline = self.git("rev-parse", "HEAD").stdout.strip()
        self.git("mv", "features.json", "renamed.json")
        self.json_file("renamed.json", {"features": features[:-1]})
        self.assertTrue(
            self.git("diff", "--name-status", "-M", "HEAD").stdout.startswith("R")
        )
        for args in ((), ("--baseline", baseline, "--target", "HEAD")):
            if args:
                self.commit()
            for registry in ("features.json", "renamed.json"):
                result = self.report("--feature-registry", registry, *args)
                self.assertEqual(result["total"], 1)
                self.assertEqual(
                    result["categories"]["functions"]["feature_ids_removed"],
                    ["feature-9"],
                )
                self.assertEqual(
                    [
                        item["evidence"]
                        for item in result["items"]
                        if item["status"] == "included"
                    ],
                    [["features.json:feature-9"]],
                )

    def test_bug_121_invalid_function_regex_is_a_config_error(self) -> None:
        self.write("source.js", "function answer() { return 1; }\n")
        self.commit()
        self.write("source.js", "function answer() { return 2; }\n")
        config = self.json_file(
            "rules.json", {"generic_function_patterns": {".js": "("}}
        )
        result = self.run_cli("--config", config)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("generic_function_patterns", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_bug_122_feature_id_cannot_break_markdown_table(self) -> None:
        self.write("README.md", "# Project\n")
        self.commit()
        feature_id = "first\nsecond`|<table>"
        self.json_file("features.json", {"features": [{"id": feature_id}]})
        result = self.run_cli("--feature-registry", "features.json")
        self.assertEqual(result.returncode, 0, result.stderr)
        row = next(
            line
            for line in result.stdout.splitlines()
            if "first" in line and line.startswith("|")
        )
        self.assertTrue(row.endswith("|"))
        self.assertIn("second`", row)

    def test_bug_124_rename_and_body_edit_count_once_for_symbols(self) -> None:
        sources = {
            "src/app.py": "def alpha():\n    return 1\n",
            "tests/test_app.py": "def test_alpha():\n    assert True\n",
            "tests/conftest.py": "import pytest\n\n@pytest.fixture\ndef alpha():\n    return 1\n",
        }
        for path, source in sources.items():
            self.write(path, source)
        self.commit()
        for path, source in sources.items():
            self.write(
                path,
                source.replace("alpha", "beta")
                .replace("return 1", "return 2")
                .replace("assert True", "assert 2"),
            )
        report = self.report()
        self.assertEqual(report["categories"]["functions"]["count"], 1)
        self.assertEqual(report["categories"]["tests"]["count"], 2)
        self.assertEqual(
            report["categories"]["functions"]["source_functions"]["items"]["modified"],
            ["src/app.py:beta"],
        )
        self.assertEqual(
            report["categories"]["tests"]["test_cases"]["items"]["modified"],
            ["tests/test_app.py:test_beta"],
        )
        self.assertEqual(
            report["categories"]["tests"]["fixtures"]["modified"],
            ["tests/conftest.py:beta"],
        )

    def test_bug_125_negative_build_numbers_are_rejected(self) -> None:
        self.write("README.md", "baseline\n")
        self.commit()
        config = self.json_file("rules.json", {"baseline_build": -1})
        scan = self.run_cli("scan")
        self.assertEqual(scan.returncode, 0, scan.stderr)
        manifest = json.loads(scan.stdout)
        manifest["snapshot"]["baseline_build"] = -1
        path = self.json_file("manifest.json", manifest)
        for args in (
            ("--baseline-build", "-1"),
            ("--build-override", "-1", "--build-override-reason", "manual"),
            ("--config", config),
            ("--manifest", path),
        ):
            with self.subTest(args=args):
                result = self.run_cli(*args)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(
            self.report(
                "--baseline-build",
                "0",
                "--build-override",
                "0",
                "--build-override-reason",
                "manual",
            )["adopted_build"],
            0,
        )

    def test_bug_126_document_scope_includes_exclusions_and_counts_paths_once(
        self,
    ) -> None:
        self.write("README.md", "Version: 1\nPlain text \n")
        self.commit()
        self.write("README.md", "Version: 1\nPlain text\n")
        report = self.report()
        self.assertEqual(report["scope"]["doc"], 1)
        self.assertEqual(report["categories"]["docs"]["count"], 0)
        config = self.json_file(
            "rules.json",
            {
                "config_groups": [
                    {
                        "name": "version",
                        "globs": ["README.md"],
                        "cross_bucket": True,
                        "line_patterns": {"README.md": "^Version:"},
                    }
                ]
            },
        )
        self.write("README.md", "Version: 2\nPlain text\n")
        report = self.report("--config", config)
        scope = report["scope"]
        self.assertEqual(scope["doc"], 1)
        self.assertEqual(scope["config"], 0)
        self.assertEqual(
            scope["changed_files"],
            sum(count for name, count in scope.items() if name != "changed_files"),
        )
        self.assertEqual(report["categories"]["config"]["count"], 1)
        markdown = self.run_cli("--config", config, "--lang", "en")
        self.assertEqual(markdown.returncode, 0, markdown.stderr)
        self.assertIn("docs 1", markdown.stdout)

    def test_historical_target_reads_commit_not_worktree(self) -> None:
        self.write("src/app.py", "def alpha():\n    return 1\n")
        self.commit()
        baseline = self.git("rev-parse", "HEAD").stdout.strip()
        self.write("src/app.py", "def alpha():\n    return 2\n")
        self.commit("target")
        target = self.git("rev-parse", "HEAD").stdout.strip()
        self.write("src/app.py", "def alpha():\n    return 1\n")
        self.write("stray.md", "untracked\n")
        report = self.report("--baseline", baseline, "--target", target)
        self.assertEqual(report["target"]["commit"], target)
        self.assertFalse(report["target"]["working_tree_dirty"])
        self.assertEqual(report["total"], 1)
        scan = self.run_cli(
            "scan", "--baseline", baseline, "--target", target, "--baseline-build", "21"
        )
        self.assertEqual(scan.returncode, 0, scan.stderr)
        manifest = json.loads(scan.stdout)
        path = self.json_file("historical.json", manifest)
        result = self.report("--manifest", path)
        self.assertEqual(result["computed_build"], 22)
        self.assertEqual(
            self.run_cli("--manifest", path, "--target", baseline).returncode, 2
        )
        manifest["snapshot"]["baseline_build"] = 999
        self.json_file("historical.json", manifest)
        self.assertEqual(self.run_cli("--manifest", path).returncode, 2)

    def test_index_deletion_with_live_file_uses_final_worktree_bytes(self) -> None:
        self.write("src/app.py", "def alpha():\n    return 1\n")
        self.commit()
        self.git("rm", "--cached", "src/app.py")
        self.assertEqual(self.report()["total"], 0)
        self.write("src/app.py", "def alpha():\n    return 2\n")
        functions = self.report("--no-untracked")["categories"]["functions"]
        self.assertEqual(
            functions["source_functions"]["items"]["modified"], ["src/app.py:alpha"]
        )
        self.assertEqual(functions["source_functions"]["items"]["deleted"], [])

    def test_index_rename_with_restored_old_path_counts_new_file(self) -> None:
        content = "def alpha():\n    return 1\n"
        self.write("src/old.py", content)
        self.commit()
        self.git("mv", "src/old.py", "src/new.py")
        self.write("src/old.py", content)
        report = self.report()
        functions = report["categories"]["functions"]
        self.assertEqual(functions["count"], 1)
        self.assertEqual(
            functions["source_functions"]["items"]["added"], ["src/new.py:alpha"]
        )

    def test_manifest_cannot_restore_disabled_unparsed_deletion(self) -> None:
        source = self.write("src/app.py", "\x00not Python\n")
        self.commit()
        source.unlink()
        scan = self.run_cli("scan", "--no-count-deleted")
        self.assertEqual(scan.returncode, 0, scan.stderr)
        manifest = json.loads(scan.stdout)
        candidate = manifest["items"][0]
        manifest["decisions"] = {
            candidate["id"]: {"status": "included", "reason": "override"}
        }
        path = self.json_file("review.json", manifest)
        self.assertEqual(
            self.run_cli("--no-count-deleted", "--manifest", path).returncode, 2
        )
        self.assertEqual(candidate["status"], "excluded")

    def test_scan_manifest_roundtrip_group_split_and_stale_snapshot(self) -> None:
        self.write("VERSION", "1\n")
        self.commit()
        self.write("VERSION", "2\n")
        self.write("docs/guide.md", "procedure\n")
        self.write("docs/flow.svg", "diagram\n")
        self.write("task-list.md", "excluded\n")
        self.write("unclassified.data", "unknown\n")
        manifest_path = self.repo / "build-manifest.json"
        scan = self.run_cli("scan", "--output", str(manifest_path))
        self.assertEqual(scan.returncode, 0, scan.stderr)
        manifest = json.loads(manifest_path.read_text())
        by_file = {item["files"][0]: item for item in manifest["items"]}
        self.assertEqual(by_file["task-list.md"]["status"], "excluded")
        self.assertEqual(by_file["unclassified.data"]["status"], "needs_review")
        manifest["groups"] = [
            {
                "id": "workflow",
                "category": "doc",
                "reason": "same workflow",
                "items": [
                    by_file[path]["id"] for path in ("docs/guide.md", "docs/flow.svg")
                ],
            }
        ]
        manifest["splits"] = [
            {
                "item": by_file["VERSION"]["id"],
                "parts": [
                    {
                        "id": "one",
                        "reason": "one setting",
                        "evidence": ["VERSION setting one"],
                    },
                    {
                        "id": "two",
                        "reason": "other setting",
                        "evidence": ["VERSION setting two"],
                    },
                ],
            }
        ]
        self.json_file("build-manifest.json", manifest)
        report = self.report("--manifest", str(manifest_path))
        self.assertEqual(report["categories"]["config"]["count"], 2)
        self.assertEqual(report["categories"]["docs"]["count"], 1)
        self.assertEqual(
            report["total"],
            sum(item["status"] == "included" for item in report["items"]),
        )
        self.write("VERSION", "3\n")
        stale = self.run_cli("count", "--manifest", str(manifest_path))
        self.assertEqual(stale.returncode, 2, stale.stderr)

    def test_config_and_doc_overlap_and_semantic_exclusions(self) -> None:
        for path, text in {
            "VERSION": "1\n",
            "pyproject.toml": "version = '1'\n",
            "README.md": "Version: 1\n",
            "docs/a.md": "old a\n",
            "docs/b.md": "old b\n",
            "docs/c.md": "old c\n",
            "docs/moved.md": "same\n",
            "package.json": '{"a": 1, "b": 2}',
            "docs/whitespace.md": "same\n",
        }.items():
            self.write(path, text)
        self.commit()
        for path, text in {
            "VERSION": "2\n",
            "pyproject.toml": "version = '2'\n",
            "README.md": "Version: 2\n",
            "docs/a.md": "new a\n",
            "docs/b.md": "new b\n",
            "docs/c.md": "new c\n",
            "package.json": '{ "b": 2, "a": 1 }',
            "docs/whitespace.md": "same \n\n",
            "bun.lockb": "ignored",
        }.items():
            self.write(path, text)
        self.git("mv", "docs/moved.md", "docs/elsewhere.md")
        config = self.json_file(
            "build-accounting.json",
            {
                "config_groups": [
                    {
                        "name": "version",
                        "globs": ["VERSION", "pyproject.toml", "README.md"],
                        "cross_bucket": True,
                    },
                    {"name": "overlap", "globs": ["pyproject.toml"]},
                ],
                "doc_groups": [
                    {"name": "one", "globs": ["docs/a.md", "docs/b.md"]},
                    {"name": "two", "globs": ["docs/b.md", "docs/c.md"]},
                ],
            },
        )
        report = self.report("--config", config)
        self.assertEqual(report["categories"]["config"]["count"], 1)
        self.assertEqual(report["categories"]["docs"]["count"], 1)
        self.assertIn("bun.lockb", report["excluded"])

    def test_fixture_move_deletion_and_fixture_data(self) -> None:
        fixture = "import pytest\n\n@pytest.fixture\ndef client():\n    return 1\n"
        self.write("tests/test_f.py", fixture)
        self.write(
            "tests/conftest.py", fixture.replace("client", "obsolete").replace("1", "2")
        )
        self.commit()
        (self.repo / "tests/test_f.py").unlink()
        self.write("tests/conftest.py", fixture)
        self.write("tests/fixtures/data.txt", "data\n")
        report = self.report()
        self.assertEqual(report["categories"]["tests"]["count"], 2)
        self.assertEqual(
            report["categories"]["tests"]["fixtures"]["deleted"],
            ["tests/conftest.py:obsolete"],
        )

    def test_invalid_or_unevidenced_actions_cannot_count(self) -> None:
        self.write("README.md", "baseline\n")
        self.commit()
        config = self.json_file(
            "build-accounting.json",
            {
                "action_catalog": [
                    {
                        "id": "regression",
                        "name": "Full regression",
                        "require_evidence": False,
                    },
                ]
            },
        )
        valid = {
            "process_id": "regression",
            "status": "completed",
            "evidence": ["run 1"],
        }
        for changes in (
            {"status": "passed"},
            {"process_id": "unknown"},
            {"evidence": []},
            {"evidence": ["\x00"]},
            {"evidence": ["\u200b"]},
            {"status": None},
        ):
            with self.subTest(changes=changes):
                actions = self.json_file("actions.json", [{**valid, **changes}])
                self.assertEqual(
                    self.run_cli(
                        "--config", config, "--actions-json", actions
                    ).returncode,
                    2,
                )
        actions = self.json_file(
            "actions.json",
            [valid, {**valid, "evidence": ["run 2"], "status": "已完成"}],
        )
        report = self.report("--config", config, "--actions-json", actions)
        self.assertEqual(report["categories"]["actions"]["count"], 1)
        self.assertEqual(report["dedup"]["duplicate_actions"][0]["evidence"], ["run 2"])

    # -- Python function counting ----------------------------------------
    def test_python_functions_added_modified_deleted(self) -> None:
        self.write(
            "src/app.py",
            "def alpha():\n    return 1\n\n\ndef beta():\n    return 2\n",
        )
        self.commit()
        self.write(
            "src/app.py",
            "def alpha():\n    return 10\n\n\ndef gamma(value):\n    return value + 3\n",
        )

        data = self.report("--baseline", "HEAD")
        source = data["categories"]["functions"]["source_functions"]
        self.assertEqual(source["added"], 1)
        self.assertEqual(source["modified"], 1)
        self.assertEqual(source["deleted"], 1)
        # DOC-041: substantive deletions count by default.
        self.assertEqual(data["categories"]["functions"]["count"], 3)

        data = self.report("--baseline", "HEAD", "--no-count-deleted")
        self.assertEqual(data["categories"]["functions"]["count"], 2)

    def test_pure_move_and_rename_are_excluded(self) -> None:
        self.write("src/app.py", "def alpha():\n    return 1\n")
        self.commit()
        self.git("mv", "src/app.py", "src/moved.py")
        self.write(
            "src/moved.py",
            "def renamed():\n    return 1\n",
        )

        data = self.report("--baseline", "HEAD")
        source = data["categories"]["functions"]["source_functions"]
        self.assertEqual(source["added"], 0)
        self.assertEqual(source["modified"], 0)
        self.assertEqual(source["deleted"], 0)
        self.assertEqual(data["categories"]["functions"]["count"], 0)
        self.assertTrue(data["dedup"]["moved_functions"])

    def test_count_deleted_functions_flag(self) -> None:
        self.write("src/app.py", "def alpha():\n    return 1\n")
        self.commit()
        self.write("src/app.py", "")

        data = self.report("--baseline", "HEAD", "--count-deleted")
        source = data["categories"]["functions"]["source_functions"]
        self.assertEqual(source["deleted"], 1)
        self.assertEqual(data["categories"]["functions"]["count"], 1)

    def test_nested_functions_count_individually(self) -> None:
        self.write(
            "src/app.py",
            "def outer():\n    def inner():\n        return 1\n    return inner()\n",
        )
        self.commit()
        self.write(
            "src/app.py",
            "def outer():\n    def inner():\n        return 2\n    return inner()\n\n\n"
            "def added():\n    return 3\n",
        )

        data = self.report("--baseline", "HEAD")
        source = data["categories"]["functions"]["source_functions"]
        self.assertEqual(source["added"], 1)
        self.assertEqual(source["modified"], 1)
        self.assertEqual(data["categories"]["functions"]["count"], 2)

    # -- test and script counting ----------------------------------------
    def test_test_functions_and_scripts(self) -> None:
        self.write(
            "tests/test_api.py",
            "def test_one():\n    assert True\n\n\ndef _helper():\n    return 1\n",
        )
        self.write("tests/run_all.py", "def main():\n    return 0\n")
        self.write("tools/draw.py", "def draw():\n    return 0\n")
        self.commit()

        self.write(
            "tests/test_api.py",
            "def test_one():\n    assert 1 == 1\n\n\ndef test_two():\n    assert True\n"
            "\n\ndef _helper():\n    return 1\n",
        )
        self.write("tests/run_all.py", "def main():\n    return 1\n")
        self.write("tools/draw.py", "def draw():\n    return 1\n")
        self.write("tests/test_new.py", "def test_new():\n    assert True\n")

        data = self.report("--baseline", "HEAD")
        tests = data["categories"]["tests"]
        self.assertEqual(tests["count"], 5)
        self.assertEqual(tests["test_cases"]["added"], 2)  # test_two + test_new
        self.assertEqual(tests["test_cases"]["modified"], 1)  # test_one
        self.assertEqual(tests["new_test_scripts"], [])
        self.assertEqual(
            sorted(tests["scripts"]), ["tests/run_all.py", "tools/draw.py"]
        )

    def test_parameterized_decorator_only_is_not_a_modification(self) -> None:
        self.write(
            "tests/test_p.py",
            "import pytest\n\n\n"
            "@pytest.mark.parametrize('value', [1, 2])\n"
            "def test_p(value):\n    assert value\n",
        )
        self.commit()
        self.write(
            "tests/test_p.py",
            "import pytest\n\n\n"
            "@pytest.mark.parametrize('value', [1, 2, 3])\n"
            "def test_p(value):\n    assert value\n",
        )

        data = self.report("--baseline", "HEAD")
        self.assertEqual(data["categories"]["tests"]["test_cases"]["added"], 0)
        self.assertEqual(data["categories"]["tests"]["test_cases"]["modified"], 0)
        self.assertEqual(data["categories"]["tests"]["count"], 0)
        self.assertEqual(data["dedup"]["parametrize_only"], ["tests/test_p.py:test_p"])

    def test_parameterized_body_change_counts_once(self) -> None:
        self.write(
            "tests/test_p.py",
            "import pytest\n\n\n"
            "@pytest.mark.parametrize('value', [1, 2])\n"
            "def test_p(value):\n    assert value\n",
        )
        self.commit()
        self.write(
            "tests/test_p.py",
            "import pytest\n\n\n"
            "@pytest.mark.parametrize('value', [1, 2, 3])\n"
            "def test_p(value):\n    assert value > 0\n",
        )

        data = self.report("--baseline", "HEAD")
        self.assertEqual(data["categories"]["tests"]["test_cases"]["modified"], 1)
        self.assertEqual(data["categories"]["tests"]["count"], 1)

    def test_unittest_testcase_class_methods_count(self) -> None:
        self.write(
            "tests/test_u.py",
            "import unittest\n\n\nclass CliTestCase(unittest.TestCase):\n"
            "    def test_one(self):\n        pass\n",
        )
        self.commit()
        self.write(
            "tests/test_u.py",
            "import unittest\n\n\nclass CliTestCase(unittest.TestCase):\n"
            "    def test_one(self):\n        pass\n\n"
            "    def test_two(self):\n        pass\n",
        )

        data = self.report("--baseline", "HEAD")
        self.assertEqual(data["categories"]["tests"]["test_cases"]["added"], 1)
        self.assertEqual(data["categories"]["tests"]["count"], 1)

    def test_fixtures_count(self) -> None:
        self.write(
            "tests/conftest.py",
            "import pytest\n\n\n@pytest.fixture\ndef client():\n    return object()\n",
        )
        self.commit()
        self.write(
            "tests/conftest.py",
            "import pytest\n\n\n@pytest.fixture\ndef client():\n    return object()\n\n\n"
            "@pytest.fixture\ndef database():\n    return object()\n",
        )

        data = self.report("--baseline", "HEAD")
        tests = data["categories"]["tests"]
        self.assertEqual(tests["fixtures"]["added"], ["tests/conftest.py:database"])
        self.assertEqual(tests["count"], 1)

    def test_format_only_source_change_is_excluded(self) -> None:
        self.write("src/app.py", "def alpha():\n    return 1\n")
        self.commit()
        self.write("src/app.py", "def alpha():\n    return   1\n")

        data = self.report("--baseline", "HEAD")
        self.assertEqual(data["categories"]["functions"]["count"], 0)
        self.assertTrue(data["dedup"]["format_only"])

    def test_modified_test_file_without_case_delta_counts_as_script(self) -> None:
        self.write("tests/test_runner.py", "def helper():\n    return 1\n")
        self.commit()
        self.write("tests/test_runner.py", "def helper():\n    return 2\n")

        data = self.report("--baseline", "HEAD")
        tests = data["categories"]["tests"]
        self.assertEqual(tests["test_cases"]["added"], 0)
        self.assertEqual(tests["test_cases"]["modified"], 0)
        self.assertEqual(tests["changed_test_scripts"], ["tests/test_runner.py"])
        self.assertEqual(tests["count"], 1)

    # -- feature registry -------------------------------------------------
    def test_feature_registry_added_and_description_modified(self) -> None:
        self.write(
            "features.json",
            json.dumps(
                {
                    "features": [
                        {"id": "F01.001", "description": "old"},
                        {"id": "F01.002", "description": "same"},
                    ]
                },
                ensure_ascii=False,
            ),
        )
        self.commit()
        self.write(
            "features.json",
            json.dumps(
                {
                    "features": [
                        {"id": "F01.001", "description": "new"},
                        {"id": "F01.002", "description": "same"},
                        {"id": "F01.003", "description": "added"},
                    ]
                },
                ensure_ascii=False,
            ),
        )

        data = self.report("--baseline", "HEAD", "--feature-registry", "features.json")
        functions = data["categories"]["functions"]
        self.assertEqual(functions["feature_ids_added"], ["F01.003"])
        self.assertEqual(functions["feature_descriptions_modified"], ["F01.001"])
        self.assertEqual(functions["count"], 2)
        self.assertNotIn("features.json", data["categories"]["docs"]["files"])

    def test_feature_registry_shape_error(self) -> None:
        self.write("features.json", '{"features": {}}')
        self.commit()
        self.write("features.json", '{"features": []}')

        result = self.run_cli(
            "--baseline", "HEAD", "--feature-registry", "features.json"
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("features.json", result.stderr)

    # -- docs and actions -------------------------------------------------
    def test_docs_actions_and_baseline_build_autodetect(self) -> None:
        self.write("README.md", "# Readme\n")
        self.commit("V1.0-Build42-20260101")
        self.write("README.md", "# Readme\n\nMore.\n")
        self.write("docs/guide.md", "# Guide\n")

        config = self.json_file(
            "build-accounting.json", {"action_catalog": ["run-tests", "review"]}
        )
        actions = self.json_file(
            "actions.json",
            [
                {
                    "process_id": ident,
                    "status": "completed",
                    "evidence": [f"evidence for {ident}"],
                }
                for ident in ("run-tests", "review")
            ],
        )
        data = self.report(
            "--baseline", "HEAD", "--config", config, "--actions-json", actions
        )
        self.assertEqual(data["baseline"]["build"], 42)
        self.assertEqual(data["categories"]["docs"]["count"], 2)
        self.assertEqual(data["categories"]["actions"]["count"], 2)
        self.assertEqual(
            [action["process_id"] for action in data["categories"]["actions"]["items"]],
            ["run-tests", "review"],
        )
        self.assertEqual(data["total"], 4)
        self.assertEqual(data["computed_build"], 46)
        self.assertEqual(data["adopted_build"], 46)

    def test_baseline_build_override(self) -> None:
        self.write("README.md", "# Readme\n")
        self.commit("no build in subject")
        self.write("README.md", "# Readme 2\n")

        result = self.run_cli("--baseline", "HEAD")
        self.assertEqual(result.returncode, 2)
        self.assertIn("--baseline-build", result.stderr)

        data = self.report("--baseline", "HEAD", "--baseline-build", "7")
        self.assertEqual(data["baseline"]["build"], 7)
        self.assertEqual(data["computed_build"], 8)

    def test_build_override_preserves_computed_and_reason(self) -> None:
        self.write("README.md", "# Readme\n")
        self.commit("V1.0-Build10-20260101")
        self.write("README.md", "# Readme 2\n")

        result = self.run_cli("--baseline", "HEAD", "--build-override", "99")
        self.assertEqual(result.returncode, 2)
        self.assertIn("--build-override-reason", result.stderr)

        data = self.report(
            "--baseline",
            "HEAD",
            "--build-override",
            "99",
            "--build-override-reason",
            "user-specified number",
        )
        self.assertEqual(data["computed_build"], 11)
        self.assertEqual(data["adopted_build"], 99)
        self.assertEqual(data["build_override_reason"], "user-specified number")

    def test_legacy_actions_cannot_count(self) -> None:
        self.write("README.md", "# Readme\n")
        self.commit()
        self.write("README.md", "# Readme 2\n")
        actions = self.repo / "actions.txt"
        actions.write_text("# comment\nfirst\n\nsecond\n", encoding="utf-8")

        self.assertEqual(self.run_cli("--actions-file", str(actions)).returncode, 2)
        self.assertEqual(self.run_cli("--action", "test").returncode, 2)
        self.assertEqual(
            self.run_cli(
                "--adjust", "actions=+1", "--adjust-reason", "bypass"
            ).returncode,
            2,
        )

    # -- adjustments ------------------------------------------------------
    def test_config_group_counts_once(self) -> None:
        self.write("pyproject.toml", "[project]\nversion = '1.0.0'\n")
        self.write("setup.cfg", "[metadata]\nversion = 1.0.0\n")
        self.commit()
        self.write("pyproject.toml", "[project]\nversion = '1.1.0'\n")
        self.write("setup.cfg", "[metadata]\nversion = 1.1.0\n")
        config = self.repo / "build-accounting.json"
        config.write_text(
            json.dumps(
                {
                    "config_groups": [
                        {
                            "name": "version",
                            "globs": ["pyproject.toml", "setup.cfg"],
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )

        data = self.report("--baseline", "HEAD", "--config", str(config))
        self.assertEqual(data["categories"]["config"]["count"], 1)
        self.assertEqual(data["categories"]["config"]["groups"][0]["name"], "version")

    def test_cross_bucket_version_lines_keep_independent_doc_edits(self) -> None:
        self.write("VERSION", "1\n")
        self.write("README.md", "Version: 1\n\nDescription\n")
        self.commit()
        self.write("VERSION", "2\n")
        self.write("README.md", "Version: 2\n\nNew description\n")
        config = self.json_file(
            "rules.json",
            {
                "config_groups": [
                    {
                        "name": "version",
                        "globs": ["VERSION", "README.md"],
                        "cross_bucket": True,
                        "line_patterns": {"README.md": "^Version:"},
                    }
                ]
            },
        )
        report = self.report("--config", config)
        self.assertEqual(
            report["categories"]["config"]["groups"],
            [{"name": "version", "files": ["README.md", "VERSION"]}],
        )
        self.assertEqual(report["categories"]["docs"]["count"], 1)
        self.write("VERSION", "1\n")
        self.write("README.md", "Version: 1\n\nNew description\n")
        report = self.report("--config", config)
        self.assertEqual(report["categories"]["config"]["count"], 0)

    def test_manifest_confirms_non_registry_feature_and_rejects_tampering(self) -> None:
        self.write("README.md", "baseline\n")
        self.commit()
        self.write("workflow.custom", "new feature\n")
        self.write("docs/guide.md", "guide\n")
        self.write("task-list.md", "excluded\n")
        scan = self.run_cli("scan")
        self.assertEqual(scan.returncode, 0, scan.stderr)
        manifest = json.loads(scan.stdout)
        candidate = next(
            entry
            for entry in manifest["items"]
            if entry["files"] == ["workflow.custom"]
        )
        manifest["features"] = [
            {
                "id": "workflow-report",
                "item": candidate["id"],
                "reason": "supports an independent workflow",
                "evidence": ["workflow.custom:report"],
            }
        ]
        path = self.json_file("review.json", manifest)
        report = self.report("--manifest", path)
        self.assertEqual(report["categories"]["functions"]["count"], 1)
        candidate["dedup_key"] = "injected"
        self.json_file("review.json", manifest)
        self.assertEqual(self.run_cli("--manifest", path).returncode, 2)

    def test_source_module_feature_keeps_candidate_beside_changed_function(
        self,
    ) -> None:
        self.write("src/app.py", "def alpha():\n    return 1\n")
        self.commit()
        self.write("src/app.py", "NEW_WORKFLOW = True\n\ndef alpha():\n    return 2\n")
        scan = self.run_cli("scan")
        self.assertEqual(scan.returncode, 0, scan.stderr)
        manifest = json.loads(scan.stdout)
        candidate = next(
            (entry for entry in manifest["items"] if entry["status"] == "needs_review"),
            None,
        )
        self.assertIsNotNone(candidate)
        manifest["features"] = [
            {
                "id": "workflow",
                "item": candidate["id"],
                "reason": "independent entry",
                "evidence": ["src/app.py:NEW_WORKFLOW"],
            }
        ]
        path = self.json_file("review.json", manifest)
        self.assertEqual(
            self.report("--manifest", path)["categories"]["functions"]["count"], 2
        )

    def test_python_decorator_change_is_not_a_pure_rename(self) -> None:
        self.write("src/example.py", "@old\ndef alpha():\n    return 1\n")
        self.commit()
        self.write("src/example.py", "@new\ndef beta():\n    return 1\n")
        report = self.report()
        self.assertEqual(report["categories"]["functions"]["count"], 1)
        self.assertEqual(report["dedup"]["moved_functions"], [])

    def test_generic_rename_and_literal_change(self) -> None:
        self.write("src/example.js", 'function alpha() { return "a b"; }\n')
        self.commit()
        self.write("src/example.js", 'function beta() { return "a b"; }\n')
        self.assertEqual(self.report()["categories"]["functions"]["count"], 0)
        self.write("src/example.js", 'function alpha() { return "ab"; }\n')
        self.assertEqual(self.report()["categories"]["functions"]["count"], 1)

    def test_semantic_config_difference_keeps_scalar_type(self) -> None:
        self.write("package.json", '{"enabled": 1}\n')
        self.write("settings.yml", "enabled: 1\n")
        self.commit()
        self.write("package.json", '{"enabled": true}\n')
        self.write("settings.yml", "enabled: true\n")
        self.assertEqual(self.report()["categories"]["config"]["count"], 2)

    @unittest.skipUnless(find_spec("yaml"), "PyYAML is optional")
    def test_yaml_semantic_format_only(self) -> None:
        self.write("settings.yml", "key: [1, 2]\n")
        self.commit()
        self.write("settings.yml", "key:\n  - 1\n  - 2\n")
        self.assertEqual(self.report()["categories"]["config"]["count"], 0)

    def test_delete_only_markdown_breakdown_and_same_name_docs(self) -> None:
        self.write("src/app.py", "def obsolete():\n    return 1\n")
        self.commit()
        (self.repo / "src/app.py").unlink()
        self.write("docs/one/guide.md", "one\n")
        self.write("docs/two/guide.md", "two\n")
        result = self.run_cli()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("`src/app.py` 1（新增 0、修改 0、删除 1）", result.stdout)
        self.assertIn("`docs/one/guide.md`", result.stdout)
        self.assertIn("`docs/two/guide.md`", result.stdout)

    def test_identical_documents_count_once(self) -> None:
        self.write("docs/a.md", "# Same\n")
        self.write("docs/b.md", "# Same\n")
        self.commit()
        self.write("docs/a.md", "# Same\n\nbody\n")
        self.write("docs/b.md", "# Same\n\nbody\n")

        data = self.report("--baseline", "HEAD")
        self.assertEqual(data["categories"]["docs"]["count"], 1)
        self.assertEqual(
            data["dedup"]["duplicate_docs"],
            [{"kept": "docs/a.md", "duplicate": "docs/b.md"}],
        )

    def test_repeated_actions_count_once(self) -> None:
        self.write("README.md", "# Readme\n")
        self.commit()
        self.write("README.md", "# Readme 2\n")

        config = self.json_file(
            "build-accounting.json", {"action_catalog": ["run-tests", "review"]}
        )
        actions = self.json_file(
            "actions.json",
            [
                {"process_id": ident, "status": "completed", "evidence": [evidence]}
                for ident, evidence in (
                    ("run-tests", "first"),
                    ("run-tests", "second"),
                    ("review", "third"),
                )
            ],
        )
        data = self.report(
            "--baseline", "HEAD", "--config", config, "--actions-json", actions
        )
        self.assertEqual(data["categories"]["actions"]["count"], 2)
        self.assertEqual(
            [action["process_id"] for action in data["dedup"]["duplicate_actions"]],
            ["run-tests"],
        )

    def test_adjustments_apply_and_are_recorded(self) -> None:
        self.write("tests/test_api.py", "def test_one():\n    assert True\n")
        self.commit()
        self.write(
            "tests/test_api.py",
            "def test_one():\n    assert 1 == 1\n\n\ndef test_two():\n    assert True\n",
        )

        data = self.report(
            "--baseline",
            "HEAD",
            "--adjust",
            "tests=-1",
            "--adjust-reason",
            "duplicate coverage",
        )
        self.assertEqual(data["categories"]["tests"]["test_cases"]["modified"], 1)
        self.assertEqual(data["categories"]["tests"]["count"], 1)
        self.assertEqual(
            data["adjustments"],
            [{"category": "tests", "delta": -1, "reason": "duplicate coverage"}],
        )

    def test_adjustment_unknown_category(self) -> None:
        self.write("README.md", "# Readme\n")
        self.commit()
        self.write("README.md", "# Readme 2\n")
        result = self.run_cli("--baseline", "HEAD", "--adjust", "nope=1")
        self.assertEqual(result.returncode, 2)
        self.assertIn("nope", result.stderr)

    # -- untracked / exclusions / rename ---------------------------------
    def test_untracked_included_by_default_and_excluded_with_flag(self) -> None:
        self.write("README.md", "# Readme\n")
        self.commit()
        self.write("src/new.py", "def added():\n    return 1\n")

        data = self.report("--baseline", "HEAD")
        self.assertEqual(
            data["categories"]["functions"]["source_functions"]["added"], 1
        )

        data = self.report("--baseline", "HEAD", "--no-untracked")
        self.assertEqual(
            data["categories"]["functions"]["source_functions"]["added"], 0
        )

    def test_ledger_and_results_are_excluded(self) -> None:
        self.write("task-list.md", "# Ledger\n")
        self.write("tests/results/run.json", "{}\n")
        self.commit()
        self.write("task-list.md", "# Ledger\n\nrow\n")
        self.write("tests/results/run.json", '{"ok": true}\n')
        self.write("src/app.py", "def added():\n    return 1\n")

        data = self.report("--baseline", "HEAD")
        self.assertEqual(data["categories"]["functions"]["count"], 1)
        self.assertEqual(data["categories"]["docs"]["count"], 0)
        self.assertIn("task-list.md", data["excluded"])
        self.assertIn("tests/results/run.json", data["excluded"])

    def test_skill_directory_docs_are_not_excluded(self) -> None:
        self.write("skills/pkg/SKILL.md", "# Skill\n")
        self.write("VERSION", "V0.1.0\n")
        self.commit()
        self.write("skills/pkg/SKILL.md", "# Skill 2\n")
        self.write("VERSION", "V0.2.0\n")

        data = self.report("--baseline", "HEAD")
        self.assertEqual(data["categories"]["docs"]["files"], ["skills/pkg/SKILL.md"])
        self.assertEqual(data["categories"]["config"]["files"], ["VERSION"])

    def test_rename_with_changes_is_substantive(self) -> None:
        self.write("src/old.py", "def alpha():\n    return 1\n")
        self.commit()
        self.git("mv", "src/old.py", "src/new.py")
        self.write("src/new.py", "def alpha():\n    return 2\n")

        data = self.report("--baseline", "HEAD")
        source = data["categories"]["functions"]["source_functions"]
        self.assertEqual(source["added"], 0)
        self.assertEqual(source["deleted"], 0)
        self.assertEqual(source["modified"], 1)
        self.assertEqual(source["items"]["modified"], ["src/new.py:alpha"])

    # -- non-Python fallback ---------------------------------------------
    def test_javascript_regex_fallback(self) -> None:
        self.write(
            "web/app.js",
            "function alpha() {\n  return 1;\n}\n",
        )
        self.commit()
        self.write(
            "web/app.js",
            "function alpha() {\n  return 2;\n}\n\nfunction beta() {\n  return 3;\n}\n",
        )

        data = self.report("--baseline", "HEAD")
        source = data["categories"]["functions"]["source_functions"]
        self.assertEqual(source["added"], 1)
        self.assertEqual(source["modified"], 1)
        self.assertEqual(data["categories"]["functions"]["count"], 2)

    def test_unknown_language_counts_file_once_with_warning(self) -> None:
        self.write("src/thing.xyz", "alpha\n")
        self.commit()
        self.write("src/thing.xyz", "alpha changed\n")

        data = self.report("--baseline", "HEAD", "--source-glob", "**/*.xyz")
        source = data["categories"]["functions"]["source_functions"]
        self.assertEqual(source["modified"], 1)
        self.assertTrue(
            any("unparsed_source" in warning for warning in data["warnings"])
        )

    def test_unstaged_unknown_language_move_is_not_added_and_deleted(self) -> None:
        old = self.write("src/thing.xyz", "alpha  beta\n")
        self.commit()
        old.rename(self.repo / "src/moved.xyz")
        report = self.report("--source-glob", "**/*.xyz")
        self.assertEqual(report["categories"]["functions"]["count"], 0)
        self.assertEqual(len(report["dedup"]["moved_functions"]), 1)

    def test_rename_with_deletion_cites_the_baseline_path(self) -> None:
        source = "# header for rename detection\n" * 20
        source += "def keep():\n    return 1\n\ndef obsolete():\n    return 2\n"
        self.write("src/old.py", source)
        self.commit()
        self.git("mv", "src/old.py", "src/new.py")
        self.write("src/new.py", source[: source.index("\ndef obsolete")])
        report = self.report()
        functions = report["categories"]["functions"]
        self.assertEqual(functions["count"], 1)
        self.assertEqual(
            functions["source_functions"]["items"]["deleted"], ["src/old.py:obsolete"]
        )

    # -- errors -----------------------------------------------------------
    def test_not_a_git_repository(self) -> None:
        plain = tempfile.TemporaryDirectory()
        self.addCleanup(plain.cleanup)
        result = subprocess.run(
            [sys.executable, str(BUILD_CLI), "--repo", plain.name],
            text=True,
            capture_output=True,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("Git", result.stderr)

    def test_missing_baseline_ref(self) -> None:
        self.write("README.md", "# Readme\n")
        self.commit()
        result = self.run_cli("--baseline", "does-not-exist")
        self.assertEqual(result.returncode, 1)
        self.assertIn("does-not-exist", result.stderr)

    def test_invalid_config(self) -> None:
        self.write("README.md", "# Readme\n")
        self.commit()
        self.write("bad.json", "{not json")
        result = self.run_cli("--baseline", "HEAD", "--config", "bad.json")
        self.assertEqual(result.returncode, 2)
        self.assertIn("bad.json", result.stderr)

    def test_report_path_cannot_overwrite_input(self) -> None:
        self.write("src/app.py", "def alpha():\n    return 1\n")
        self.commit()
        self.write("src/app.py", "def alpha():\n    return 2\n")
        before = (self.repo / "src/app.py").read_text(encoding="utf-8")

        result = self.run_cli("--baseline", "HEAD", "--report", "src/app.py")
        self.assertEqual(result.returncode, 2)
        self.assertEqual((self.repo / "src/app.py").read_text(encoding="utf-8"), before)
        self.assertEqual(
            self.run_cli("--target", "HEAD", "--report", "src/app.py").returncode, 2
        )
        self.assertEqual(self.run_cli("scan", "--output", "src/app.py").returncode, 2)
        self.assertIn("src/app.py", result.stderr)

    def test_custom_excludes_cannot_reinclude_ledger_or_locks(self) -> None:
        self.write("README.md", "baseline\n")
        self.commit()
        paths = {
            "docs/task-list.md",
            "task-list.backup.bak",
            "docs/稿件冲突.md",
            "packages/demo/package-lock.json",
        }
        for path in paths:
            self.write(path, "new bytes\n")
        report = self.report("--exclude-glob", "unrelated/*", "--doc-glob", "**/*")
        self.assertEqual(report["total"], 0)
        self.assertEqual(set(report["excluded"]), paths)

    # -- report safety and language --------------------------------------
    def test_markdown_report_is_preview_safe(self) -> None:
        self.write("src/app.py", "def alpha():\n    return 1\n")
        self.commit()
        self.write("src/app.py", "def alpha():\n    return 2\n")
        report_path = self.repo / "report.md"

        result = self.run_cli("--baseline", "HEAD", "--report", str(report_path))
        self.assertEqual(result.returncode, 0, result.stderr)
        text = report_path.read_text(encoding="utf-8")
        self.assertIn("## Build 核算", text)

        table_lines = [line for line in text.splitlines() if line.startswith("|")]
        self.assertGreaterEqual(len(table_lines), 6)
        for line in table_lines:
            self.assertTrue(line.endswith("|"), line)
            # CommonMark code spans on the row must be balanced.
            spans = re.findall(r"`+", line)
            self.assertEqual(len(spans) % 2, 0, line)

    def test_english_report(self) -> None:
        self.write("README.md", "# Readme\n")
        self.commit()
        self.write("README.md", "# Readme 2\n")
        result = self.run_cli("--baseline", "HEAD", "--lang", "en")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("## Build accounting", result.stdout)

    def test_unicode_path(self) -> None:
        self.write("设计/说明.md", "# 说明\n")
        self.commit()
        self.write("设计/说明.md", "# 说明\n\n补充\n")

        data = self.report("--baseline", "HEAD")
        self.assertEqual(data["categories"]["docs"]["count"], 1)
        self.assertEqual(data["categories"]["docs"]["files"], ["设计/说明.md"])


if __name__ == "__main__":
    unittest.main()
