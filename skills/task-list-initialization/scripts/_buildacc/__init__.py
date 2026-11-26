"""Internal implementation package for ``build_accounting_cli.py``.

Kept separate from ``_tasklist`` because Build accounting is a Git-repository
concern, not a task-ledger concern: it must remain usable from any project
without importing the ledger write path (or its file lock).
"""

from __future__ import annotations

__all__: list[str] = []
