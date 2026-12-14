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
