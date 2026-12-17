"""Layer 3, change detection: the files changed since a SCIP index was built."""

from __future__ import annotations

import re
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

__all__ = ["ChangeDetector", "Changes", "Compare"]

# Files changed between two commits, shaped like `GitHubClient.get_compare_files`.
Compare = Callable[[str, str], list[dict[str, object]]]
_SHA = re.compile(r"[0-9a-f]{7,64}")  # sha1 or sha256
# GitHub's compare API lists at most this many files and doesn't page them.
COMPARE_LIMIT = 300


@dataclass(frozen=True)
class Changes:
    """What change detection found.

    `known`: `files` lists every file changed since the index was built.
    `unknown`: no usable commit; `files` is empty.
    `uncompared`: the commit isn't in the clone and the compare API couldn't
    list the changes (or there's no compare API); `files` is empty.
    `too_many`: past the compare API's limit; `files` is empty.
    """

    status: Literal["known", "unknown", "uncompared", "too_many"]
    files: frozenset[str] = frozenset()


_UNKNOWN = Changes("unknown")
_UNCOMPARED = Changes("uncompared")


class ChangeDetector:
    """Lists the files changed between the commit an index was built from and
    the checkout at `repo_root`, working tree included: with `git diff` when
    that commit is in the clone, else with `compare` (GitHub's compare API)."""

    def __init__(self, repo_root: Path, compare: Compare | None = None) -> None:
        self._root = repo_root
        self._compare = compare

    def since(self, commit_file: Path) -> Changes:
        """The files changed since the commit named in `commit_file`
        (relative to the repo root)."""
        try:
            commit = (self._root / commit_file).read_text().strip()
        except (OSError, UnicodeDecodeError):
            return _UNKNOWN
        if not _SHA.fullmatch(commit):
            return _UNKNOWN
        try:
            names = self._git("diff", "-z", "--name-only", "--no-renames", "--relative", commit)
            return Changes("known", frozenset(names.split("\0")) - {""})
        except subprocess.CalledProcessError:
            pass  # a shallow clone doesn't have the commit
        if self._compare is None:
            return _UNCOMPARED
        try:
            head = self._git("rev-parse", "HEAD").strip()
            # Both ways: GitHub compares from the common ancestor, and the index
            # may be on a newer `main` than the checkout.
            sides = [self._compare(commit, head), self._compare(head, commit)]
        except Exception as exc:  # noqa: BLE001 - a commit GitHub doesn't know, no token, ...
            print(
                f"marginal review: warning: couldn't list files changed since {commit[:7]}: {exc}",
                file=sys.stderr,
            )
            return _UNCOMPARED
        if any(len(side) >= COMPARE_LIMIT for side in sides):
            return Changes("too_many")
        files = [*sides[0], *sides[1]]
        names = {str(f["filename"]) for f in files} | {
            str(f["previous_filename"]) for f in files if f.get("previous_filename")
        }
        # GitHub's paths start at the repo's top folder; `repo_root` may be below it.
        try:
            below = self._git("rev-parse", "--show-prefix").strip()
            uncommitted = self._git(
                "diff", "-z", "--name-only", "--no-renames", "--relative", "HEAD"
            )
        except subprocess.CalledProcessError:
            return _UNCOMPARED
        return Changes(
            "known",
            frozenset(name.removeprefix(below) for name in names if name.startswith(below))
            | (frozenset(uncommitted.split("\0")) - {""}),
        )

    def _git(self, *args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=self._root, capture_output=True, check=True, text=True
        ).stdout
