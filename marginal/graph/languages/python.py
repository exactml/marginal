"""Python code graph, parsed with the standard library's `ast`."""

from __future__ import annotations

import ast
import subprocess
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from marginal.graph.schema import CallSite, Definition, SymbolGraph

_Resolution = Literal["import", "same_file", "name_only"]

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
    on_object: bool = False  # `x.f(...)`: only a method can match, unless `x` is an import
    local: bool = False  # the call's name (or `x` in `x.f`) is bound inside its function
    imports: dict[str, str] | None = None  # imports inside its enclosing functions
    guarded: bool = False  # `x` in `x.f` is imported in a module-level `try`/`if`


@dataclass
class _FileSymbols:
    definitions: list[_RawDefinition] = field(default_factory=list)
    calls: list[_RawCall] = field(default_factory=list)
    imports: dict[str, str] = field(default_factory=dict)
    methods: set[str] = field(default_factory=set)
    guarded: dict[str, list[str]] = field(default_factory=dict)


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

    Two calls never reach a module-level function by name alone: a call on
    an object (`response.read()`, `self.save()`) matches only a method, and
    one on a module from outside the repo (`command.upgrade()`) matches
    nothing; a call to a name bound inside its function (a parameter, a
    nested `def`, an assignment) matches nothing either.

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
    methods: set[str] = set()
    unparsed: list[str] = []
    # What an import of the repo's own code can start with: any folder holding a
    # module (`pkg`, or `shop` under a test fixture), and a module file's own name
    # only next to it, as Python finds a script's neighbours (`import score`). So a
    # deeper `pkg/logging.py` doesn't make `import logging` the repo's.
    packages: set[str] = set()
    neighbours: dict[str, set[str]] = defaultdict(set)
    for file in files:
        parts = _module_name(file).split(".")
        if Path(file).stem == "__init__":
            packages.update(parts)
        else:
            packages.update(parts[:-1])
            neighbours[str(Path(file).parent)].add(parts[-1])

    for file in files:
        try:
            symbols = _parse_file(root, file)
        except (SyntaxError, ValueError, UnicodeDecodeError):
            # ValueError: source with a null byte. UnicodeDecodeError: not UTF-8.
            unparsed.append(file)
            continue
        raw_calls.extend(symbols.calls)
        imports[file] = symbols.imports
        maybe_repo = set()
        for name, targets in symbols.guarded.items():
            near = packages | neighbours[str(Path(file).parent)]
            if any(target.split(".")[0] in near for target in targets):
                maybe_repo.add(name)
            else:  # every branch imports a library: a third-party import all the same
                imports[file].setdefault(name, targets[0])
        for call in symbols.calls:
            call.guarded = bool(call.dotted) and call.dotted.partition(".")[0] in maybe_repo
        methods |= symbols.methods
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
        repo_tops = (packages, neighbours[str(Path(call.file).parent)])
        resolved = _resolve_call(
            call, imports[call.file], by_qualified, by_simple, methods, repo_tops
        )
        if resolved is not None:
            target, how = resolved
            callers[target.qualified_name].append(
                CallSite(file=call.file, line=call.line, source="ast", resolution=how)
            )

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
        methods=visitor.methods,
        guarded=_guarded_imports(tree, file),
    )


def _module_imports(tree: ast.Module, file: str) -> dict[str, str]:
    """Each name the module's top-level imports bind, mapped to the dotted
    name it stands for. An import inside `if`/`try` or a function, and a
    star import, aren't read."""
    bound: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, ast.Import | ast.ImportFrom):
            bound.update(_import_bindings(node, file))
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            bound.pop(node.name, None)  # a later definition replaces the import
    return bound


def _guarded_imports(tree: ast.Module, file: str) -> dict[str, list[str]]:
    """Each name a module-level `try`/`if` imports, with every dotted name it may
    stand for (`try: import fast` / `except ImportError: import slow as fast`)."""
    names: dict[str, list[str]] = defaultdict(list)
    todo = [node for node in tree.body if not isinstance(node, ast.Import | ast.ImportFrom)]
    while todo:
        node = todo.pop()
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | ast.Lambda):
            continue
        if isinstance(node, ast.Import | ast.ImportFrom):
            for name, target in _import_bindings(node, file).items():
                names[name].append(target)
        else:
            todo.extend(ast.iter_child_nodes(node))
    return dict(names)


def _import_bindings(node: ast.Import | ast.ImportFrom, file: str) -> dict[str, str]:
    """Each name one import statement binds, mapped to the dotted name it stands for."""
    if isinstance(node, ast.Import):
        # `import a.b` binds `a`
        return {
            alias.asname or alias.name.split(".")[0]: alias.name
            if alias.asname
            else alias.name.split(".")[0]
            for alias in node.names
        }
    if node.level:
        module = _module_name(file).split(".") if _module_name(file) else []
        package = module if Path(file).stem == "__init__" else module[:-1]
        if node.level - 1 > len(package):
            return {}
        base = package[: len(package) - (node.level - 1)]
        source = ".".join([*base, *([node.module] if node.module else [])])
    else:
        source = node.module or ""
    return {
        alias.asname or alias.name: f"{source}.{alias.name}".lstrip(".")
        for alias in node.names
        if alias.name != "*"
    }


def _bound_names(
    function: ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda, file: str
) -> tuple[set[str], dict[str, str]]:
    """The names a function binds for itself: parameters, nested `def`/`class`,
    and assignment, `for`, `with` and `except` targets, less any it declares
    `global`/`nonlocal`; and, apart, the imports it makes (a lazy import), so a
    call through one resolves through it."""
    imports: dict[str, str] = {}
    args = function.args
    params = [*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg]
    names = {arg.arg for arg in params if arg is not None}
    outer: set[str] = set()
    body = function.body if isinstance(function.body, list) else [function.body]
    todo: list[ast.AST] = list(body)
    while todo:
        node = todo.pop()
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            names.add(node.name)
            continue  # its body is its own scope
        if isinstance(node, ast.Lambda):
            continue
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            names.add(node.id)
        elif isinstance(node, ast.ExceptHandler | ast.MatchAs | ast.MatchStar) and node.name:
            names.add(node.name)
        elif isinstance(node, ast.MatchMapping) and node.rest:
            names.add(node.rest)
        elif isinstance(node, ast.Global | ast.Nonlocal):
            outer.update(node.names)
        elif isinstance(node, ast.Import | ast.ImportFrom):
            imports.update(_import_bindings(node, file))
        todo.extend(ast.iter_child_nodes(node))
    return names - outer, imports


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
        self.methods: set[str] = set()
        self._scope: list[str] = [module_name] if module_name else []
        self._module_depth = len(self._scope)
        self._function_depth = 0
        # Each enclosing function's own names and lazy imports, innermost last.
        self._bound: list[tuple[set[str], dict[str, str]]] = []
        self._imports: list[dict[str, str]] = [{}]  # their lazy imports merged, inner wins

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

    def visit_Lambda(self, node: ast.Lambda) -> None:
        self._enter(node)

    def visit_Call(self, node: ast.Call) -> None:
        name = _call_name(node.func)
        if name is not None:
            dotted = _dotted_name(node.func)
            head = dotted.partition(".")[0] if dotted else name
            self.calls.append(
                _RawCall(
                    file=self.file,
                    line=node.lineno,
                    name=name,
                    dotted=dotted,
                    on_object=isinstance(node.func, ast.Attribute),
                    local=self._is_local(head),
                    imports=self._imports[-1] or None,
                )
            )
        self.generic_visit(node)

    def _is_local(self, name: str) -> bool:
        """`name` is bound inside an enclosing function; the innermost one that binds
        it decides, and binding it by a lazy import makes it an import, not a local."""
        for bound, imports in reversed(self._bound):
            if name in imports:
                return False
            if name in bound:
                return True
        return False

    def _enter(self, node: ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda) -> None:
        """Visit a function's body with the names and imports it binds in scope."""
        bound, imports = _bound_names(node, self.file)
        self._bound.append((bound, imports))
        self._imports.append({**self._imports[-1], **imports} if imports else self._imports[-1])
        self.generic_visit(node)
        self._imports.pop()
        self._bound.pop()

    def _visit_function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        if self._function_depth == 0:
            self._record_definition(node)
        self._function_depth += 1
        self._enter(node)
        self._function_depth -= 1

    def _record_definition(
        self, node: ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef
    ) -> None:
        qualified_name = ".".join([*self._scope, node.name])
        if len(self._scope) > self._module_depth:
            self.methods.add(qualified_name)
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
    methods: set[str],
    repo_tops: tuple[set[str], set[str]],
) -> tuple[Definition, _Resolution] | None:
    """The definition `call` reaches, and the step that linked it."""
    if call.local and not call.on_object:
        return None  # a parameter or nested function, not a top-level definition
    if call.imports:
        imports = {**imports, **call.imports}  # a lazy import shadows the module's
    repo_import = False
    if call.dotted and not call.local:
        head, _, rest = call.dotted.partition(".")
        if head in imports:
            target = ".".join(filter(None, [imports[head], rest]))
            if target in by_qualified:
                return by_qualified[target], "import"
            # The repo path may sit above the import root (`src/pkg/...` is
            # imported as `pkg...`), so a unique suffix match counts too.
            matches = [
                d
                for d in by_simple.get(target.rpartition(".")[2], [])  # `t` aliases `total`
                if d.qualified_name.endswith("." + target)
            ]
            if len(matches) == 1:
                return matches[0], "import"
            if not any(imports[head].split(".")[0] in tops for tops in repo_tops):
                return None  # a third-party module's function
            # The repo's own module, but not found there (a re-export through an
            # `__init__`): any definition can match, as without an object.
            repo_import = True
        elif call.guarded:
            repo_import = True  # a module, maybe the repo's: as before, any definition

    candidates = by_simple.get(call.name, [])
    if call.on_object:
        # Unique over every definition, then a method: filtering first would turn a
        # name a module function makes ambiguous (`seen.add()`) into a fresh guess.
        unique = len(candidates) == 1 and (repo_import or candidates[0].qualified_name in methods)
        return (candidates[0], "name_only") if unique else None

    same_module_guess = f"{_module_name(call.file)}.{call.name}"
    if same_module_guess in by_qualified:
        return by_qualified[same_module_guess], "same_file"

    if len(candidates) == 1:
        return candidates[0], "name_only"
    return None
