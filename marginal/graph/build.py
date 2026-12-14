"""The one place that decides how the repo's code graph is built."""

from __future__ import annotations

import functools
import importlib.util
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from marginal.graph.indexes.scip import read_scip_index
from marginal.graph.languages.python import build_python_graph
from marginal.graph.languages.typescript import (
    _TSX_SUFFIXES,
    _TYPESCRIPT_SUFFIXES,
    build_typescript_graph,
)
from marginal.graph.schema import CallSite, SymbolGraph

__all__ = ["build_graph"]

# Files changed between two commits, shaped like `GitHubClient.get_compare_files`.
Compare = Callable[[str, str], list[dict[str, object]]]
_SHA = re.compile(r"[0-9a-f]{7,64}")  # sha1 or sha256
# GitHub's compare API lists at most this many files and doesn't page them.
_COMPARE_LIMIT = 300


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
    commit isn't in the clone. Without one, or with one that can't be read
    (a warning says why), the whole graph comes from source.
    """
    root = Path(repo_root)
    index = _read_index(root, scip_index)
    source = _from_source(repo_root)
    if index is None:
        return source
    graph, files = index
    in_index = {d.file for d in graph.definitions.values()} | {
        site.file for sites in graph.callers.values() for site in sites
    }
    changed = _changed_since_index(root, Path(str(scip_index) + ".commit"), compare)
    if changed is None:
        print(
            f"marginal review: warning: SCIP index {scip_index} is more than "
            f"{_COMPARE_LIMIT} files behind, using the built-in code graph",
            file=sys.stderr,
        )
        changed = in_index
    # A file no source builder reads (Go, Java, or TS without the `ts` extra)
    # keeps its index data even when stale: it's all there is for it.
    unread = {f for f in in_index if not _source_reads(f) and (root / f).is_file()}
    indexed = (files - changed) | unread
    stale = {d.file for d in graph.definitions.values()} - indexed
    if stale:
        print(
            f"marginal review: note: {len(stale)} file(s) changed since {scip_index} "
            "was built; their callers come from the built-in code graph",
            file=sys.stderr,
        )
    return _mix(graph, indexed, source)


def _changed_since_index(
    repo_root: Path, commit_file: Path, compare: Compare | None
) -> set[str] | None:
    """The files changed from the commit in `commit_file` to the checkout,
    working tree included: empty when that's unknown, `None` past the
    compare API's limit."""
    try:
        commit = (repo_root / commit_file).read_text().strip()
    except (OSError, UnicodeDecodeError):
        return set()
    if not _SHA.fullmatch(commit):
        return set()
    try:
        names = _git(repo_root, "diff", "-z", "--name-only", "--no-renames", "--relative", commit)
        return set(names.split("\0")) - {""}
    except subprocess.CalledProcessError:
        pass  # a shallow clone doesn't have the commit
    if compare is None:
        return set()
    head = _git(repo_root, "rev-parse", "HEAD").strip()
    try:
        # Both ways: GitHub compares from the common ancestor, and the index
        # may be on a newer `main` than the checkout.
        sides = [compare(commit, head), compare(head, commit)]
    except Exception as exc:  # noqa: BLE001 - a commit GitHub doesn't know, no token, ...
        print(
            f"marginal review: warning: couldn't list files changed since {commit[:7]}: {exc}",
            file=sys.stderr,
        )
        return set()
    if any(len(side) >= _COMPARE_LIMIT for side in sides):
        return None
    files = [*sides[0], *sides[1]]
    names = {str(f["filename"]) for f in files} | {
        str(f["previous_filename"]) for f in files if f.get("previous_filename")
    }
    # GitHub's paths start at the repo's top folder; `repo_root` may be below it.
    below = _git(repo_root, "rev-parse", "--show-prefix").strip()
    uncommitted = _git(repo_root, "diff", "-z", "--name-only", "--no-renames", "--relative", "HEAD")
    return {name.removeprefix(below) for name in names if name.startswith(below)} | (
        set(uncommitted.split("\0")) - {""}
    )


def _source_reads(file: str) -> bool:
    """Whether `_from_source` builds `file`'s definitions."""
    if file.endswith(".py"):
        return True
    return file.endswith((*_TYPESCRIPT_SUFFIXES, *_TSX_SUFFIXES)) and _has_tree_sitter()


@functools.cache
def _has_tree_sitter() -> bool:
    return importlib.util.find_spec("tree_sitter_typescript") is not None


def _git(repo_root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo_root, capture_output=True, check=True, text=True
    ).stdout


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

    The index's own calls from an indexed file into a definition in a file
    that changed since it was built (precise ones, such as through an
    alias) are kept under the source definition with the same name.
    """
    by_place = {
        (d.file, d.line_start): name for name, d in index.definitions.items() if d.file in indexed
    }
    definitions = {n: d for n, d in index.definitions.items() if d.file in indexed}
    callers = {
        name: [site for site in sites if site.file in indexed]
        for name, sites in index.callers.items()
        if name in definitions
    }
    for name, definition in source.definitions.items():
        if definition.file not in indexed:
            definitions.setdefault(name, definition)
    for name, definition in index.definitions.items():
        target = None if definition.file in indexed else _same_name(name, definition.file, source)
        sites = [site for site in index.callers.get(name, []) if site.file in indexed]
        if target is not None and sites:
            callers.setdefault(target, []).extend(sites)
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
        callers={name: _unique(sites) for name, sites in callers.items()},
        unparsed_files=[f for f in source.unparsed_files if f not in indexed],
    )


def _same_name(index_name: str, file: str, source: SymbolGraph) -> str | None:
    """The source definition in `file` with the index's `index_name`:
    `shop.order/Order#save` is `shop.order.Order.save` in the Python graph,
    and `src/order.ts/Order#save` is `<file>:Order.save` in the TypeScript one."""
    module, _, tail = index_name.rpartition("/")
    short = tail.replace("#", ".")
    for name in (f"{module}.{short}", f"{file}:{short}"):
        definition = source.definitions.get(name)
        if definition is not None and definition.file == file:
            return name
    # A `src/` layout: the Python graph names the module from the path, `src.shop.order`.
    below = [
        name
        for name, definition in source.definitions.items()
        if definition.file == file and name.endswith(f".{module}.{short}")
    ]
    return below[0] if len(below) == 1 else None


def _unique(sites: list[CallSite]) -> list[CallSite]:
    """`sites` without repeats: the index and the source can find the same call."""
    return list({(site.file, site.line): site for site in sites}.values())


def _from_source(repo_root: Path | str) -> SymbolGraph:
    """Python's `ast` graph and the TypeScript/JavaScript tree-sitter graph, merged.

    The two cover disjoint files, and each resolves calls only among its own
    files, so the merge is a plain union. A failure in the TypeScript half
    keeps the Python graph: one language's parser shouldn't cost the other.
    """
    python = build_python_graph(repo_root)
    try:
        typescript = build_typescript_graph(repo_root)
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
