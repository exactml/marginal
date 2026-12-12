"""The one place that decides how the repo's code graph is built."""

from __future__ import annotations

import sys
from pathlib import Path

from marginal.graph.indexes.scip import read_scip_index
from marginal.graph.languages.python import build_symbol_graph
from marginal.graph.schema import SymbolGraph

__all__ = ["build_graph"]


def build_graph(repo_root: Path | str, scip_index: Path | str | None = None) -> SymbolGraph:
    """The code graph for `repo_root`.

    With a readable SCIP index at `scip_index` (relative to `repo_root`),
    the files it covers come from the index and every other file from the
    source builders. Without one, or with one that can't be read (a warning
    says why), the whole graph comes from source.
    """
    index = _read_index(Path(repo_root), scip_index)
    source = build_symbol_graph(repo_root)
    return source if index is None else _mix(*index, source)


def _read_index(repo_root: Path, scip_index: Path | str | None):
    if scip_index is None or not (repo_root / scip_index).is_file():
        return None
    try:
        return read_scip_index(repo_root / scip_index, repo_root)
    # Any failure, not only GraphError: a malformed index (an empty `range`)
    # must fall back to source, not drop the whole graph.
    except Exception as exc:  # noqa: BLE001
        print(
            f"marginal review: warning: couldn't read SCIP index {scip_index}, "
            f"using the built-in code graph: {exc}",
            file=sys.stderr,
        )
        return None


def _mix(index: SymbolGraph, indexed: set[str], source: SymbolGraph) -> SymbolGraph:
    """`index` for the files in `indexed`, `source` for the rest.

    A call from an unindexed file to a definition in an indexed one is
    kept under the index's name for that definition, matched by where it
    starts. shortcut: a definition the two place on different lines (say,
    from its decorator) loses those calls; match on the name too if that
    shows up.
    """
    by_place = {(d.file, d.line_start): name for name, d in index.definitions.items()}
    definitions = dict(index.definitions)
    callers = {name: list(sites) for name, sites in index.callers.items()}
    for name, definition in source.definitions.items():
        if definition.file not in indexed:
            definitions.setdefault(name, definition)
    for name, sites in source.callers.items():
        callee = source.definitions.get(name)
        if callee is None:
            continue
        target = by_place.get((callee.file, callee.line_start)) if callee.file in indexed else name
        # The index already holds calls into its own files; a definition it never
        # saw (a file added after it was built) keeps every call the source found.
        outside = (
            [site for site in sites if site.file not in indexed]
            if callee.file in indexed
            else sites
        )
        if target is not None and outside:
            callers.setdefault(target, []).extend(outside)
    return SymbolGraph(
        definitions=definitions,
        callers=callers,
        unparsed_files=[f for f in source.unparsed_files if f not in indexed],
    )
