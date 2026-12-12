"""The one place that decides how the repo's code graph is built."""

from __future__ import annotations

from pathlib import Path

from marginal.graph.languages.python import build_symbol_graph
from marginal.graph.schema import SymbolGraph

__all__ = ["build_graph"]


def build_graph(repo_root: Path | str) -> SymbolGraph:
    """The code graph for `repo_root`, built from source by each language's builder."""
    return build_symbol_graph(repo_root)
