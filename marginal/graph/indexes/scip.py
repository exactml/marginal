"""Read a SCIP index (https://github.com/sourcegraph/scip) into a `SymbolGraph`."""

from __future__ import annotations

import functools
import re
import subprocess
from collections import defaultdict
from pathlib import Path, PurePosixPath
from urllib.parse import urlparse
from urllib.request import url2pathname

from marginal.graph.errors import MissingExtraError, UnreadableIndexError
from marginal.graph.schema import CallSite, Definition, SymbolGraph

__all__ = ["read_scip_index"]

_DEFINITION_ROLE = 1


def read_scip_index(index: Path, repo_root: Path) -> tuple[SymbolGraph, set[str]]:
    """The functions and methods an indexer found, and every reference to
    each from elsewhere in the repo, plus the files the index still matches.

    A file where a definition's name isn't at its recorded place in the
    source (the file changed after the index was built) is left out of
    those files; its definitions and references stay in the graph. So is a
    Python file importing the repo's own code the indexer couldn't resolve
    (the project wasn't installed first), listed in `unresolved_files`.

    `index` is a SCIP index built by the user's own workflow (marginal never
    runs an indexer). Its document paths are relative to its project root:
    an indexer run in a package folder (`cd web && scip-typescript index`)
    writes `src/a.ts` for `web/src/a.ts`. A project root outside `repo_root`
    (an index built in another checkout) is taken as `repo_root` itself. A
    document for a file git doesn't track is skipped.
    A reference counts as a caller whether it's a call or a
    function passed by name (`key=order_size`), except one on an import
    statement. Raises `MissingExtraError` without protobuf (the `scip`
    extra) and `UnreadableIndexError` on an index that can't be read,
    doesn't parse, or holds no document for a file in the repo.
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
    # The index can come from the PR itself: a path outside the repo is never read or cited.
    # An untracked file (a `build/lib/` copy the indexer also saw) isn't code the PR has.
    tracked = _tracked_files(repo_root)
    prefix = _root_prefix(repo_root, parsed.metadata.project_root)
    for document in parsed.documents:
        document.relative_path = prefix + document.relative_path
    documents = [
        d
        for d in parsed.documents
        if d.relative_path in tracked and _inside(repo_root, d.relative_path)
    ]
    if not documents:
        raise UnreadableIndexError(
            f"none of the {len(parsed.documents)} files in {index} is a file in this repo "
            f"(project root {parsed.metadata.project_root or 'not set'})"
        )

    hovers = {
        info.symbol: info.documentation[0]
        for document in documents
        for info in document.symbols
        if info.documentation
    }
    definitions: dict[str, Definition] = {}
    names: set[str] = set()
    for document in documents:
        source: list[str] | None = None
        for occurrence in document.occurrences:
            symbol = occurrence.symbol
            if not occurrence.symbol_roles & _DEFINITION_ROLE:
                continue
            hover = hovers.get(symbol, "")
            if not hover and symbol.endswith("#") and not symbol.startswith("local "):
                # No hover to read: take the definition's own source line.
                if source is None:
                    source = _source_lines(repo_root / document.relative_path)
                line = occurrence.range[0]
                hover = source[line] if line < len(source) else ""
            if _is_callable(symbol, hover):
                name = _qualified_name(symbol)
                if name in names and symbol not in definitions:
                    # Same path in two packages of a monorepo: keep the full symbol.
                    name = symbol
                names.add(name)
                definitions[symbol] = _definition(name, document.relative_path, occurrence)

    moved: set[str] = set()
    unresolved: set[str] = set()
    own = _own_modules(tracked)
    callers: dict[str, list[CallSite]] = defaultdict(list)
    for document in documents:
        text = _source_lines(repo_root / document.relative_path)
        if _moved(text, document.occurrences, definitions):
            moved.add(document.relative_path)
        import_lines = _import_lines(text, document.occurrences)
        if document.relative_path.endswith(".py") and _imports_own_unresolved(
            text, document.occurrences, import_lines, own
        ):
            unresolved.add(document.relative_path)
        for occurrence in document.occurrences:
            line = occurrence.range[0]
            if (
                occurrence.symbol in definitions
                and not occurrence.symbol_roles & _DEFINITION_ROLE
                and line not in import_lines
                and (not occurrence.symbol.endswith("#") or _constructs(text, occurrence.range))
            ):
                callers[definitions[occurrence.symbol].qualified_name].append(
                    CallSite(
                        file=document.relative_path,
                        line=line + 1,
                        source="scip",
                        resolution="symbol",
                    )
                )

    by_name = {d.qualified_name: d for d in definitions.values()}
    files = {d.relative_path for d in documents} - moved - unresolved
    graph = SymbolGraph(
        definitions=by_name, callers=dict(callers), unresolved_files=sorted(unresolved - moved)
    )
    return graph, files


_PYTHON_FROM = re.compile(r"\s*from\s+([\w.]+)")
_PYTHON_IMPORT = re.compile(r"\s*import\s+(.+)")
_AS_BEFORE = re.compile(r"\bas\s+$")


def _own_modules(tracked: set[str]) -> set[str]:
    """The dotted names the repo's own Python code imports as, read from
    where Python imports it: the repo root, each folder holding a
    `pyproject.toml`, `setup.py` or `setup.cfg`, and that folder's `src/`.
    `shop` and `shop.order` for `src/shop/order.py` next to a
    `pyproject.toml`; a module deeper in a folder (`dags/databricks.py`)
    isn't importable as `databricks`, so a third-party `databricks` stays
    third-party. Outside `src/`, a folder counts only as a package (with
    an `__init__.py`): `alembic/` holding migrations isn't the `alembic`
    library."""
    projects = {
        str(PurePosixPath(path).parent)
        for path in tracked
        if PurePosixPath(path).name in ("pyproject.toml", "setup.py", "setup.cfg")
    }
    roots = {""} | {"" if p == "." else p + "/" for p in projects}
    roots |= {root + "src/" for root in roots}
    names: set[str] = set()
    for path in tracked:
        if not path.endswith(".py"):
            continue
        for root in roots:
            if not path.startswith(root):
                continue
            parts = path[len(root) : -3].split("/")
            # Outside `src/`, a folder is code only as a package: not `alembic/` beside `alembic`.
            if len(parts) > 1 and not root.endswith("src/"):
                if root + parts[0] + "/__init__.py" not in tracked:
                    continue
            if parts[-1] == "__init__":
                parts.pop()
            names.update(".".join(parts[:j]) for j in range(1, len(parts) + 1))
    return names


def _imports_own_unresolved(
    text: list[str], occurrences, import_lines: set[int], own: set[str]
) -> bool:
    """Whether an import of the repo's own code (a module in `own`) left a
    name unresolved: scip-python names it a `local` symbol when the project
    wasn't installed before indexing (`from shop.order import calc_total`
    in a `src/` layout). A relative import resolves without installing."""
    modules_by_line: dict[int, set[str]] = {}
    modules: set[str] = set()
    for line in sorted(import_lines):
        # A line that doesn't open a statement continues the one above.
        continued = line > 0 and text[line - 1].rstrip().endswith("\\")
        if continued:
            pass  # `from shop.order \` then `    import calc_total`: still `shop.order`
        elif found := _PYTHON_FROM.match(text[line]):
            modules = {found.group(1)}
        elif found := _PYTHON_IMPORT.match(text[line]):
            # `import os, shop.order as so`: every module on the line.
            modules = {part.split()[0] for part in found.group(1).split(",") if part.strip()}
        modules_by_line[line] = modules
    return any(
        occurrence.symbol.startswith("local ")
        and modules_by_line.get(occurrence.range[0], set()) & own
        # scip-python names an alias (`import shop.order as so`) `local` even when resolved.
        and not _AS_BEFORE.search(text[occurrence.range[0]][: occurrence.range[1]])
        for occurrence in occurrences
    )


def _tracked_files(repo_root: Path) -> set[str]:
    result = subprocess.run(
        ["git", "ls-files", "-z", "--cached"],
        cwd=repo_root,
        capture_output=True,
        check=True,
        text=True,
    )
    return set(result.stdout.split("\0")) - {""}


def _root_prefix(repo_root: Path, project_root: str) -> str:
    """`web/` for an index built in `repo_root/web`, otherwise empty."""
    uri = urlparse(project_root)
    if uri.scheme != "file":
        return ""
    folder = Path(url2pathname(uri.path)).resolve()
    root = repo_root.resolve()
    if folder == root or not folder.is_relative_to(root):
        return ""
    return folder.relative_to(root).as_posix() + "/"


def _inside(repo_root: Path, relative_path: str) -> bool:
    root = repo_root.resolve()
    return (
        bool(relative_path)
        and not Path(relative_path).is_absolute()
        and (root / relative_path).resolve().is_relative_to(root)
    )


# The last descriptor's name: `save` in `...Order#save().`, `Order` in `...Order#`.
# A backtick-escaped name (`` `my-name`(). ``) isn't read.
_SHORT_NAME = re.compile(r"(?<![\w$`])([\w$]+)(?:\(\+?\d*\))?[.#]$")


def _moved(text: list[str], occurrences, definitions: dict[str, Definition]) -> bool:
    """Whether a definition, or a reference to one, isn't at its recorded
    place in `text`. A reference may read as an import alias (`ct` after
    `calc_total as ct`)."""
    aliases: dict[str, set[str]] = {}
    for occurrence in occurrences:
        if occurrence.symbol not in definitions:
            continue
        name = _SHORT_NAME.search(occurrence.symbol)
        line, start, end = occurrence.range[0], occurrence.range[1], occurrence.range[-1]
        if name is None or (len(occurrence.range) == 4 and occurrence.range[2] != line):
            continue  # a name we can't read off the symbol, or one spanning lines
        if line >= len(text):
            return True
        short = name.group(1)
        # An import's range can run on past the name: `calc_total as ct`.
        here = re.compile(rf"{re.escape(short)}(?![\w$])")
        found = _at(text[line], start, end)
        # Enough columns for the name and the character after it, in any unit.
        if any(here.match(at) for at in _at(text[line], start, start + 4 * len(short) + 4)):
            continue
        if occurrence.symbol_roles & _DEFINITION_ROLE:
            return True
        if occurrence.symbol.endswith("#") and any(_DUNDER.fullmatch(at) for at in found):
            continue  # scip-python points `self.__doc__` at the class itself
        if occurrence.symbol not in aliases:
            aliases[occurrence.symbol] = _aliases(text, occurrences, occurrence.symbol, short)
        if not aliases[occurrence.symbol] & set(found):
            return True
    return False


_DUNDER = re.compile(r"__\w+__")
_IMPORT_LINE = re.compile(r"\bimport\b|\brequire\(")
_WORD = re.compile(r"[\w$]+")


def _aliases(text: list[str], occurrences, symbol: str, short: str) -> set[str]:
    """The names `symbol` is imported as, read off its own occurrences: `ct`
    on a line reading `calc_total as ct` (also inside a multi-line import),
    or the name at its place on an import line (`import calc from './order'`),
    or `ct` right after the name on one (`const { calcTotal: ct } = require(...)`)."""
    alias = re.compile(rf"(?<![\w$]){re.escape(short)}\s+as\s+([\w$]+)")
    renamed = re.compile(rf"{re.escape(short)}\s*:\s*([\w$]+)")
    own = [o for o in occurrences if o.symbol == symbol and o.range[0] < len(text)]
    names: set[str] = set()
    # Each line scanned once: a minified line holds thousands of occurrences.
    imports = set()
    for line in {o.range[0] for o in own}:
        names.update(alias.findall(text[line]))
        if _IMPORT_LINE.search(text[line]):
            imports.add(line)
    for o in own:
        line, start, end = o.range[0], o.range[1], o.range[-1]
        if line not in imports:
            continue
        for at in _at(text[line], start, end):
            names.update(_WORD.findall(at)[-1:])
        # Only at this occurrence, not an object key elsewhere on the line, and
        # only after `{` or `,`, not in `c ? calcTotal : other` or `case calcTotal:`.
        # shortcut: an alias over ~60 characters isn't read; widen the window if one shows up.
        before = _at(text[line], max(start - 16, 0), start)
        for prefix, at in zip(before, _at(text[line], start, end + 64), strict=True):
            if prefix.rstrip().endswith(("{", ",")) and (match := renamed.match(at)):
                names.add(match.group(1))
    return names


def _at(line: str, start: int, end: int) -> tuple[str, str, str]:
    """`line[start:end]` with the columns read as code points, UTF-16 code
    units and UTF-8 bytes: indexers use any of them."""
    utf16, utf8 = _encoded(line)
    return (
        line[start:end],
        utf16[start * 2 : end * 2].decode("utf-16-le", "replace"),
        utf8[start:end].decode(errors="replace"),
    )


# A minified line holds thousands of occurrences: encode it once, not per occurrence.
@functools.lru_cache(maxsize=8)
def _encoded(line: str) -> tuple[bytes, bytes]:
    return line.encode("utf-16-le"), line.encode()


def _hover_code(hover: str) -> str:
    """The first code line of a hover: `var f: (x: T) => U` from its fenced block."""
    lines = [line for line in hover.splitlines() if line.strip() and not line.startswith("```")]
    return lines[0].strip() if lines else ""


# A variable whose type is a function: `var orderSize: (order: Order) => number`.
_FUNCTION_VALUE = re.compile(r"^(?:var|let|const) [\w$]+: (?:<[^>]*>)?\(.*\) =>")


def _is_callable(symbol: str, hover: str) -> bool:
    """A function or method (`name().`, or `name(+1).` for an overload), a
    class (its callers are the calls that construct it), or a variable whose
    hover says it holds a function, such as `const f = () => {...}`."""
    if symbol.startswith("local "):
        return False
    if symbol.endswith(")."):
        return True
    if symbol.endswith("#"):
        return _declared_line(hover).startswith("class ")
    return symbol.endswith(".") and bool(_FUNCTION_VALUE.match(_hover_code(hover)))


def _declared_line(hover: str) -> str:
    """The first code line of a hover after its decorators.

    scip-python puts a class's decorators first (`@dataclass(frozen=True)`,
    then `class Change:`), and a decorator can span lines (`@d(\n  arg,\n)`).
    """
    depth = 0
    for line in hover.splitlines():
        code = line.strip()
        if not code or line.startswith("```"):
            continue
        if depth == 0 and not code.startswith("@"):
            return code
        depth += sum(code.count(c) for c in "([{") - sum(code.count(c) for c in ")]}")
    return ""


def _constructs(text: list[str], span) -> bool:
    """Whether the class reference at `span` constructs it: `Order(...)` or
    `new Order`, not a type annotation or `isinstance(x, Order)`.
    shortcut: columns are taken as character offsets, true for ASCII
    lines; a non-ASCII line before the name can shift them.
    """
    line, start, end = span[0], span[1], span[-1]
    if line >= len(text) or len(span) != 3:
        return False
    return text[line][end:].lstrip().startswith("(") or text[line][:start].rstrip().endswith("new")


def _source_lines(source: Path) -> list[str]:
    try:
        return source.read_text().splitlines()
    except (OSError, UnicodeDecodeError):
        return []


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
    `shop.order/Order#save`, and a class `shop.order/Order#` becomes
    `shop.order/Order`."""
    descriptors = symbol.split(" ", 4)[-1]
    return descriptors.replace("`", "").removesuffix("#").removesuffix(".").removesuffix("()")


def _is_module(symbol: str) -> bool:
    # scip-typescript names a module `src/\`order.ts\`/`, scip-python `\`shop.order\`/__init__:`.
    return symbol.endswith("/") or symbol.endswith("/__init__:")


def _import_lines(text: list[str], occurrences) -> set[int]:
    """0-based lines of the import statements in one document, given its
    source `text`.

    Neither scip-python nor scip-typescript sets the `Import` role, but
    both emit a reference to the imported module on the import statement.
    A line that references a module counts only when it reads as an import
    (`import`, `from`, `export ... from`, `require(`), so a call through a
    module name (`shop.order.calc_total()`, `order.calcTotal()`) stays a
    call. shortcut: a statement spanning lines is followed by its brackets
    in the source text -- `from m import (` down to `)`, a closing `}` up to
    its `{` -- so a bracket inside a string there could cut it short;
    replace with the parser from the tree-sitter fallback if it does.
    """
    modules = {
        o.range[0]
        for o in occurrences
        if not o.symbol_roles & _DEFINITION_ROLE and _is_module(o.symbol)
    }
    lines: set[int] = set()
    for anchor in modules:
        if anchor >= len(text):
            continue
        head = text[anchor].lstrip()
        # A line opening with `}` counts only as the end of an import (`} from "m"`),
        # not as a call after a block (`} else if (order.calcTotal(o)) {`).
        if not (
            head.startswith(("import ", "from "))
            or (head.startswith(("export ", "}")) and " from " in head)
            or "require(" in head
        ):
            continue
        first = last = anchor
        if head.startswith("}"):
            # Up to the line that opens the brace: `import {` or `const {`.
            depth = 0
            while first >= 0:
                depth += text[first].count("}") - text[first].count("{")
                if depth <= 0:
                    break
                first -= 1
            first = max(first, 0)
        elif head.startswith("from") and "(" in head and ")" not in head:
            while last + 1 < len(text) and ")" not in text[last]:
                last += 1
        lines.update(range(first, last + 1))
    return lines
