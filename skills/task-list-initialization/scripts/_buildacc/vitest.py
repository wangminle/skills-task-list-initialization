"""Read Vitest definitions without importing or executing the test source."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from .pyfuncs import FunctionSpan

_PARSER = Path(__file__).with_name("vitest_ast.cjs")


def analyze_vitest(repo: Path, files: list[tuple[str, str]]) -> list[dict[str, Any]]:
    if not files:
        return []
    payload = {
        "repo": str(repo),
        "files": [{"file": path, "text": text} for path, text in files],
    }
    try:
        result = subprocess.run(
            ["node", str(_PARSER)],
            input=json.dumps(payload),
            capture_output=True,
            encoding="utf-8",
            timeout=60,
            check=True,
        )
        reports = json.loads(result.stdout)
        if len(reports) == len(files):
            return reports
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return [
        {"error": "Vitest AST parser unavailable (requires Node.js and TypeScript)"}
        for _ in files
    ]


def vitest_spans(report: dict[str, Any]) -> dict[str, FunctionSpan]:
    return {
        case["name"]: FunctionSpan(
            qualname=case["name"],
            start=case["start"],
            end=case["start"],
            text=case["text"],
            semantic_key="vitest:" + case["key"],
            move_key="vitest:" + case["key"],
            raw_semantic_key=case["raw"],
        )
        for case in report.get("cases", [])
    }
