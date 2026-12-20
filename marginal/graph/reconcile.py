"""Layer 4, symbol reconciliation: one graph from the index and the source."""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path

from marginal.graph.changes import COMPARE_LIMIT, Changes
from marginal.graph.schema import CallSite, SymbolGraph

__all__ = ["SymbolReconciler"]


class SymbolReconciler:
    """Picks the index or the source for each file, then merges the two.

    `reads` says whether a source builder reads a file; `index_name` names
    the index in warnings.
    """

    def __init__(self, repo_root: Path, reads: Callable[[str], bool], index_name: str) -> None:
        self._root = repo_root
        self._reads = reads
        self._index_name = index_name

    def reconcile(
        self, index: SymbolGraph, files: set[str], source: SymbolGraph, changes: Changes
    ) -> SymbolGraph:
        """`index` for the files in `files` that didn't change since it was
        built, `source` for every other file."""
        in_index = {d.file for d in index.definitions.values()} | {
            site.file for sites in index.callers.values() for site in sites
        }
        changed: set[str] = set(changes.files)
        if changes.status in ("too_many", "uncompared"):
            behind = (
                f"is more than {COMPARE_LIMIT} files behind"
                if changes.status == "too_many"
                else "was built from a commit marginal couldn't compare"
            )
            print(
                f"marginal review: warning: SCIP index {self._index_name} {behind}, "
                "using the built-in code graph for every file it reads",
                file=sys.stderr,
            )
            changed = in_index
        # A file no source builder reads (Go, Java, or TS without the `ts` extra)
        # keeps its index data even when stale: it's all there is for it. Its
        # callers are marked stale unless the index is proven current for it.
        unread = {f for f in in_index if not self._reads(f) and (self._root / f).is_file()}
        current = files - set(changes.files) if changes.status == "known" else set()
        kept_stale = unread - current
        indexed = (files - changed) | unread
        unresolved = set(index.unresolved_files) - changed
        if unresolved:
            print(
                f"marginal review: note: {len(unresolved)} file(s) import this repo's own code "
                f"that {self._index_name} couldn't resolve (install the project before "
                "indexing); their callers come from the built-in code graph",
                file=sys.stderr,
            )
        stale = {d.file for d in index.definitions.values()} - indexed - unresolved
        if stale:
            print(
                f"marginal review: note: {len(stale)} file(s) changed since "
                f"{self._index_name} was built; their callers come from the built-in code graph",
                file=sys.stderr,
            )
        graph = _merge(index, indexed, source)
        for sites in graph.callers.values():
            for site in sites:
                if site.file in kept_stale:
                    site.stale = True
        return graph


def _merge(index: SymbolGraph, indexed: set[str], source: SymbolGraph) -> SymbolGraph:
    """`index` for the files in `indexed`, `source` for the rest.

    A call from an unindexed file to a definition in an indexed one is
    kept under the index's name for that definition, matched by where it
    starts, or by its name in that file when the two start it on different
    lines (the index at a decorator, the source at its `def`).

    The index's own calls from an indexed file into a definition in a file
    that changed since it was built (precise ones, such as through an
    alias) are kept under the source definition with the same name.
    """
    by_place = {
        (d.file, d.line_start): name for name, d in index.definitions.items() if d.file in indexed
    }
    definitions = {n: d for n, d in index.definitions.items() if d.file in indexed}
    index_by_file: dict[str, list[str]] = {}
    for name, definition in definitions.items():
        index_by_file.setdefault(definition.file, []).append(name)
    callers = {
        name: [site for site in sites if site.file in indexed]
        for name, sites in index.callers.items()
        if name in definitions
    }
    for name, definition in source.definitions.items():
        if definition.file not in indexed:
            definitions.setdefault(name, definition)
    source_by_file: dict[str, list[str]] = {}
    for name, definition in source.definitions.items():
        source_by_file.setdefault(definition.file, []).append(name)
    for name, definition in index.definitions.items():
        if definition.file in indexed:
            continue
        sites = [site for site in index.callers.get(name, []) if site.file in indexed]
        target = _same_name(name, source_by_file.get(definition.file, [])) if sites else None
        if target is not None:
            callers.setdefault(target, []).extend(sites)
    for name, sites in source.callers.items():
        callee = source.definitions.get(name)
        if callee is None:
            continue
        target = (
            by_place.get((callee.file, callee.line_start))
            or _index_name(name, index_by_file.get(callee.file, []))
            if callee.file in indexed
            else name
        )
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
        callers={name: _unique(sites) for name, sites in callers.items()},
        unparsed_files=[f for f in source.unparsed_files if f not in indexed],
    )


def _same_name(index_name: str, names: list[str]) -> str | None:
    """The one of `names` (one file's source definitions) with the index's
    `index_name`: `shop.order/Order#save` is `shop.order.Order.save` in the
    Python graph (`src.shop.order.Order.save` in a `src/` layout) and
    `<file>:Order.save` in the TypeScript one."""
    module, _, tail = index_name.rpartition("/")
    short = tail.replace("#", ".")
    matches = [
        name
        for name in names
        if name == f"{module}.{short}" or name.endswith((f".{module}.{short}", f":{short}"))
    ]
    return matches[0] if len(matches) == 1 else None


def _index_name(source_name: str, names: list[str]) -> str | None:
    """The one of `names` (one file's index definitions) that `_same_name`
    links to `source_name`."""
    matches = [name for name in names if _same_name(name, [source_name]) == source_name]
    return matches[0] if len(matches) == 1 else None


def _unique(sites: list[CallSite]) -> list[CallSite]:
    """`sites` without repeats: the index and the source can find the same call."""
    return list({(site.file, site.line): site for site in sites}.values())
