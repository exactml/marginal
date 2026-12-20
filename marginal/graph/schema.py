"""The code graph's shape, shared by every language's indexer."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

__all__ = ["CallSite", "Definition", "SymbolGraph"]


class Definition(BaseModel):
    """One function or class definition found while indexing the repo."""

    model_config = ConfigDict(extra="forbid")

    qualified_name: str
    file: str
    line_start: int
    line_end: int


class CallSite(BaseModel):
    """One call expression that resolved to a `Definition`."""

    model_config = ConfigDict(extra="forbid")

    file: str
    line: int
    # Who found the edge: a SCIP index, Python's `ast`, or tree-sitter.
    source: Literal["scip", "ast", "tree_sitter"]
    # How it was linked: by the index's symbol, through the file's import, to a
    # definition in the same file, or as the one definition with that name (a guess).
    resolution: Literal["symbol", "import", "same_file", "name_only"]
    # From an index built before this file changed: its line may have moved.
    stale: bool = False


class SymbolGraph(BaseModel):
    """Every indexed definition, plus the call sites that resolve to each.

    `callers` is keyed by the callee's `qualified_name` (see `Definition`)
    and only ever contains resolvable calls -- an ambiguous or dynamic call
    site is dropped rather than guessed, so a missing entry means "no call
    site resolved to this definition", not "this definition is unused".
    """

    model_config = ConfigDict(extra="forbid")

    definitions: dict[str, Definition] = Field(default_factory=dict)
    callers: dict[str, list[CallSite]] = Field(default_factory=dict)
    # Files that couldn't be parsed, and so add no definitions or calls.
    unparsed_files: list[str] = Field(default_factory=list)
    # Files that import the repo's own code the index couldn't resolve.
    unresolved_files: list[str] = Field(default_factory=list)
