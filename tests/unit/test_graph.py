import subprocess

import pytest

from marginal.graph import build_python_graph


@pytest.fixture
def repo(tmp_path):
    """A `tmp_path` initialized as an empty git repo.

    `build_python_graph` reads only files git tracks, so `_write` stages
    each file with `git add -N`; no commit is needed.
    """
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    return tmp_path


def _write(repo, relative_path, content):
    path = repo / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    subprocess.run(["git", "add", "-N", "--", relative_path], cwd=repo, check=True)


def test_build_python_graph_indexes_module_and_class_level_definitions(repo):
    _write(
        repo,
        "pkg/a.py",
        "def helper():\n"
        "    return 1\n"
        "\n"
        "\n"
        "class Widget:\n"
        "    def render(self):\n"
        "        return helper()\n",
    )

    graph = build_python_graph(repo)

    assert set(graph.definitions) == {"pkg.a.helper", "pkg.a.Widget", "pkg.a.Widget.render"}
    helper = graph.definitions["pkg.a.helper"]
    assert helper.file == "pkg/a.py"
    assert (helper.line_start, helper.line_end) == (1, 2)


def test_build_python_graph_skips_functions_nested_inside_a_function(repo):
    _write(
        repo,
        "pkg/a.py",
        "def outer():\n    def inner():\n        return 1\n    return inner()\n",
    )

    graph = build_python_graph(repo)

    assert set(graph.definitions) == {"pkg.a.outer"}


def test_build_python_graph_resolves_a_call_to_its_out_of_file_definition(repo):
    _write(
        repo,
        "pkg/a.py",
        "class Widget:\n    def render(self):\n        return 1\n",
    )
    _write(
        repo,
        "pkg/b.py",
        "from pkg.a import Widget\n\n\ndef use_widget():\n    return Widget().render()\n",
    )

    graph = build_python_graph(repo)

    render_callers = graph.callers["pkg.a.Widget.render"]
    assert [(site.file, site.line) for site in render_callers] == [("pkg/b.py", 5)]


def test_build_python_graph_prefers_the_same_module_definition_when_names_collide(repo):
    _write(repo, "pkg/b.py", "def shared():\n    pass\n")
    _write(
        repo,
        "pkg/c.py",
        "def shared():\n    pass\n\n\ndef caller():\n    return shared()\n",
    )

    graph = build_python_graph(repo)

    assert "pkg.c.shared" in graph.callers
    assert "pkg.b.shared" not in graph.callers


def test_build_python_graph_leaves_a_globally_ambiguous_call_unresolved(repo):
    _write(repo, "pkg/a.py", "def shared():\n    pass\n")
    _write(repo, "pkg/b.py", "def shared():\n    pass\n")
    _write(
        repo,
        "pkg/c.py",
        "def caller():\n    return shared()\n",
    )

    graph = build_python_graph(repo)

    assert graph.callers.get("pkg.a.shared", []) == []
    assert graph.callers.get("pkg.b.shared", []) == []


def test_build_python_graph_ignores_gitignored_files(repo):
    (repo / ".gitignore").write_text("ignored/\n")
    (repo / "ignored").mkdir()
    (repo / "ignored" / "a.py").write_text("def should_not_appear():\n    pass\n")
    _write(repo, "pkg/a.py", "def should_appear():\n    pass\n")

    graph = build_python_graph(repo)

    assert set(graph.definitions) == {"pkg.a.should_appear"}


def test_build_python_graph_handles_a_repo_with_no_python_files(repo):
    (repo / "README.md").write_text("hello")

    graph = build_python_graph(repo)

    assert graph.definitions == {}
    assert graph.callers == {}


def test_build_python_graph_skips_a_file_that_does_not_parse(repo):
    _write(repo, "pkg/a.py", "def helper():\n    return 1\n")
    _write(repo, "pkg/b.py", "from pkg.a import helper\n\n\ndef use():\n    return helper()\n")
    # Kept broken on purpose, like Django's tests_syntax_error.py fixture.
    _write(repo, "pkg/broken.py", "def broken(:\n")

    graph = build_python_graph(repo)

    assert graph.unparsed_files == ["pkg/broken.py"]
    assert set(graph.definitions) == {"pkg.a.helper", "pkg.b.use"}
    assert [(s.file, s.line) for s in graph.callers["pkg.a.helper"]] == [("pkg/b.py", 5)]


def test_build_python_graph_skips_untracked_build_leftovers(repo):
    """A `pip install .` leaves an untracked `build/lib/` copy; it isn't code the PR has."""
    _write(repo, "pkg/a.py", "def helper():\n    pass\n")
    (repo / "build" / "lib" / "pkg").mkdir(parents=True)
    (repo / "build" / "lib" / "pkg" / "a.py").write_text("def helper():\n    pass\n")

    graph = build_python_graph(repo)

    assert set(graph.definitions) == {"pkg.a.helper"}


def _callers(graph, name):
    return [(site.file, site.line) for site in graph.callers.get(name, [])]


@pytest.fixture
def two_totals(repo):
    """`total` defined twice, so a bare name match can't pick one."""
    _write(repo, "pkg/money.py", "def total(xs):\n    return sum(xs)\n")
    _write(repo, "other/stats.py", "def total(xs):\n    return len(xs)\n")
    return repo


@pytest.mark.parametrize(
    "caller",
    [
        "from pkg.money import total\n\ntotal([1])\n",
        "from pkg.money import total as t\n\nt([1])\n",
        "import pkg.money\n\npkg.money.total([1])\n",
        "import pkg.money as m\n\nm.total([1])\n",
        "from pkg import money\n\nmoney.total([1])\n",
    ],
    ids=["from-import", "alias", "module-path", "module-alias", "from-package"],
)
def test_build_python_graph_resolves_a_call_through_the_files_imports(two_totals, caller):
    _write(two_totals, "app/use.py", caller)

    graph = build_python_graph(two_totals)

    assert _callers(graph, "pkg.money.total") == [("app/use.py", 3)]
    assert _callers(graph, "other.stats.total") == []


def test_build_python_graph_resolves_a_relative_import(two_totals):
    _write(two_totals, "pkg/use.py", "from .money import total\n\ntotal([1])\n")
    _write(two_totals, "pkg/sub/__init__.py", "from ..money import total as t\n\nt([1])\n")

    graph = build_python_graph(two_totals)

    assert _callers(graph, "pkg.money.total") == [("pkg/sub/__init__.py", 3), ("pkg/use.py", 3)]


@pytest.mark.parametrize(
    "caller",
    ["from pkg.money import total\n\ntotal([1])\n", "from pkg.money import total as t\n\nt([1])\n"],
    ids=["plain", "alias"],
)
def test_build_python_graph_resolves_an_import_below_a_src_folder(repo, caller):
    _write(repo, "src/pkg/money.py", "def total(xs):\n    return sum(xs)\n")
    _write(repo, "other/stats.py", "def total(xs):\n    return len(xs)\n")
    _write(repo, "tests/test_money.py", caller)

    graph = build_python_graph(repo)

    assert _callers(graph, "src.pkg.money.total") == [("tests/test_money.py", 3)]


@pytest.mark.parametrize(
    "caller",
    [
        "from pkg.money import *\n\ntotal([1])\n",
        "try:\n    from pkg.money import total\nexcept ImportError:\n    pass\n\ntotal([1])\n",
        "from os.path import total\n\ntotal([1])\n",
    ],
    ids=["star", "conditional", "not-in-repo"],
)
def test_build_python_graph_keeps_todays_rule_when_no_import_matches(two_totals, caller):
    _write(two_totals, "app/use.py", caller)

    graph = build_python_graph(two_totals)

    # Two `total`s and no usable import: left unresolved, never guessed.
    assert _callers(graph, "pkg.money.total") == []
    assert _callers(graph, "other.stats.total") == []


def test_build_python_graph_prefers_a_later_definition_over_the_import_it_replaces(two_totals):
    _write(
        two_totals,
        "app/use.py",
        "from pkg.money import total\n\n\ndef total(xs):\n    return 0\n\n\ntotal([1])\n",
    )

    graph = build_python_graph(two_totals)

    assert _callers(graph, "app.use.total") == [("app/use.py", 8)]
    assert _callers(graph, "pkg.money.total") == []


@pytest.mark.parametrize(
    "caller",
    [
        "def fetch(response):\n    return response.read()\n",
        "class Job:\n    def run(self):\n        return self._thread.read()\n",
        "def fetch():\n    return open('f').read()\n",
        "from alembic import command\n\n\ndef up(cfg):\n    command.read(cfg)\n",
        "def up(cfg):\n    from alembic import command\n\n    command.read(cfg)\n",
    ],
    ids=["parameter", "self-attribute", "call-result", "third-party", "lazy-third-party"],
)
def test_build_python_graph_never_reaches_a_module_function_through_an_object(repo, caller):
    """#442: `response.read()` isn't a call to the repo's only top-level `read`."""
    _write(repo, "pkg/index.py", "def read(path):\n    return path\n")
    _write(repo, "app/use.py", caller)

    graph = build_python_graph(repo)

    assert _callers(graph, "pkg.index.read") == []


def test_build_python_graph_still_reaches_a_method_through_an_object(repo):
    _write(repo, "pkg/cart.py", "class Cart:\n    def checkout(self):\n        return 1\n")
    _write(repo, "app/use.py", "def pay(cart):\n    return cart.checkout()\n")

    graph = build_python_graph(repo)

    assert _callers(graph, "pkg.cart.Cart.checkout") == [("app/use.py", 2)]


def test_build_python_graph_resolves_a_lazy_import_of_the_repos_own_module(repo):
    _write(repo, "pkg/index.py", "def read(path):\n    return path\n")
    _write(
        repo, "app/use.py", "def load():\n    from pkg import index\n\n    return index.read('f')\n"
    )

    graph = build_python_graph(repo)

    assert _callers(graph, "pkg.index.read") == [("app/use.py", 4)]


@pytest.mark.parametrize(
    "caller",
    [
        "def load(paths):\n    def read(path):\n        return path\n\n"
        "    return [read(p) for p in paths]\n",
        "def load(read):\n    return read('f')\n",
        "def load():\n    read = print\n    return read('f')\n",
        "def load(items):\n    for read in items:\n        read()\n",
        "load = lambda read: read('f')\n",
    ],
    ids=["nested-def", "parameter", "assignment", "for-target", "lambda-parameter"],
)
def test_build_python_graph_never_resolves_a_locally_bound_name(repo, caller):
    """#442: a nested `def read` in a function isn't the repo's top-level `read`."""
    _write(repo, "pkg/index.py", "def read(path):\n    return path\n")
    _write(repo, "app/use.py", caller)

    graph = build_python_graph(repo)

    assert _callers(graph, "pkg.index.read") == []


def test_build_python_graph_resolves_a_name_its_function_declares_global(repo):
    _write(repo, "pkg/index.py", "def read(path):\n    return path\n")
    _write(repo, "app/use.py", "def load():\n    global read\n    read = 1\n    return read('f')\n")

    graph = build_python_graph(repo)

    assert _callers(graph, "pkg.index.read") == [("app/use.py", 4)]


def test_build_python_graph_doesnt_guess_a_method_a_module_function_shares_a_name_with(repo):
    """A method-only filter applied first would turn this ambiguous `add` into a guess."""
    _write(repo, "pkg/repo.py", "class Store:\n    def add(self, x):\n        return x\n")
    _write(repo, "pkg/math.py", "def add(a, b):\n    return a + b\n")
    _write(repo, "app/use.py", "def mark(seen):\n    seen.add(1)\n")

    graph = build_python_graph(repo)

    assert _callers(graph, "pkg.repo.Store.add") == []


def test_build_python_graph_reaches_a_function_re_exported_by_a_package(repo):
    """`pkg.helper()` where `pkg/__init__.py` re-exports `helper` from `pkg/sub.py`."""
    _write(repo, "pkg/__init__.py", "from pkg.sub import helper\n")
    _write(repo, "pkg/sub.py", "def helper():\n    return 1\n")
    _write(repo, "app/use.py", "import pkg\n\npkg.helper()\n")

    graph = build_python_graph(repo)

    assert _callers(graph, "pkg.sub.helper") == [("app/use.py", 3)]


def test_build_python_graph_keeps_a_lazy_import_inside_its_own_function(repo):
    _write(repo, "a/util.py", "def f():\n    return 1\n")
    _write(repo, "b/util.py", "def f():\n    return 2\n")
    _write(
        repo,
        "app/use.py",
        "def one():\n    from a import util\n\n    return util.f()\n\n\n"
        "def two():\n    from b import util\n\n    return util.f()\n",
    )

    graph = build_python_graph(repo)

    assert _callers(graph, "a.util.f") == [("app/use.py", 4)]
    assert _callers(graph, "b.util.f") == [("app/use.py", 10)]


def test_build_python_graph_reaches_a_re_export_below_a_src_folder(repo):
    _write(repo, "src/pkg/__init__.py", "from pkg.sub import helper\n")
    _write(repo, "src/pkg/sub.py", "def helper():\n    return 1\n")
    _write(repo, "tests/test_pkg.py", "import pkg\n\npkg.helper()\n")

    graph = build_python_graph(repo)

    assert _callers(graph, "src.pkg.sub.helper") == [("tests/test_pkg.py", 3)]


@pytest.mark.parametrize(
    "caller",
    [
        "try:\n    from pkg import fast\nexcept ImportError:\n    from pkg import slow as fast\n"
        "\nfast.run()\n",
        "import sys\n\nif sys.version_info >= (3, 11):\n    from pkg import fast\n"
        "else:\n    from pkg import slow as fast\n\nfast.run()\n",
    ],
    ids=["try", "if"],
)
def test_build_python_graph_still_reaches_a_function_through_a_guarded_import(repo, caller):
    """A module imported in a `try`/`if` is still a module, not an object."""
    _write(repo, "pkg/fast.py", "def run():\n    return 1\n")
    _write(repo, "app/use.py", caller)

    graph = build_python_graph(repo)

    assert [line for _, line in _callers(graph, "pkg.fast.run")] == [caller.count("\n")]


def test_build_python_graph_stops_at_a_guarded_import_of_libraries_only(repo):
    """`try: import ujson as json` / `except: import json`: `json.loads()` is a library's."""
    _write(repo, "pkg/codec.py", "def loads(text):\n    return text\n")
    _write(
        repo,
        "app/use.py",
        "try:\n    import ujson as json\nexcept ImportError:\n    import json\n\njson.loads('x')\n",
    )

    graph = build_python_graph(repo)

    assert _callers(graph, "pkg.codec.loads") == []


@pytest.mark.parametrize(
    "caller",
    [
        "def use(x):\n    match x:\n        case {'handler': read}:\n            read()\n",
        "def use(x):\n    match x:\n        case [*read]:\n            read()\n",
        "def use(x):\n    match x:\n        case {**read}:\n            read()\n",
    ],
    ids=["capture", "star", "rest"],
)
def test_build_python_graph_never_resolves_a_name_a_match_pattern_binds(repo, caller):
    _write(repo, "pkg/index.py", "def read(path):\n    return path\n")
    _write(repo, "app/use.py", caller)

    graph = build_python_graph(repo)

    assert _callers(graph, "pkg.index.read") == []


def test_build_python_graph_lets_an_inner_lazy_import_win_over_an_outer_local(repo):
    _write(repo, "pkg/utils.py", "def parse(text):\n    return text\n")
    _write(
        repo,
        "app/use.py",
        "def outer(utils):\n    def inner():\n        from pkg import utils\n\n"
        "        return utils.parse('x')\n\n    return inner\n",
    )

    graph = build_python_graph(repo)

    assert _callers(graph, "pkg.utils.parse") == [("app/use.py", 5)]


def test_build_python_graph_lets_an_inner_parameter_win_over_an_outer_lazy_import(repo):
    _write(repo, "pkg/utils.py", "def parse(text):\n    return text\n")
    _write(
        repo,
        "app/use.py",
        "def outer():\n    from pkg import utils\n\n    def inner(utils):\n"
        "        return utils.parse('x')\n\n    return inner\n",
    )

    graph = build_python_graph(repo)

    assert _callers(graph, "pkg.utils.parse") == []


def test_build_python_graph_stops_at_a_library_a_deeper_repo_file_is_named_after(repo):
    """`pkg/logging.py` doesn't make `import logging` in `app/` the repo's own module."""
    _write(repo, "pkg/logging.py", "def setup():\n    return 1\n")
    _write(repo, "pkg/report.py", "def info(text):\n    return text\n")
    _write(repo, "app/use.py", "import logging\n\nlogging.info('x')\n")

    graph = build_python_graph(repo)

    assert _callers(graph, "pkg.report.info") == []


def test_build_python_graph_reaches_a_neighbour_module_imported_by_its_file_name(repo):
    """A script folder imports its neighbours by file name (`import score`)."""
    _write(repo, "tools/bench/score.py", "def total(xs):\n    return sum(xs)\n")
    _write(repo, "tools/bench/run.py", "import score\n\nscore.total([1])\n")

    graph = build_python_graph(repo)

    assert _callers(graph, "tools.bench.score.total") == [("tools/bench/run.py", 3)]


def _how(graph, name):
    return [(s.source, s.resolution) for s in graph.callers.get(name, [])]


def test_build_python_graph_records_how_each_caller_was_linked(repo):
    _write(
        repo, "pkg/money.py", "def total(xs):\n    return sum(xs)\n\n\ndef tax():\n    return 1\n"
    )
    _write(repo, "pkg/cart.py", "class Cart:\n    def checkout(self):\n        return 1\n")
    _write(
        repo,
        "app/use.py",
        "from pkg.money import total\n\n\ndef local():\n    return 0\n\n\n"
        "def pay(cart):\n    return total([1]) + local() + tax() + cart.checkout()\n",
    )

    graph = build_python_graph(repo)

    assert _how(graph, "pkg.money.total") == [("ast", "import")]
    assert _how(graph, "app.use.local") == [("ast", "same_file")]
    assert _how(graph, "pkg.money.tax") == [("ast", "name_only")]
    assert _how(graph, "pkg.cart.Cart.checkout") == [("ast", "name_only")]
    assert not any(s.stale for sites in graph.callers.values() for s in sites)
