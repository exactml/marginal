from importlib.resources import files

import pytest

from marginal.graph import (
    CallSite,
    ChangedDefinition,
    Definition,
    SymbolGraph,
    find_out_of_diff_callers,
)
from marginal.review import prompt
from marginal.review.prompt import (
    MAX_ENCLOSING_LINES,
    MAX_ENCLOSING_TOTAL_LINES,
    MAX_GRAPH_CONTEXT_CALLEES,
    build_callees_section,
    build_enclosing_section,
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
            _BUILD.qualified_name: [
                CallSite(source="ast", resolution="import", file="pkg/callers.py", line=2)
            ],
            _CONTEXT.qualified_name: [
                CallSite(source="ast", resolution="import", file="pkg/build.py", line=3)
            ],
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
        CallSite(source="ast", resolution="import", file="pkg/callers.py", line=n)
        for n in (2, 5, 9, 12, 20)
    ] + [CallSite(source="ast", resolution="import", file="pkg/other.py", line=1)]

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
        graph.callers[d.qualified_name] = [
            CallSite(source="ast", resolution="import", file="pkg/callers.py", line=2)
        ]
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
                CallSite(source="ast", resolution="import", file="shop/checkout.py", line=2),
                CallSite(source="ast", resolution="import", file="shop/checkout.py", line=3),
            ],
            # Called on a context line only.
            total.qualified_name: [
                CallSite(source="ast", resolution="import", file="shop/checkout.py", line=4)
            ],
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
        graph.callers[name] = [
            CallSite(source="ast", resolution="import", file="shop/checkout.py", line=2)
        ]

    section = build_callees_section(files, graph, [], str(tmp_path))

    assert section is not None
    assert section.count("def to_money(") == MAX_GRAPH_CONTEXT_CALLEES


# -- Enclosing definitions: the whole function around each change ----------


def _enclosing(tmp_path, source, definitions, patch, name="shop/cart.py"):
    """The enclosing section for `patch` to `name`, whose head is `source`,
    with `definitions` as `(qualified_name, line_start, line_end)`."""
    (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / name).write_text(source)
    graph = SymbolGraph(
        definitions={
            q: Definition(qualified_name=q, file=name, line_start=s, line_end=e)
            for q, s, e in definitions
        }
    )
    files = [{"filename": name, "patch": patch}]
    return build_enclosing_section(files, find_out_of_diff_callers(graph, files), str(tmp_path))


def _function(length):
    """A `length`-line function `total`, each body line naming its number."""
    return "def total(items):\n" + "".join(f"    x{n} = {n}\n" for n in range(2, length + 1))


def _one_line_change(line):
    """A patch to `_function` changing `line`, with three lines around it."""
    return (
        f"@@ -{line - 3},7 +{line - 3},7 @@\n"
        + "".join(f"     x{n} = {n}\n" for n in range(line - 3, line))
        + f"-    x{line} = {line}\n+    x{line} = 0\n"
        + "".join(f"     x{n} = {n}\n" for n in range(line + 1, line + 4))
    )


def test_a_one_line_change_shows_the_whole_function_once(tmp_path):
    section = _enclosing(
        tmp_path, _function(60), [("shop.cart.total", 1, 60)], _one_line_change(40)
    )

    assert section.startswith("Full definitions around the changes in this diff")
    assert section.count("--- shop.cart.total (shop/cart.py:1-60) ---") == 1
    assert "\n1: def total(items):\n" in section
    assert "\n36:     x36 = 36\n" in section
    assert section.endswith("\n60:     x60 = 60")
    # The hunk's seven lines are in the diff, so they're one marker here.
    assert "\n… lines 37–43: in the diff below\n44:     x44 = 44" in section
    assert "x40 = " not in section and "x37 = " not in section


def test_two_hunks_in_one_function_show_it_once(tmp_path):
    patch = _one_line_change(10) + _one_line_change(40)

    section = _enclosing(tmp_path, _function(60), [("shop.cart.total", 1, 60)], patch)

    assert section.count("--- shop.cart.total") == 1
    assert "… lines 7–13: in the diff below" in section
    assert "… lines 37–43: in the diff below" in section


def test_a_module_level_change_adds_no_section(tmp_path):
    source = "import os\n\nLIMIT = 1\n\n\n\n\n" + _function(10)
    patch = "@@ -1,3 +1,3 @@\n import os\n \n-LIMIT = 1\n+LIMIT = 2\n"

    assert _enclosing(tmp_path, source, [("shop.cart.total", 8, 17)], patch) is None


def test_a_change_in_a_nested_definition_shows_the_innermost(tmp_path):
    source = "class Cart:\n" + "".join(f"    a{n} = {n}\n" for n in range(2, 20))
    source += "    def total(self):\n" + "".join(f"        b{n} = {n}\n" for n in range(21, 31))
    patch = "@@ -25,1 +25,1 @@\n-        b25 = 25\n+        b25 = 0\n"

    section = _enclosing(
        tmp_path, source, [("shop.cart.Cart", 1, 30), ("shop.cart.Cart.total", 20, 30)], patch
    )

    assert "--- shop.cart.Cart.total (shop/cart.py:20-30) ---" in section
    assert "--- shop.cart.Cart (" not in section
    assert "a2 = 2" not in section


def test_a_function_longer_than_the_cap_is_cut_around_the_change(tmp_path):
    section = _enclosing(
        tmp_path, _function(200), [("shop.cart.total", 1, 200)], _one_line_change(150)
    )

    body = section.split("---\n", 1)[1].splitlines()
    assert body[0] == "… lines 1–109: not shown"
    assert body[-1] == "… lines 190–200: not shown"
    assert "… lines 147–153: in the diff below" in body
    # Every line of the window is either shown or folded into the hunk's marker.
    shown = [line for line in body if not line.startswith("…")]
    assert len(shown) + 7 == MAX_ENCLOSING_LINES
    assert shown[0] == "110:     x110 = 110" and shown[-1] == "189:     x189 = 189"


def test_a_long_function_changed_far_apart_keeps_the_code_around_each_change(tmp_path):
    patch = _one_line_change(10) + _one_line_change(190)

    section = _enclosing(tmp_path, _function(200), [("shop.cart.total", 1, 200)], patch)

    body = section.split("---\n", 1)[1].splitlines()
    assert body[:3] == ["1: def total(items):", "2:     x2 = 2", "3:     x3 = 3"]
    assert "… lines 7–13: in the diff below" in body
    assert "… lines 187–193: in the diff below" in body
    assert body[-1] == "200:     x200 = 200"
    assert any(line.endswith(": not shown") for line in body)


def test_definitions_stop_at_the_total_cap(tmp_path):
    # Six 80-line functions, each changed once: only five fit in 400 lines.
    source = "".join(
        f"def f{i}():\n" + "".join(f"    y = {n}\n" for n in range(79)) for i in range(6)
    )
    definitions = [(f"shop.cart.f{i}", i * 80 + 1, i * 80 + 80) for i in range(6)]
    patch = "".join(
        f"@@ -{i * 80 + 40},1 +{i * 80 + 40},1 @@\n-    y = 38\n+    y = 0\n" for i in range(6)
    )

    section = _enclosing(tmp_path, source, definitions, patch)

    assert section.count("--- shop.cart.f") == 5
    assert "--- shop.cart.f5 " not in section
    blocks = section.split("\n\n")[1:]
    assert sum(len(block.splitlines()) - 1 for block in blocks) <= MAX_ENCLOSING_TOTAL_LINES


def test_a_definition_the_diff_shows_in_full_adds_no_section(tmp_path):
    patch = "@@ -0,0 +1,3 @@\n+def total(items):\n+    x2 = 2\n+    x3 = 3\n"

    assert _enclosing(tmp_path, _function(3), [("shop.cart.total", 1, 3)], patch) is None


def test_the_enclosing_section_redacts_a_secret(tmp_path):
    source = _function(20).replace("x5 = 5", "key = 'AKIAIOSFODNN7EXAMPLE'")

    section = _enclosing(tmp_path, source, [("shop.cart.total", 1, 20)], _one_line_change(15))

    assert "AKIAIOSFODNN7EXAMPLE" not in section and "[REDACTED]" in section
    # The diff has no secret, so its redaction note won't say this.
    assert "replaced with `[REDACTED]` by marginal" in section
    clean = _enclosing(tmp_path, _function(20), [("shop.cart.total", 1, 20)], _one_line_change(15))
    assert "[REDACTED]" not in clean


def test_the_enclosing_section_numbers_lines_as_git_does_past_a_form_feed(tmp_path):
    source = _function(20).replace("x5 = 5", "x5 = '\f'")

    section = _enclosing(tmp_path, source, [("shop.cart.total", 1, 20)], _one_line_change(15))

    assert "\n6:     x6 = 6\n" in section and "\n20:     x20 = 20" in section


def test_the_enclosing_section_skips_a_file_that_isnt_utf8(tmp_path):
    (tmp_path / "shop").mkdir()
    (tmp_path / "shop" / "cart.py").write_bytes(b"\xff\xfe" * 40)
    total = Definition(
        qualified_name="shop.cart.total", file="shop/cart.py", line_start=1, line_end=40
    )
    files = [{"filename": "shop/cart.py", "patch": _one_line_change(15)}]

    section = build_enclosing_section(files, [ChangedDefinition(definition=total)], str(tmp_path))

    assert section is None


def test_the_enclosing_section_is_empty_without_a_graph(tmp_path):
    files = [{"filename": "shop/cart.py", "patch": _one_line_change(15)}]

    assert build_enclosing_section(files, [], str(tmp_path)) is None


def _site(file, line, resolution="import", stale=False, source="ast"):
    return CallSite(file=file, line=line, source=source, resolution=resolution, stale=stale)


@pytest.mark.parametrize(
    ("site", "note"),
    [
        (_site("a.py", 1), None),
        (_site("a.py", 1, "same_file"), None),
        (_site("a.py", 1, "symbol", source="scip"), None),
        (_site("a.py", 1, "name_only"), "matched by name only: may be a different `total`"),
        (
            _site("a.go", 1, "symbol", stale=True, source="scip"),
            "from an index built before this change: the line may have moved",
        ),
    ],
    ids=["import", "same-file", "symbol", "name-only", "stale"],
)
def test_caller_note_names_only_the_callers_to_doubt(site, note):
    assert prompt.caller_note(site, "shop.order.total") == note


@pytest.mark.parametrize(
    "qualified_name",
    [
        "shop.order.total",
        "src/a.ts:Cart.total",
        "shop.order/Cart#total().",
        "shop.order/Cart#total(+1).",
    ],
)
def test_caller_note_names_the_definition_by_its_own_name(qualified_name):
    note = prompt.caller_note(_site("a.py", 1, "name_only"), qualified_name)

    assert note == "matched by name only: may be a different `total`"


@pytest.mark.parametrize(
    ("qualified_name", "name"), [("pkg.mod.données", "données"), ("src/a.ts:$store", "$store")]
)
def test_caller_note_keeps_a_non_ascii_or_dollar_name_whole(qualified_name, name):
    note = prompt.caller_note(_site("a.py", 1, "name_only"), qualified_name)

    assert note == f"matched by name only: may be a different `{name}`"


def test_the_caller_section_notes_doubtful_callers_without_engine_names(tmp_path):
    (tmp_path / "use.py").write_text("x = total(cart)\ny = report.total()\n")
    total = Definition(
        qualified_name="shop.order.total", file="shop/order.py", line_start=1, line_end=2
    )
    changed = ChangedDefinition(
        definition=total,
        callers=[_site("use.py", 2, "name_only"), _site("use.py", 1)],
    )

    section, _ = prompt.graph_context_section([changed], str(tmp_path))

    assert section is not None
    assert "use.py:1\n" in section
    assert "use.py:2  (matched by name only: may be a different `total`)\n" in section
    assert not any(engine in section for engine in ("scip", "tree_sitter", "ast"))


def test_the_caller_budget_takes_exact_callers_then_guesses_then_stale_ones(tmp_path, monkeypatch):
    monkeypatch.setattr(prompt, "MAX_GRAPH_CONTEXT_CALLERS", 3)
    (tmp_path / "use.py").write_text("".join(f"total({n})\n" for n in range(1, 6)))
    total = Definition(
        qualified_name="shop.order.total", file="shop/order.py", line_start=1, line_end=2
    )
    changed = ChangedDefinition(
        definition=total,
        callers=[
            _site("use.py", 1, "symbol", stale=True, source="scip"),
            _site("use.py", 2, "name_only"),
            _site("use.py", 3, "name_only"),
            _site("use.py", 4),
            _site("use.py", 5, "same_file"),
        ],
    )

    _, shown = prompt.graph_context_section([changed], str(tmp_path))

    assert shown == {"use.py:4", "use.py:5", "use.py:2"}


def test_every_review_tone_has_a_wording_line():
    from marginal.config.schema import ReviewTone

    assert set(prompt.TONE_INSTRUCTIONS) == set(ReviewTone)


@pytest.mark.parametrize(
    ("tone", "expected"),
    [
        ("concise", "Write each finding in one or two short sentences."),
        ("detailed", "Explain why it goes wrong and how to fix it, in a short paragraph."),
        ("formal", "Use neutral, formal wording."),
        ("friendly", "Use a warm, collegial voice, without softening the problem."),
        ("strict", "Be direct and blunt about the problem and its effect."),
        ("educational", "Briefly explain why the problem happens so the reader learns from it."),
    ],
)
def test_build_finding_prompt_adds_the_tone_line_next_to_finding_instructions(tone, expected):
    files = [{"filename": "a.py", "patch": "@@ -1 +1 @@\n-x = 1\n+x = 2"}]

    built = prompt.build_finding_prompt(files, [], [], ".", tone=tone)

    sections = built.split("\n\n")
    assert sections[0] == prompt.FINDING_PROMPT_INSTRUCTIONS
    assert expected in sections[1]
    assert "message only -- never its title" in sections[1]


def test_build_finding_prompt_defaults_to_concise_tone():
    files = [{"filename": "a.py", "patch": "@@ -1 +1 @@\n-x = 1\n+x = 2"}]

    built = prompt.build_finding_prompt(files, [], [], ".")

    assert "Write each finding in one or two short sentences." in built
