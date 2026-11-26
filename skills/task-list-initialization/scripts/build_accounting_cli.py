#!/usr/bin/env python3
"""Compute a project Build number from a Git diff (read-only).

Counts functions/feature modules, test cases/scripts, config, docs, and
important execution actions -- one point each -- against a baseline commit,
then prints a Markdown accounting table and the new Build number.  See
``references/build-accounting.md`` for the caliber and configuration schema.

Implementation lives under ``_buildacc/`` so the entry stays a thin,
importable shim (same pattern as ``task_list_cli.py``).
"""

from __future__ import annotations

import sys
from pathlib import Path

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from _buildacc.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
