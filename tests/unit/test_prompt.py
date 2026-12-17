from importlib.resources import files

import pytest

from marginal.graph import CallSite, ChangedDefinition, Definition, SymbolGraph
from marginal.review import prompt
from marginal.review.prompt import (
    MAX_GRAPH_CONTEXT_CALLEES,
    build_callees_section,
    build_pr_map_section,
    load_prompt,
)

PROMPTS = sorted(
    p.name.removesuffix(".md")
    for p in (files("marginal.review") / "prompts").iterdir()
    if p.name.endswith(".md")
)


def test_every_prompt_the_code_loads_is_shipped():
    assert PROMPTS == ["finding", "knowledge", "recheck"]


@pytest.mark.parametrize("name", PROMPTS)
def test_prompt_loads_from_the_installed_package(name):
    text = load_prompt(name)

    assert text.strip()
    assert not text.endswith("\n")


# -- PR map: what the other review levels' files hold ---------------------

_BUILD = Definition(
    qualified_name="pkg.build.build_graph", file="pkg/build.py", line_start=2, line_end=3
)
_CONTEXT = Definition(
    qualified_name="pkg.callers.graph_and_context", file="pkg/callers.py", line_start=1, line_end=2
)


def _split_pr(tmp_path):
    """`pkg/callers.py` is this level's; it calls `build_graph`, added in
    `pkg/build.py` on another level, which calls back into it inside its hunk."""
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "build.py").write_text(
        "import x\n"
        "def build_graph(root, api_key='sk-ant-api03-abcdefghijklmnopqrstuv'):\n"
        "    pass\n"
    )
    (tmp_path / "pkg" / "callers.py").write_text("def graph_and_context():\n    build_graph()\n")
    graph = SymbolGraph(
        definitions={d.qualified_name: d for d in (_BUILD, _CONTEXT)},
        callers={
            _BUILD.qualified_name: [CallSite(file="pkg/callers.py", line=2)],
            _CONTEXT.qualified_name: [CallSite(file="pkg/build.py", line=3)],
        },
    )
    context = [ChangedDefinition(definition=_BUILD), ChangedDefinition(definition=_CONTEXT)]
    mine = [{"filename": "pkg/callers.py", "status": "modified"}]
    others = [{"filename": "pkg/build.py", "status": "added"}]
    return mine, others, graph, context


def test_pr_map_shows_the_other_levels_files_calls_and_definitions(tmp_path):
    mine, others, graph, context = _split_pr(tmp_path)

    section = build_pr_map_section(mine, others, graph, context, str(tmp_path))

    assert section is not None
    assert "  `pkg.build.build_graph` (pkg/build.py:2) is called from pkg/callers.py:2" in section
    # Inside the other level's hunk, so the caller context leaves it out.
    assert "`pkg.callers.graph_and_context` (pkg/callers.py:1) is called from pkg/build.py:3" in (
        section
    )
    assert "  pkg/build.py:2  def build_graph(root, api_key=" in section
    assert "sk-ant-api03" not in section
    assert "  pkg/build.py (added)" in section
    # This level's own definitions are in its diff, not the map.
    assert "pkg/callers.py:1  def" not in section


def test_pr_map_leaves_out_a_definition_in_a_file_that_isnt_utf8(tmp_path):
    mine, others, graph, context = _split_pr(tmp_path)
    (tmp_path / "pkg" / "build.py").write_bytes(b"\xff\xfe\x00def build_graph():\n")

    section = build_pr_map_section(mine, others, graph, context, str(tmp_path))

    assert section is not None and "Definitions changed" not in section
    assert "  pkg/build.py (added)" in section


def test_pr_map_shows_a_signature_split_over_lines(tmp_path):
    mine, others, graph, context = _split_pr(tmp_path)
    (tmp_path / "pkg" / "build.py").write_text(
        "import x\ndef build_graph(\n    root,\n    compare=None,\n) -> Graph:\n    pass\n"
    )

    section = build_pr_map_section(mine, others, graph, context, str(tmp_path))

    assert section is not None
    assert "  pkg/build.py:2  def build_graph( root, compare=None, ) -> Graph:\n" in section


def test_pr_map_without_a_graph_lists_the_files(tmp_path):
    mine, others, _, _ = _split_pr(tmp_path)

    section = build_pr_map_section(mine, others, None, [], str(tmp_path))

    assert section is not None and section.endswith("Files:\n  pkg/build.py (added)")


def test_pr_map_is_empty_when_one_level_reviews_everything(tmp_path):
    mine, _, graph, context = _split_pr(tmp_path)

    assert build_pr_map_section(mine, [], graph, context, str(tmp_path)) is None


def test_pr_map_lists_a_definitions_call_sites_on_one_line(tmp_path):
    mine, others, graph, context = _split_pr(tmp_path)
    graph.callers[_BUILD.qualified_name] = [
        CallSite(file="pkg/callers.py", line=n) for n in (2, 5, 9, 12, 20)
    ] + [CallSite(file="pkg/other.py", line=1)]

    section = build_pr_map_section(mine, others, graph, context, str(tmp_path))

    assert section is not None
    assert "is called from pkg/callers.py:2, 5, 9 (+2 more)" in section
    assert "pkg/other.py" not in section


def test_pr_map_keeps_file_names_when_calls_fill_it(tmp_path, monkeypatch):
    mine, others, graph, context = _split_pr(tmp_path)
    many = [
        Definition(qualified_name=f"pkg.build.f{i}", file="pkg/build.py", line_start=2, line_end=3)
        for i in range(40)
    ]
    context += [ChangedDefinition(definition=d) for d in many]
    for d in many:
        graph.callers[d.qualified_name] = [CallSite(file="pkg/callers.py", line=2)]
    monkeypatch.setattr(prompt, "_PR_MAP_CHARS", 600)

    section = build_pr_map_section(mine, others, graph, context, str(tmp_path))

    assert section is not None and len(section) < 800
    assert "  pkg/build.py (added)" in section
    assert "  pkg/build.py:2  def build_graph(" in section
    assert "`pkg.build.f39`" not in section
    assert section.endswith("more not shown)")


# -- Callees: the definitions the diff's added lines call -----------------

_TO_MONEY = Definition(
    qualified_name="shop.money.to_money", file="shop/money.py", line_start=3, line_end=7
)
# `checkout` keeps `total()` on a context line and adds two calls to `to_money`.
_CHECKOUT_PATCH = (
    "@@ -1,2 +1,4 @@\n def checkout(order):\n+    amount = to_money(order.total())\n"
    "+    fee = to_money(1)\n     return amount\n"
)


def _callee_pr(tmp_path):
    (tmp_path / "shop").mkdir()
    (tmp_path / "shop" / "money.py").write_text(
        "import decimal\n\n"
        "def to_money(\n    value,\n) -> float:\n"
        "    api_key='sk-ant-api03-abcdefghijklmnopqrstuv'\n"
        "    return float(value)\n\n\n"
        "def unrelated():\n    pass\n"
    )
    total = Definition(
        qualified_name="shop.order.total", file="shop/order.py", line_start=1, line_end=2
    )
    graph = SymbolGraph(
        definitions={d.qualified_name: d for d in (_TO_MONEY, total)},
        callers={
            _TO_MONEY.qualified_name: [
                CallSite(file="shop/checkout.py", line=2),
                CallSite(file="shop/checkout.py", line=3),
            ],
            # Called on a context line only.
            total.qualified_name: [CallSite(file="shop/checkout.py", line=4)],
        },
    )
    return [{"filename": "shop/checkout.py", "patch": _CHECKOUT_PATCH}], graph


def test_callees_show_an_added_calls_definition_from_another_file_once(tmp_path):
    files, graph = _callee_pr(tmp_path)

    section = build_callees_section(files, graph, [], str(tmp_path))

    assert section is not None
    assert section.count("shop/money.py:3  def to_money( value, ) -> float:\n") == 1
    assert "7:     return float(value)" in section
    assert "sk-ant-api03" not in section
    # The body stops at the definition's end.
    assert "unrelated" not in section
    assert "shop/order.py" not in section


def test_callees_leave_out_a_callee_the_pr_changes(tmp_path):
    files, graph = _callee_pr(tmp_path)

    changed = [ChangedDefinition(definition=_TO_MONEY)]

    assert build_callees_section(files, graph, changed, str(tmp_path)) is None


def test_callees_skip_an_unresolved_name(tmp_path):
    files, graph = _callee_pr(tmp_path)
    graph.definitions.pop(_TO_MONEY.qualified_name)

    assert build_callees_section(files, graph, [], str(tmp_path)) is None


def test_callees_need_a_graph(tmp_path):
    files, _ = _callee_pr(tmp_path)

    assert build_callees_section(files, None, [], str(tmp_path)) is None


def test_callees_stop_at_the_cap(tmp_path):
    files, graph = _callee_pr(tmp_path)
    for i in range(MAX_GRAPH_CONTEXT_CALLEES + 1):
        name = f"shop.money.f{i}"
        graph.definitions[name] = _TO_MONEY.model_copy(update={"qualified_name": name})
        graph.callers[name] = [CallSite(file="shop/checkout.py", line=2)]

    section = build_callees_section(files, graph, [], str(tmp_path))

    assert section is not None
    assert section.count("def to_money(") == MAX_GRAPH_CONTEXT_CALLEES
