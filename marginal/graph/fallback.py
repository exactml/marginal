"""The code graph built from source alone, with no precomputed index."""

from __future__ import annotations

from pathlib import Path

from marginal.graph.languages.python import build_symbol_graph
from marginal.graph.languages.typescript import build_typescript_graph
from marginal.graph.schema import SymbolGraph

__all__ = ["build_fallback_graph"]


def build_fallback_graph(repo_root: Path | str) -> SymbolGraph:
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
