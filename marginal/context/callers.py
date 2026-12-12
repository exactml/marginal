"""Out-of-diff callers of the definitions a pull request changes."""

from __future__ import annotations

import sys
from pathlib import Path

from marginal.graph import (
    ChangedDefinition,
    SymbolGraph,
    build_symbol_graph,
    find_out_of_diff_callers,
    read_scip_index,
)


def graph_and_context(
    repo_root: str,
    files: list[dict[str, object]],
    *,
    enabled: bool,
    scip_index: str = "index.scip",
) -> tuple[SymbolGraph | None, list[ChangedDefinition]]:
    """The code graph and the PR's changed definitions with their out-of-diff
    callers, or `(None, [])`.

    The graph comes from the SCIP index at `scip_index` (relative to
    `repo_root`) when that file exists and reads, otherwise from the
    built-in Python graph.

    `(None, [])` both when `enabled` is `False` and when building the graph
    fails for any reason (`repo_root` isn't a git working tree, `git` isn't
    installed) -- this context is a best-effort addition to the review, never
    something that should fail it, the same way a missing policy file only
    warns rather than aborting.
    """
    if not enabled:
        return None, []
    try:
        graph = _scip_graph(repo_root, scip_index) or build_symbol_graph(repo_root)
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


def _scip_graph(repo_root: str, scip_index: str) -> SymbolGraph | None:
    """The graph read from the SCIP index, or `None` (with a warning when
    the file exists but can't be read) so the caller falls back."""
    index = Path(repo_root) / scip_index
    if not index.is_file():
        return None
    try:
        return read_scip_index(index, Path(repo_root))
    except ImportError:
        reason = "it needs protobuf: pip install 'marginal-review[scip]'"
    except Exception as exc:
        reason = str(exc)
    print(
        f"marginal review: warning: couldn't read SCIP index {scip_index}, "
        f"using the built-in code graph: {reason}",
        file=sys.stderr,
    )
    return None
