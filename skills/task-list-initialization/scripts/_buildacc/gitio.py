"""Thin, testable Git plumbing for Build accounting.

Everything is read-only: resolves a baseline commit and an optional target
commit (defaulting to the working tree), enumerates diffs with rename detection
(``-M``), and reads file bytes from either Git objects or disk.  No command
writes to the repository.
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "Change",
    "GitError",
    "baseline_bytes",
    "baseline_subject",
    "changed_entries",
    "decode_text",
    "ensure_repo",
    "head_commit",
    "is_dirty",
    "resolve_ref",
    "target_bytes",
    "working_bytes",
]


class GitError(RuntimeError):
    """Raised when a git command fails in a way the user must fix."""


@dataclass(frozen=True)
class Change:
    """One entry from ``git diff --name-status`` or ``git ls-files``.

    ``path`` is the target path (new name for renames/copies).
    ``old_path`` is set only for renames/copies and holds the baseline path.
    ``similarity`` is the integer percentage reported by Git (e.g. ``100`` for
    ``R100`` pure renames), or ``None`` for non-rename statuses.
    """

    status: str
    path: str
    old_path: str | None = None
    untracked: bool = False
    similarity: int | None = None

    @property
    def baseline_path(self) -> str:
        return self.old_path or self.path

    @property
    def is_pure_rename(self) -> bool:
        return self.status == "R" and self.similarity == 100


def _run(repo: Path, *args: str) -> bytes:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"},
    )
    if proc.returncode != 0:
        message = proc.stderr.decode("utf-8", "replace").strip()
        raise GitError(message or f"git {' '.join(args)} failed")
    return proc.stdout


def ensure_repo(repo: Path) -> None:
    """Raise ``GitError`` unless ``repo`` is inside a Git work tree."""
    try:
        out = _run(repo, "rev-parse", "--is-inside-work-tree")
    except GitError as exc:
        raise GitError(f"not_git_repo\x00{repo}") from exc
    if out.strip() != b"true":
        raise GitError(f"not_git_repo\x00{repo}")


def resolve_ref(repo: Path, ref: str, *, key: str = "baseline_missing") -> str:
    """Resolve ``ref`` to a full commit SHA (tags/branches/short SHAs work)."""
    try:
        return (
            _run(repo, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}")
            .decode()
            .strip()
        )
    except GitError as exc:
        raise GitError(f"{key}\x00{ref}") from exc


def baseline_subject(repo: Path, ref: str) -> str:
    """First line of the commit message for ``ref``."""
    return (
        _run(repo, "log", "-1", "--format=%s", ref).decode("utf-8", "replace").strip()
    )


def head_commit(repo: Path) -> str:
    """Full SHA of HEAD."""
    return _run(repo, "rev-parse", "HEAD").decode().strip()


def is_dirty(repo: Path) -> bool:
    """True when the working tree has tracked or untracked changes."""
    return bool(_run(repo, "status", "--porcelain").strip())


def repo_root(repo: Path) -> Path:
    ensure_repo(repo)
    return Path(
        _run(repo, "rev-parse", "--show-toplevel").decode().rstrip("\n")
    ).resolve()


def tracked_path(repo: Path, path: str) -> bool:
    return bool(_run(repo, "--literal-pathspecs", "ls-files", "-z", "--", path))


def is_git_metadata(repo: Path, path: Path) -> bool:
    directories = {
        repo / os.fsdecode(_run(repo, "rev-parse", flag).rstrip(b"\n"))
        for flag in ("--absolute-git-dir", "--git-common-dir")
    }
    for candidate in (path, *path.parents):
        for directory in directories:
            try:
                if candidate.samefile(directory):
                    return True
            except (FileNotFoundError, NotADirectoryError):
                continue
    return False


def _parse_name_status_z(raw: bytes) -> list[Change]:
    """Parse ``git diff --name-status -z`` output.

    NUL-delimited output survives non-ASCII paths and spaces.  Normal entries
    are ``STATUS\\0path\\0``; renames/copies are ``R100\\0old\\0new\\0``.
    """
    tokens = raw.split(b"\x00")
    changes: list[Change] = []
    index = 0
    while index < len(tokens):
        status_token = tokens[index]
        if not status_token:
            index += 1
            continue
        decoded_status = status_token.decode("ascii", "replace")
        status = decoded_status[:1]
        similarity: int | None = None
        if len(decoded_status) > 1 and decoded_status[1:].isdigit():
            similarity = int(decoded_status[1:])
        if status in {"R", "C"}:
            if index + 2 >= len(tokens):
                break
            old_path = tokens[index + 1].decode("utf-8", "surrogateescape")
            new_path = tokens[index + 2].decode("utf-8", "surrogateescape")
            changes.append(
                Change(
                    status=status,
                    path=new_path,
                    old_path=old_path,
                    similarity=similarity,
                )
            )
            index += 3
        else:
            if index + 1 >= len(tokens):
                break
            path = tokens[index + 1].decode("utf-8", "surrogateescape")
            changes.append(Change(status=status, path=path, similarity=similarity))
            index += 2
    return changes


def changed_entries(
    repo: Path,
    ref: str,
    *,
    target_ref: str | None = None,
    include_untracked: bool = True,
) -> list[Change]:
    """All tracked changes between ``ref`` and ``target_ref`` (or worktree).

    When ``target_ref`` is provided, performs a pure commit-to-commit diff
    (``git diff --name-status -z -M ref target_ref --``) and ignores the
    working tree / untracked files so historical Build intervals are reproducible.
    """
    if target_ref is not None:
        raw = _run(repo, "diff", "--name-status", "-z", "-M", ref, target_ref, "--")
        changes = _parse_name_status_z(raw)
        changes.sort(key=lambda change: change.path)
        return changes

    tracked = _parse_name_status_z(
        _run(
            repo,
            "-c",
            "diff.autoRefreshIndex=false",
            "diff",
            "--name-status",
            "-z",
            "-M",
            ref,
            "--",
        )
    )
    changes = []
    seen_paths = {change.path for change in tracked}
    for change in tracked:
        removed_path = (
            change.path
            if change.status == "D"
            else (
                change.old_path
                if change.status == "R" and change.old_path not in seen_paths
                else None
            )
        )
        if removed_path is not None:
            live = working_bytes(repo, removed_path)
            if live is not None:
                seen_paths.add(removed_path)
                if live != baseline_bytes(repo, ref, removed_path):
                    changes.append(Change(status="M", path=removed_path))
                if change.status == "R":
                    changes.append(Change(status="A", path=change.path))
                continue
        changes.append(change)
    if include_untracked:
        raw = _run(repo, "ls-files", "-z", "--others", "--exclude-standard")
        for token in raw.split(b"\x00"):
            if token:
                path = token.decode("utf-8", "surrogateescape")
                if path not in seen_paths:
                    changes.append(Change(status="A", path=path, untracked=True))
    changes.sort(key=lambda change: change.path)
    return changes


def baseline_bytes(repo: Path, ref: str, path: str) -> bytes | None:
    """File bytes at commit ``ref``; ``None`` when the path did not exist there."""
    try:
        return _run(repo, "show", f"{ref}:{path}")
    except GitError:
        return None


def tree_paths(repo: Path, ref: str) -> list[str]:
    raw = _run(repo, "ls-tree", "-r", "--name-only", "-z", ref)
    return [os.fsdecode(path) for path in raw.split(b"\x00") if path]


def working_bytes(repo: Path, path: str) -> bytes | None:
    """Working-tree bytes; ``None`` when the path no longer exists."""
    target = repo / path
    try:
        parent = target.parent.resolve()
        if parent != repo and repo not in parent.parents:
            return None
        if target.is_symlink():
            return os.fsencode(os.readlink(target))
        return target.read_bytes()
    except (FileNotFoundError, IsADirectoryError, NotADirectoryError, PermissionError):
        return None


def target_bytes(repo: Path, target_ref: str | None, path: str) -> bytes | None:
    """File bytes at ``target_ref`` commit, or from the working tree when ``None``."""
    if target_ref is not None:
        return baseline_bytes(repo, target_ref, path)
    return working_bytes(repo, path)


def decode_text(data: bytes | None, *, max_bytes: int) -> tuple[str | None, str | None]:
    """Decode ``data`` to UTF-8 text.

    Returns ``(text, reason)`` where ``reason`` is one of ``None`` (ok),
    ``"binary"``, ``"large"`` or ``"decode"``.
    """
    if data is None:
        return None, None
    if len(data) > max_bytes:
        return None, "large"
    if b"\x00" in data[:8192]:
        return None, "binary"
    try:
        return data.decode("utf-8"), None
    except UnicodeDecodeError:
        return None, "decode"
