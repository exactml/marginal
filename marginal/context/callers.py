"""Out-of-diff callers of the definitions a pull request changes."""

from __future__ import annotations

import sys

from marginal.graph import (
    ChangedDefinition,
    SymbolGraph,
    build_graph,
    find_out_of_diff_callers,
)
from marginal.graph.build import Compare


def graph_and_context(
    repo_root: str,
    files: list[dict[str, object]],
    *,
    enabled: bool,
    scip_index: str = "index.scip",
    compare: Compare | None = None,
) -> tuple[SymbolGraph | None, list[ChangedDefinition]]:
    """The code graph and the PR's changed definitions with their out-of-diff
    callers, or `(None, [])`.

    The graph comes from the SCIP index at `scip_index` (relative to
    `repo_root`) for the files it covers, and from source for the rest and
    for the files changed since the index was built (see
    `marginal.graph.build_graph`, which `compare` is passed to).

    `(None, [])` both when `enabled` is `False` and when building the graph
    fails for any reason (`repo_root` isn't a git working tree, `git` isn't
    installed) -- this context is a best-effort addition to the review, never
    something that should fail it, the same way a missing policy file only
    warns rather than aborting.
    """
    if not enabled:
        return None, []
    try:
        graph = build_graph(repo_root, scip_index, compare)
        if graph.unparsed_files:
            shown = ", ".join(graph.unparsed_files[:3])
            more = len(graph.unparsed_files) - 3
            print(
                f"marginal review: warning: code graph skipped {len(graph.unparsed_files)} "
                f"file(s) it couldn't parse: {shown}" + (f" (+{more} more)" if more > 0 else ""),
                file=sys.stderr,
            )
        return graph, find_out_of_diff_callers(graph, files)
    except Exception as exc:
        print(
            f"marginal review: warning: couldn't build code-graph context, skipping: {exc}",
            file=sys.stderr,
        )
        return None, []
