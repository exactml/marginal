"""Layer 1, language-agnostic symbol intelligence: the code graph read from a
SCIP index."""

from __future__ import annotations

import sys
from pathlib import Path

from marginal.graph.indexes.scip import read_scip_index
from marginal.graph.schema import SymbolGraph

__all__ = ["ScipIndexReader"]


class ScipIndexReader:
    """Reads the SCIP index a workflow built at `repo_root`, if there's a usable one."""

    def __init__(self, repo_root: Path) -> None:
        self._root = repo_root

    def read(self, scip_index: Path | str | None) -> tuple[SymbolGraph, set[str]] | None:
        """`read_scip_index` for `scip_index` (relative to the repo root), or
        `None` when there's no such file or it can't be read (with a warning)."""
        if scip_index is None or not (self._root / scip_index).is_file():
            return None
        try:
            return read_scip_index(self._root / scip_index, self._root)
        # Any failure, not only GraphError: a malformed index (an empty `range`)
        # must fall back to source, not drop the whole graph.
        except Exception as exc:  # noqa: BLE001
            print(
                f"marginal review: warning: couldn't read SCIP index {scip_index}, "
                f"using the built-in code graph: {exc}",
                file=sys.stderr,
            )
            return None
