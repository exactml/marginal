"""Read a SCIP index (https://github.com/sourcegraph/scip) into a `SymbolGraph`."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path

from marginal.graph.errors import MissingExtraError, UnreadableIndexError
from marginal.graph.schema import CallSite, Definition, SymbolGraph

__all__ = ["read_scip_index"]

_DEFINITION_ROLE = 1


def read_scip_index(index: Path, repo_root: Path) -> tuple[SymbolGraph, set[str]]:
    """The functions and methods an indexer found, and every reference to
    each from elsewhere in the repo, plus the files the index covers.

    `index` is a SCIP index built by the user's own workflow (marginal never
    runs an indexer); its document paths are taken as relative to
    `repo_root`. A reference counts as a caller whether it's a call or a
    function passed by name (`key=order_size`), except one on an import
    statement. Raises `MissingExtraError` without protobuf (the `scip`
    extra) and `UnreadableIndexError` on an index that can't be read,
    doesn't parse or holds no documents.
    """
    try:
        from google.protobuf.message import DecodeError

        from marginal.graph.indexes import scip_pb2
    except ImportError as exc:
        raise MissingExtraError("it needs protobuf: pip install 'marginal-review[scip]'") from exc

    parsed = scip_pb2.Index()
    try:
        parsed.ParseFromString(index.read_bytes())
    except (OSError, DecodeError) as exc:
        raise UnreadableIndexError(f"{index} isn't a readable SCIP index: {exc}") from exc
    if not parsed.documents:
        raise UnreadableIndexError(f"{index} has no documents")

    definitions: dict[str, Definition] = {}
    names: set[str] = set()
    for document in parsed.documents:
        for occurrence in document.occurrences:
            if occurrence.symbol_roles & _DEFINITION_ROLE and _is_callable(occurrence):
                name = _qualified_name(occurrence.symbol)
                if name in names and occurrence.symbol not in definitions:
                    # Same path in two packages of a monorepo: keep the full symbol.
                    name = occurrence.symbol
                names.add(name)
                definitions[occurrence.symbol] = _definition(
                    name, document.relative_path, occurrence
                )

    callers: dict[str, list[CallSite]] = defaultdict(list)
    for document in parsed.documents:
        import_lines = _import_lines(repo_root / document.relative_path, document.occurrences)
        for occurrence in document.occurrences:
            line = occurrence.range[0]
            if (
                occurrence.symbol in definitions
                and not occurrence.symbol_roles & _DEFINITION_ROLE
                and line not in import_lines
            ):
                callers[definitions[occurrence.symbol].qualified_name].append(
                    CallSite(file=document.relative_path, line=line + 1)
                )

    by_name = {d.qualified_name: d for d in definitions.values()}
    files = {document.relative_path for document in parsed.documents}
    return SymbolGraph(definitions=by_name, callers=dict(callers)), files


def _is_callable(occurrence) -> bool:
    """A method descriptor (`name().`, or `name(+1).` for an overload), or a
    term whose definition spans lines, such as `const f = () => {...}`."""
    symbol = occurrence.symbol
    if symbol.startswith("local "):
        return False
    if symbol.endswith(")."):
        return True
    return symbol.endswith(".") and len(occurrence.enclosing_range) == 4


def _definition(name: str, file: str, occurrence) -> Definition:
    # SCIP ranges are 0-based; a 3-element range is a single line.
    span = occurrence.enclosing_range or occurrence.range
    start = span[0]
    end = span[2] if len(span) == 4 else start
    return Definition(
        qualified_name=name,
        file=file,
        line_start=start + 1,
        line_end=end + 1,
    )


def _qualified_name(symbol: str) -> str:
    """The symbol's descriptors without scheme and package:
    `scip-python python shop 0.1.0 \\`shop.order\\`/Order#save().` becomes
    `shop.order/Order#save`."""
    descriptors = symbol.split(" ", 4)[-1]
    return descriptors.replace("`", "").removesuffix(".").removesuffix("()")


def _is_module(symbol: str) -> bool:
    # scip-typescript names a module `src/\`order.ts\`/`, scip-python `\`shop.order\`/__init__:`.
    return symbol.endswith("/") or symbol.endswith("/__init__:")


def _import_lines(source: Path, occurrences) -> set[int]:
    """0-based lines of the import statements in one document.

    Neither scip-python nor scip-typescript sets the `Import` role, but
    both emit a reference to the imported module on the import statement.
    shortcut: a statement spanning lines is followed by its brackets in the
    source text -- `from m import (` down to `)`, `} from "m"` up to the
    `import {` line -- so a bracket inside a string there could cut it
    short; replace with the parser from the tree-sitter fallback if it does.
    """
    modules = {
        o.range[0]
        for o in occurrences
        if not o.symbol_roles & _DEFINITION_ROLE and _is_module(o.symbol)
    }
    if not modules:
        return set()
    try:
        text = source.read_text().splitlines()
    except (OSError, UnicodeDecodeError):
        return modules
    lines = set(modules)
    for anchor in modules:
        if anchor >= len(text):
            continue
        head = text[anchor].lstrip()
        first = last = anchor
        if head.startswith("}"):
            while first > 0 and not text[first].lstrip().startswith(("import", "export")):
                first -= 1
            if not text[first].lstrip().startswith(("import", "export")):
                first = anchor  # `} = require("m")`: not an import statement
        elif head.startswith("from") and "(" in head and ")" not in head:
            while last + 1 < len(text) and ")" not in text[last]:
                last += 1
        lines.update(range(first, last + 1))
    return lines
