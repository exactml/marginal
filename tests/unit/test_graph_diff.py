import subprocess

import pytest

from marginal.graph import build_python_graph, find_out_of_diff_callers


@pytest.fixture
def repo(tmp_path):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    return tmp_path


def _write(repo, relative_path, content):
    path = repo / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    subprocess.run(["git", "add", "-N", "--", relative_path], cwd=repo, check=True)


def test_find_out_of_diff_callers_surfaces_a_caller_outside_the_diff(repo):
    _write(repo, "pkg/a.py", "def helper():\n    return 1\n")
    _write(repo, "pkg/b.py", "def use_helper():\n    return helper()\n")
    graph = build_python_graph(repo)

    files = [
        {
            "filename": "pkg/a.py",
            "patch": "@@ -1,2 +1,2 @@\n def helper():\n-    return 1\n+    return 2\n",
        }
    ]

    changed = find_out_of_diff_callers(graph, files)

    assert [c.definition.qualified_name for c in changed] == ["pkg.a.helper"]
    assert [(site.file, site.line) for site in changed[0].callers] == [("pkg/b.py", 2)]


def test_find_out_of_diff_callers_excludes_a_caller_thats_also_in_the_diff(repo):
    _write(repo, "pkg/a.py", "def helper():\n    return 1\n")
    _write(repo, "pkg/b.py", "def use_helper():\n    return helper()\n")
    graph = build_python_graph(repo)

    files = [
        {
            "filename": "pkg/a.py",
            "patch": "@@ -1,2 +1,2 @@\n def helper():\n-    return 1\n+    return 2\n",
        },
        {
            "filename": "pkg/b.py",
            "patch": (
                "@@ -1,2 +1,2 @@\n"
                " def use_helper():\n"
                "-    return helper()\n"
                "+    return helper() + 1\n"
            ),
        },
    ]

    changed = find_out_of_diff_callers(graph, files)

    helper_entry = next(c for c in changed if c.definition.qualified_name == "pkg.a.helper")
    assert helper_entry.callers == []


def test_find_out_of_diff_callers_skips_unchanged_definitions(repo):
    _write(
        repo,
        "pkg/a.py",
        "def helper():\n    return 1\n\n\ndef untouched():\n    return 2\n",
    )
    graph = build_python_graph(repo)

    files = [
        {
            "filename": "pkg/a.py",
            "patch": "@@ -1,2 +1,2 @@\n def helper():\n-    return 1\n+    return 2\n",
        }
    ]

    changed = find_out_of_diff_callers(graph, files)

    assert [c.definition.qualified_name for c in changed] == ["pkg.a.helper"]


def test_find_out_of_diff_callers_handles_a_missing_patch(repo):
    _write(repo, "pkg/a.py", "def helper():\n    return 1\n")
    graph = build_python_graph(repo)

    files = [{"filename": "pkg/a.py"}]

    assert find_out_of_diff_callers(graph, files) == []


def test_find_out_of_diff_callers_matches_a_hunk_that_only_partially_overlaps(repo):
    _write(
        repo,
        "pkg/a.py",
        "def helper():\n    return 1\n\n\ndef other():\n    return 2\n",
    )
    graph = build_python_graph(repo)

    # Hunk covers lines 2-3 (the tail of `helper` plus a blank line) --
    # only partially overlapping `helper`'s line_start..line_end span.
    files = [
        {
            "filename": "pkg/a.py",
            "patch": "@@ -2,2 +2,2 @@\n-    return 0\n+    return 1\n \n",
        }
    ]

    changed = find_out_of_diff_callers(graph, files)

    assert [c.definition.qualified_name for c in changed] == ["pkg.a.helper"]


def test_find_out_of_diff_callers_reports_each_touched_definition_once(repo):
    _write(repo, "pkg/a.py", "def helper():\n    return 1\n")
    graph = build_python_graph(repo)

    # Two hunks in the same file both overlap `helper`'s span.
    files = [
        {
            "filename": "pkg/a.py",
            "patch": (
                "@@ -1,1 +1,1 @@\n"
                "-def helper():\n"
                "+def helper(x):\n"
                "@@ -2,1 +2,1 @@\n"
                "-    return 1\n"
                "+    return x\n"
            ),
        }
    ]

    changed = find_out_of_diff_callers(graph, files)

    assert len(changed) == 1


def test_find_out_of_diff_callers_keeps_a_same_file_caller_outside_the_hunks(repo):
    # Like Django's _save_table calling _is_pk_set far below the changed lines:
    # in the changed file, but not in the part of it the diff shows.
    _write(
        repo,
        "pkg/a.py",
        "def helper():\n    return 1\n" + "\n" * 30 + "def save():\n    return helper()\n",
    )
    _write(repo, "pkg/b.py", "def use_helper():\n    return helper()\n")
    graph = build_python_graph(repo)
    files = [
        {
            "filename": "pkg/a.py",
            "patch": "@@ -1,2 +1,2 @@\n def helper():\n-    return 0\n+    return 1\n",
        }
    ]

    changed = find_out_of_diff_callers(graph, files)

    helper = next(c for c in changed if c.definition.qualified_name == "pkg.a.helper")
    # Same-file callers come first.
    assert [(site.file, site.line) for site in helper.callers] == [
        ("pkg/a.py", 34),
        ("pkg/b.py", 2),
    ]


NEIGHBOURS = (
    "def before():\n"
    "    return 0\n"
    "def changed():\n"
    "    x = 1\n"
    "    return x\n"
    "def after():\n"
    "    return 2\n"
)


def test_find_out_of_diff_callers_skips_a_neighbour_only_in_the_context_lines(repo):
    _write(repo, "pkg/a.py", NEIGHBOURS)
    graph = build_python_graph(repo)

    # The hunk's 3 context lines on each side reach into `before` and `after`.
    files = [
        {
            "filename": "pkg/a.py",
            "patch": (
                "@@ -1,7 +1,7 @@\n"
                " def before():\n"
                "     return 0\n"
                " def changed():\n"
                "-    x = 0\n"
                "+    x = 1\n"
                "     return x\n"
                " def after():\n"
                "     return 2\n"
            ),
        }
    ]

    changed = find_out_of_diff_callers(graph, files)

    assert [c.definition.qualified_name for c in changed] == ["pkg.a.changed"]


def test_find_out_of_diff_callers_counts_a_removed_line(repo):
    _write(repo, "pkg/a.py", NEIGHBOURS)
    graph = build_python_graph(repo)

    # A line removed from the middle of `changed`, nothing added.
    files = [
        {
            "filename": "pkg/a.py",
            "patch": (
                "@@ -2,6 +2,5 @@\n"
                "     return 0\n"
                " def changed():\n"
                "     x = 1\n"
                "-    print(x)\n"
                "     return x\n"
                " def after():\n"
            ),
        }
    ]

    changed = find_out_of_diff_callers(graph, files)

    assert [c.definition.qualified_name for c in changed] == ["pkg.a.changed"]


def test_find_out_of_diff_callers_skips_the_neighbour_above_an_edited_first_line(repo):
    _write(repo, "pkg/a.py", NEIGHBOURS)
    graph = build_python_graph(repo)

    # `changed`'s signature is edited; `before` ends on the line right above it.
    files = [
        {
            "filename": "pkg/a.py",
            "patch": (
                "@@ -1,5 +1,5 @@\n"
                " def before():\n"
                "     return 0\n"
                "-def changed(a):\n"
                "+def changed():\n"
                "     x = 1\n"
                "     return x\n"
            ),
        }
    ]

    changed = find_out_of_diff_callers(graph, files)

    assert [c.definition.qualified_name for c in changed] == ["pkg.a.changed"]
