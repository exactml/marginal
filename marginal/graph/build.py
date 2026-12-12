"""The one place that decides how the repo's code graph is built."""

from __future__ import annotations

from pathlib import Path

from marginal.graph.languages.python import build_symbol_graph
from marginal.graph.languages.typescript import build_typescript_graph
from marginal.graph.schema import SymbolGraph

__all__ = ["build_graph"]


def build_graph(repo_root: Path | str) -> SymbolGraph:
    """The code graph for `repo_root`, built from source by each language's builder."""
    return _from_source(repo_root)


def _from_source(repo_root: Path | str) -> SymbolGraph:
    """Python's `ast` graph and the TypeScript/JavaScript tree-sitter graph, merged.

    The two cover disjoint files, and each resolves calls only among its own
    files, so the merge is a plain union.
    """
    python = build_symbol_graph(repo_root)
    typescript = build_typescript_graph(repo_root)
    return SymbolGraph(
        definitions={**python.definitions, **typescript.definitions},
        callers={**python.callers, **typescript.callers},
        unparsed_files=[*python.unparsed_files, *typescript.unparsed_files],
    )
