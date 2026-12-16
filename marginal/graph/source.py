"""Layer 2, syntax-level symbol intelligence: the code graph parsed from source."""

from __future__ import annotations

import functools
import importlib.util
import sys
from pathlib import Path

from marginal.graph.languages.python import build_python_graph
from marginal.graph.languages.typescript import (
    _TSX_SUFFIXES,
    _TYPESCRIPT_SUFFIXES,
    build_typescript_graph,
)
from marginal.graph.schema import SymbolGraph

__all__ = ["SourceGraphBuilder"]


class SourceGraphBuilder:
    """Parses every tracked file at `repo_root` that a language builder reads:
    Python with `ast`, TypeScript/JavaScript with tree-sitter (the `ts` extra)."""

    def __init__(self, repo_root: Path | str) -> None:
        self._root = repo_root

    def build(self) -> SymbolGraph:
        """Python's graph and the TypeScript/JavaScript graph, merged.

        The two cover disjoint files, and each resolves calls only among its own
        files, so the merge is a plain union. A failure in the TypeScript half
        keeps the Python graph: one language's parser shouldn't cost the other.
        """
        python = build_python_graph(self._root)
        try:
            typescript = build_typescript_graph(self._root)
        except Exception as exc:  # noqa: BLE001 - any tree-sitter failure, not just ImportError
            print(
                f"marginal review: note: code graph skipped TypeScript/JavaScript files ({exc})",
                file=sys.stderr,
            )
            return python
        return SymbolGraph(
            definitions={**python.definitions, **typescript.definitions},
            callers={**python.callers, **typescript.callers},
            unparsed_files=[*python.unparsed_files, *typescript.unparsed_files],
        )

    @staticmethod
    def reads(file: str) -> bool:
        """Whether `build` reads `file`'s definitions."""
        if file.endswith(".py"):
            return True
        return file.endswith((*_TYPESCRIPT_SUFFIXES, *_TSX_SUFFIXES)) and _has_tree_sitter()


@functools.cache
def _has_tree_sitter() -> bool:
    return importlib.util.find_spec("tree_sitter_typescript") is not None
