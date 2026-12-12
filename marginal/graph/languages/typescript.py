"""TypeScript/JavaScript symbol graph, parsed with tree-sitter."""

from __future__ import annotations

import subprocess
import sys
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from marginal.graph.schema import CallSite, Definition, SymbolGraph

__all__ = ["build_typescript_graph"]

# The TSX grammar also parses plain JavaScript and JSX; `.ts` keeps its own
# grammar because TSX reads a `<T>value` type assertion as a JSX tag.
_TYPESCRIPT_SUFFIXES = (".ts", ".mts", ".cts")
_TSX_SUFFIXES = (".tsx", ".js", ".jsx", ".mjs", ".cjs")
# Written in TypeScript, so not compiled output; preferred when a name is ambiguous.
_SOURCE_SUFFIXES = (*_TYPESCRIPT_SUFFIXES, ".tsx")
# Declaration files only restate names defined elsewhere.
_DECLARATION_SUFFIXES = (".d.ts", ".d.mts", ".d.cts")
# Minified or bundled output (`dist/index.js`, `vendor.min.js`): slow to walk, and noise.
_SKIPPED_SUFFIXES = (*_DECLARATION_SUFFIXES, ".min.js")
_MAX_FILE_BYTES = 1_000_000

# A JSX element renders a component, so `<Button />` counts as a call to `Button`.
_JSX_NODES = {"jsx_self_closing_element", "jsx_opening_element"}
_CALL_NODES = {"call_expression", "new_expression", *_JSX_NODES}
_FUNCTION_DECLARATIONS = {"function_declaration", "generator_function_declaration"}
_CLASS_DECLARATIONS = {"class_declaration", "abstract_class_declaration"}
_FUNCTION_VALUES = {"arrow_function", "function_expression", "generator_function"}
_FUNCTION_NODES = _FUNCTION_DECLARATIONS | _FUNCTION_VALUES | {"method_definition"}
_NAME_NODES = {
    "identifier",
    "type_identifier",
    "property_identifier",
    "private_property_identifier",
}


@dataclass
class _RawDefinition:
    qualified_name: str
    simple_name: str
    file: str
    line_start: int
    line_end: int


@dataclass
class _RawCall:
    file: str
    line: int
    name: str


def build_typescript_graph(repo_root: Path | str) -> SymbolGraph:
    """Parse every TypeScript/JavaScript file under `repo_root` into a `SymbolGraph`.

    The file list comes from `git ls-files`, as for Python: `.ts`, `.tsx`,
    `.mts`, `.cts`, `.js`, `.jsx`, `.mjs` and `.cjs`. Without the `ts` extra
    (`tree-sitter` and `tree-sitter-typescript`) those files are skipped and
    the graph is empty, with one note on stderr if the repo has any.

    Only module-level and class-level definitions are indexed: `function`
    declarations, classes, class methods, and a `const`/`let`/`var` bound to
    an arrow function or function expression. Functions nested inside
    another function are not, though calls made from inside them still count
    towards a caller list. Each `qualified_name` starts with the file path
    (`src/order.ts:Order.save`), so it never collides with a Python module.

    A call (`f()`, `obj.f()`, `new F()`) resolves by name the way Python's
    do, in order: a module-level definition with that name in the same file,
    otherwise the one definition across these files whose name matches
    uniquely, or the one in a TypeScript file when compiled `.js` output is
    checked in next to it. A call that still matches zero or several
    definitions is left unresolved -- no type inference, no guessing.
    Declaration files (`.d.ts`) are skipped.

    tree-sitter recovers from syntax errors, so a file with one still
    contributes what parsed. A file that can't be read as UTF-8 is listed
    in `unparsed_files`.
    """
    root = Path(repo_root)
    files = _list_files(root)
    if not files:
        return SymbolGraph()
    try:
        parsers = _parsers()
    except ImportError:
        print(
            f"marginal review: note: code graph skipped {len(files)} TypeScript/JavaScript "
            'file(s); install "marginal-review[ts]" to index them',
            file=sys.stderr,
        )
        return SymbolGraph()

    by_qualified: dict[str, Definition] = {}
    by_simple: dict[str, list[Definition]] = defaultdict(list)
    raw_calls: list[_RawCall] = []
    unparsed: list[str] = []

    for file in files:
        try:
            if (root / file).stat().st_size > _MAX_FILE_BYTES:
                continue
            source = (root / file).read_bytes()
            source.decode()
        except (OSError, UnicodeDecodeError):
            unparsed.append(file)
            continue
        parser = parsers[0] if file.endswith(_TYPESCRIPT_SUFFIXES) else parsers[1]
        definitions, calls = _collect(parser.parse(source).root_node, file)
        raw_calls.extend(calls)
        for raw in definitions:
            definition = Definition(
                qualified_name=raw.qualified_name,
                file=raw.file,
                line_start=raw.line_start,
                line_end=raw.line_end,
            )
            # A getter/setter pair shares a name: keep the first, so it isn't ambiguous.
            if raw.qualified_name in by_qualified:
                continue
            by_qualified[raw.qualified_name] = definition
            by_simple[raw.simple_name].append(definition)

    callers: dict[str, list[CallSite]] = defaultdict(list)
    for call in raw_calls:
        target = by_qualified.get(f"{call.file}:{call.name}")
        if target is None:
            candidates = by_simple.get(call.name, [])
            if len(candidates) > 1:
                candidates = [c for c in candidates if c.file.endswith(_SOURCE_SUFFIXES)]
            target = candidates[0] if len(candidates) == 1 else None
        if target is not None:
            callers[target.qualified_name].append(CallSite(file=call.file, line=call.line))

    return SymbolGraph(definitions=by_qualified, callers=dict(callers), unparsed_files=unparsed)


def _list_files(root: Path) -> list[str]:
    """Every TypeScript/JavaScript file under `root`, respecting `.gitignore`."""
    patterns = [f"*{suffix}" for suffix in (*_TYPESCRIPT_SUFFIXES, *_TSX_SUFFIXES)]
    result = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", *patterns],
        cwd=root,
        capture_output=True,
        check=True,
        text=True,
    )
    return [
        path for path in result.stdout.split("\0") if path and not path.endswith(_SKIPPED_SUFFIXES)
    ]


def _parsers():
    """The TypeScript and TSX parsers; raises `ImportError` without the `ts` extra."""
    import tree_sitter_typescript
    from tree_sitter import Language, Parser

    return (
        Parser(Language(tree_sitter_typescript.language_typescript())),
        Parser(Language(tree_sitter_typescript.language_tsx())),
    )


def _collect(root_node, file: str) -> tuple[list[_RawDefinition], list[_RawCall]]:
    """Module/class-level definitions and every call site under `root_node`.

    Walks with an explicit stack, since a bundled or generated file can nest
    deeper than Python's recursion limit. Each entry carries the class scope
    and whether it sits inside a function body, where nothing is indexed.
    """
    definitions: list[_RawDefinition] = []
    calls: list[_RawCall] = []
    stack = [(root_node, (), False)]
    while stack:
        node, scope, in_function = stack.pop()
        kind = node.type
        child_scope = scope
        if not in_function:
            name = _definition_name(node)
            if name is not None:
                definitions.append(
                    _RawDefinition(
                        qualified_name=f"{file}:{'.'.join([*scope, name])}",
                        simple_name=name,
                        file=file,
                        line_start=node.start_point[0] + 1,
                        line_end=node.end_point[0] + 1,
                    )
                )
                if kind in _CLASS_DECLARATIONS:
                    child_scope = (*scope, name)
            elif kind == "class":
                child_scope = (*scope, _class_expression_name(node))
        if kind in _CALL_NODES:
            name = _call_name(node)
            if name is not None:
                calls.append(_RawCall(file=file, line=node.start_point[0] + 1, name=name))
        child_in_function = in_function or kind in _FUNCTION_NODES
        # Reversed, so popping from the end visits nodes, and records calls, in source order.
        stack.extend(
            (child, child_scope, child_in_function) for child in reversed(node.named_children)
        )
    return definitions, calls


def _definition_name(node) -> str | None:
    """The name `node` defines, if it's an indexable definition."""
    kind = node.type
    if kind in _FUNCTION_DECLARATIONS or kind in _CLASS_DECLARATIONS:
        return _text(node.child_by_field_name("name"))
    if kind == "method_definition" or (
        kind == "public_field_definition" and _has_function_value(node)
    ):
        parent = node.parent
        if parent is not None and parent.type == "class_body":
            return _text(node.child_by_field_name("name"))
    if kind == "variable_declarator" and _has_function_value(node):
        return _text(node.child_by_field_name("name"))
    return None


def _class_expression_name(node) -> str:
    """The name a class expression is used by: its variable's (`const Repo = class {}`),
    else its own, else `default` (`export default class extends Base {}`)."""
    parent = node.parent
    if parent is not None and parent.type == "variable_declarator":
        name = _text(parent.child_by_field_name("name"))
        if name is not None:
            return name
    return _text(node.child_by_field_name("name")) or "default"


def _has_function_value(node) -> bool:
    value = node.child_by_field_name("value")
    return value is not None and value.type in _FUNCTION_VALUES


def _call_name(node) -> str | None:
    if node.type in _JSX_NODES:
        callee = node.child_by_field_name("name")
        # A lowercase tag (`<div>`) is an HTML element, not a component.
        if callee is not None and callee.type == "identifier" and callee.text[:1].islower():
            return None
    else:
        callee = node.child_by_field_name("function") or node.child_by_field_name("constructor")
    if callee is not None and callee.type == "member_expression":
        callee = callee.child_by_field_name("property")
    return _text(callee)


def _text(node) -> str | None:
    """`node`'s text if it's a plain name (not a destructuring pattern or computed key)."""
    if node is None or node.type not in _NAME_NODES:
        return None
    return node.text.decode()
