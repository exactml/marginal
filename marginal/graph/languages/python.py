"""Python code graph, parsed with the standard library's `ast`."""

from __future__ import annotations

import ast
import subprocess
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from marginal.graph.schema import CallSite, Definition, SymbolGraph

__all__ = ["build_python_graph"]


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
    dotted: str | None = None  # `m.f` for `m.f(...)`; None when not a plain name chain


@dataclass
class _FileSymbols:
    definitions: list[_RawDefinition] = field(default_factory=list)
    calls: list[_RawCall] = field(default_factory=list)
    imports: dict[str, str] = field(default_factory=dict)


def build_python_graph(repo_root: Path | str) -> SymbolGraph:
    """Parse every `*.py` file under `repo_root` into a `SymbolGraph`.

    `repo_root` must be a git working tree (or its root) -- the file list
    is the files git tracks (`git ls-files`), including any added with
    `git add -N`. An untracked file, such as the `build/lib/` copy a
    `pip install .` leaves, isn't code the PR has, so it isn't read.

    Only module-level and class-level (method) definitions are indexed;
    functions nested inside another function are not, though calls made
    from inside them still count towards a caller list.

    A call resolves to a definition on a best-effort basis, in order:
    through the file's module-level imports (`from a import f as g`,
    `import a.b as m`, relative imports), then a same-module function with
    that name, otherwise the one definition anywhere in the repo whose name
    matches uniquely. A call that matches zero or several definitions is
    left unresolved -- no type inference, no guessing.

    A file that doesn't parse -- newer syntax than the running Python
    understands, or a file kept broken on purpose (as in a test fixture) --
    is skipped and listed in `unparsed_files`, so it costs only its own
    definitions and calls, not the whole graph.
    """
    root = Path(repo_root)
    files = _list_python_files(root)

    by_qualified: dict[str, Definition] = {}
    by_simple: dict[str, list[Definition]] = defaultdict(list)
    raw_calls: list[_RawCall] = []
    imports: dict[str, dict[str, str]] = {}
    unparsed: list[str] = []

    for file in files:
        try:
            symbols = _parse_file(root, file)
        except (SyntaxError, ValueError, UnicodeDecodeError):
            # ValueError: source with a null byte. UnicodeDecodeError: not UTF-8.
            unparsed.append(file)
            continue
        raw_calls.extend(symbols.calls)
        imports[file] = symbols.imports
        for raw in symbols.definitions:
            definition = Definition(
                qualified_name=raw.qualified_name,
                file=raw.file,
                line_start=raw.line_start,
                line_end=raw.line_end,
            )
            by_qualified[raw.qualified_name] = definition
            by_simple[raw.simple_name].append(definition)

    callers: dict[str, list[CallSite]] = defaultdict(list)
    for call in raw_calls:
        target = _resolve_call(call, imports[call.file], by_qualified, by_simple)
        if target is not None:
            callers[target.qualified_name].append(CallSite(file=call.file, line=call.line))

    return SymbolGraph(definitions=by_qualified, callers=dict(callers), unparsed_files=unparsed)


def _list_python_files(root: Path) -> list[str]:
    """Every `*.py` file git tracks under `root`."""
    result = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--", "*.py"],
        cwd=root,
        capture_output=True,
        check=True,
        text=True,
    )
    return [path for path in result.stdout.split("\0") if path]


def _parse_file(root: Path, file: str) -> _FileSymbols:
    source = (root / file).read_text()
    tree = ast.parse(source, filename=file)
    visitor = _DefinitionVisitor(file, _module_name(file))
    visitor.visit(tree)
    return _FileSymbols(
        definitions=visitor.definitions,
        calls=visitor.calls,
        imports=_module_imports(tree, file),
    )


def _module_imports(tree: ast.Module, file: str) -> dict[str, str]:
    """Each name the module's top-level imports bind, mapped to the dotted
    name it stands for. An import inside `if`/`try` or a function, and a
    star import, aren't read."""
    module = _module_name(file).split(".") if _module_name(file) else []
    package = module if Path(file).stem == "__init__" else module[:-1]
    bound: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    bound[alias.asname] = alias.name
                else:  # `import a.b` binds `a`
                    top = alias.name.split(".")[0]
                    bound[top] = top
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                if node.level - 1 > len(package):
                    continue
                base = package[: len(package) - (node.level - 1)]
                source = ".".join([*base, *([node.module] if node.module else [])])
            else:
                source = node.module or ""
            for alias in node.names:
                if alias.name != "*":
                    bound[alias.asname or alias.name] = f"{source}.{alias.name}".lstrip(".")
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            bound.pop(node.name, None)  # a later definition replaces the import
    return bound


def _module_name(file: str) -> str:
    parts = list(Path(file).with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _dotted_name(func: ast.expr) -> str | None:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        head = _dotted_name(func.value)
        return f"{head}.{func.attr}" if head else None
    return None


def _call_name(func: ast.expr) -> str | None:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


class _DefinitionVisitor(ast.NodeVisitor):
    """Collects top-level/class-level definitions and every call site.

    `_function_depth` tracks nesting inside function bodies: a def/class
    seen at depth 0 is module- or class-level and gets indexed; anything
    found deeper (a helper nested inside a function) is skipped, since
    it's private to that function and not something another file could
    plausibly call.
    """

    def __init__(self, file: str, module_name: str) -> None:
        self.file = file
        self.definitions: list[_RawDefinition] = []
        self.calls: list[_RawCall] = []
        self._scope: list[str] = [module_name] if module_name else []
        self._function_depth = 0

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        if self._function_depth == 0:
            self._record_definition(node)
            self._scope.append(node.name)
            self.generic_visit(node)
            self._scope.pop()
        else:
            self.generic_visit(node)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._visit_function(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._visit_function(node)

    def visit_Call(self, node: ast.Call) -> None:
        name = _call_name(node.func)
        if name is not None:
            self.calls.append(
                _RawCall(
                    file=self.file, line=node.lineno, name=name, dotted=_dotted_name(node.func)
                )
            )
        self.generic_visit(node)

    def _visit_function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        if self._function_depth == 0:
            self._record_definition(node)
        self._function_depth += 1
        self.generic_visit(node)
        self._function_depth -= 1

    def _record_definition(
        self, node: ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef
    ) -> None:
        qualified_name = ".".join([*self._scope, node.name])
        self.definitions.append(
            _RawDefinition(
                qualified_name=qualified_name,
                simple_name=node.name,
                file=self.file,
                line_start=node.lineno,
                line_end=getattr(node, "end_lineno", node.lineno) or node.lineno,
            )
        )


def _resolve_call(
    call: _RawCall,
    imports: dict[str, str],
    by_qualified: dict[str, Definition],
    by_simple: dict[str, list[Definition]],
) -> Definition | None:
    if call.dotted:
        head, _, rest = call.dotted.partition(".")
        if head in imports:
            target = ".".join(filter(None, [imports[head], rest]))
            if target in by_qualified:
                return by_qualified[target]
            # The repo path may sit above the import root (`src/pkg/...` is
            # imported as `pkg...`), so a unique suffix match counts too.
            matches = [
                d
                for d in by_simple.get(target.rpartition(".")[2], [])  # `t` aliases `total`
                if d.qualified_name.endswith("." + target)
            ]
            if len(matches) == 1:
                return matches[0]

    same_module_guess = f"{_module_name(call.file)}.{call.name}"
    if same_module_guess in by_qualified:
        return by_qualified[same_module_guess]

    candidates = by_simple.get(call.name, [])
    if len(candidates) == 1:
        return candidates[0]
    return None
