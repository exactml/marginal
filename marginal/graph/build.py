"""The one place that decides how the repo's code graph is built.

Four layers, each a class:

1. `ScipIndexReader` (language-agnostic symbol intelligence) reads a SCIP index.
2. `SourceGraphBuilder` (syntax-level symbol intelligence) parses the source.
3. `ChangeDetector` (change detection) lists files changed since the index.
4. `SymbolReconciler` (symbol reconciliation) picks a side per file and merges.
"""

from __future__ import annotations

from pathlib import Path

from marginal.graph.changes import ChangeDetector, Compare
from marginal.graph.index import ScipIndexReader
from marginal.graph.reconcile import SymbolReconciler
from marginal.graph.schema import SymbolGraph
from marginal.graph.source import SourceGraphBuilder

__all__ = ["Compare", "build_graph"]


def build_graph(
    repo_root: Path | str,
    scip_index: Path | str | None = None,
    compare: Compare | None = None,
) -> SymbolGraph:
    """The code graph for `repo_root`.

    With a readable SCIP index at `scip_index` (relative to `repo_root`),
    the files it covers come from the index and every other file from the
    source builders. A file changed since the index was built comes from
    source too: the commit it was built from is read from `<scip_index>.commit`,
    and the changed files from `git diff`, or from `compare` when that
    commit isn't in the clone. When neither can list them, every file a
    source builder reads comes from source. Without an index, or with one
    that can't be read (a warning says why), the whole graph comes from source.
    """
    root = Path(repo_root)
    index = ScipIndexReader(root).read(scip_index)
    source_builder = SourceGraphBuilder(repo_root)
    source = source_builder.build()
    if index is None:
        return source
    graph, files = index
    changes = ChangeDetector(root, compare).since(Path(str(scip_index) + ".commit"))
    reconciler = SymbolReconciler(root, source_builder.reads, str(scip_index))
    return reconciler.reconcile(graph, files, source, changes)
