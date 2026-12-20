import subprocess

import pytest

from marginal.graph import (
    build_graph,
    build_python_graph,
    build_typescript_graph,
    find_out_of_diff_callers,
    source,
)
from marginal.graph.languages import typescript

pytest.importorskip("tree_sitter_typescript")


@pytest.fixture
def repo(tmp_path):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    return tmp_path


def _write(repo, relative_path, content):
    path = repo / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    subprocess.run(["git", "add", "-N", "--", relative_path], cwd=repo, check=True)


def _callers(graph, qualified_name):
    return [(site.file, site.line) for site in graph.callers.get(qualified_name, [])]


def test_a_changed_signature_surfaces_its_untouched_caller_in_another_file(repo):
    _write(
        repo,
        "src/order.ts",
        "export function calcTotal(order: Order, currency: string): number {\n"
        "  return order.total;\n"
        "}\n",
    )
    _write(
        repo,
        "src/checkout.ts",
        "import { calcTotal } from './order';\n"
        "\n"
        "export function checkout(order: Order) {\n"
        "  return calcTotal(order);\n"
        "}\n",
    )
    graph = build_graph(repo)

    files = [
        {
            "filename": "src/order.ts",
            "patch": (
                "@@ -1,3 +1,3 @@\n"
                "-export function calcTotal(order: Order): number {\n"
                "+export function calcTotal(order: Order, currency: string): number {\n"
                "   return order.total;\n"
                " }\n"
            ),
        }
    ]

    changed = find_out_of_diff_callers(graph, files)

    assert [c.definition.qualified_name for c in changed] == ["src/order.ts:calcTotal"]
    assert [(site.file, site.line) for site in changed[0].callers] == [("src/checkout.ts", 4)]


def test_indexes_functions_classes_methods_and_function_valued_consts(repo):
    _write(
        repo,
        "src/a.ts",
        "export const add = (a: number, b: number) => a + b;\n"
        "let mul = function (a, b) { return a * b; };\n"
        "export class Cart {\n"
        "  total() { return add(1, 2); }\n"
        "  static empty = () => new Cart();\n"
        "}\n"
        "const limit = 3;\n",
    )

    graph = build_typescript_graph(repo)

    assert set(graph.definitions) == {
        "src/a.ts:add",
        "src/a.ts:mul",
        "src/a.ts:Cart",
        "src/a.ts:Cart.total",
        "src/a.ts:Cart.empty",
    }
    cart = graph.definitions["src/a.ts:Cart"]
    assert (cart.line_start, cart.line_end) == (3, 6)
    assert _callers(graph, "src/a.ts:add") == [("src/a.ts", 4)]
    assert _callers(graph, "src/a.ts:Cart") == [("src/a.ts", 5)]


def test_resolves_a_method_call_by_its_property_name(repo):
    _write(repo, "src/a.ts", "export class Cart {\n  checkout() {}\n}\n")
    _write(repo, "src/b.ts", "export function pay(cart: Cart) {\n  cart.checkout();\n}\n")

    graph = build_typescript_graph(repo)

    assert _callers(graph, "src/a.ts:Cart.checkout") == [("src/b.ts", 2)]


def test_lists_a_files_callers_in_source_order(repo):
    _write(repo, "src/a.ts", "export function pay() {}\n")
    _write(repo, "src/b.ts", "pay();\nfunction f() {\n  pay();\n}\npay();\n")

    graph = build_typescript_graph(repo)

    assert _callers(graph, "src/a.ts:pay") == [("src/b.ts", 1), ("src/b.ts", 3), ("src/b.ts", 5)]


def test_skips_functions_nested_inside_a_function_but_counts_their_calls(repo):
    _write(repo, "src/a.ts", "export function helper() {}\n")
    _write(
        repo,
        "src/b.ts",
        "export function outer() {\n"
        "  const inner = () => helper();\n"
        "  function deeper() {}\n"
        "  return inner();\n"
        "}\n",
    )

    graph = build_typescript_graph(repo)

    assert set(graph.definitions) == {"src/a.ts:helper", "src/b.ts:outer"}
    assert _callers(graph, "src/a.ts:helper") == [("src/b.ts", 2)]


def test_prefers_the_same_file_definition_when_names_collide(repo):
    _write(repo, "src/a.ts", "export function format() {}\n")
    _write(repo, "src/b.ts", "function format() {}\nexport const show = () => format();\n")

    graph = build_typescript_graph(repo)

    assert _callers(graph, "src/b.ts:format") == [("src/b.ts", 2)]
    assert _callers(graph, "src/a.ts:format") == []


def test_leaves_a_globally_ambiguous_call_unresolved(repo):
    _write(repo, "src/a.ts", "export function format() {}\n")
    _write(repo, "src/b.ts", "export function format() {}\n")
    _write(repo, "src/c.ts", "export const show = () => format();\n")

    graph = build_typescript_graph(repo)

    assert graph.callers == {}


def test_prefers_the_typescript_source_over_checked_in_compiled_output(repo):
    _write(repo, "src/order.ts", "export function calcTotal() {}\n")
    _write(repo, "lib/order.js", "function calcTotal() {}\nexports.calcTotal = calcTotal;\n")
    _write(repo, "src/order.d.ts", "export declare function calcTotal(): void;\n")
    _write(repo, "src/cart.ts", "calcTotal();\n")

    graph = build_typescript_graph(repo)

    assert "src/order.d.ts:calcTotal" not in graph.definitions
    assert _callers(graph, "src/order.ts:calcTotal") == [("src/cart.ts", 1)]


def test_a_getter_setter_pair_is_one_definition_not_an_ambiguous_name(repo):
    _write(
        repo,
        "src/a.ts",
        "export class Cart {\n  get total() { return 1; }\n  set total(v) {}\n  checkout() {}\n}\n",
    )
    _write(repo, "src/b.ts", "function f(c: Cart) {\n  c.checkout();\n}\n")

    graph = build_typescript_graph(repo)

    assert graph.definitions["src/a.ts:Cart.total"].line_start == 2
    assert _callers(graph, "src/a.ts:Cart.checkout") == [("src/b.ts", 2)]


def test_methods_of_class_expressions_get_the_class_prefix(repo):
    _write(
        repo,
        "src/a.ts",
        "export const Repo = class { save() {} };\n"
        "export default class extends Base { save() {} }\n"
        "export function save() {}\n",
    )

    graph = build_typescript_graph(repo)

    assert {"src/a.ts:Repo.save", "src/a.ts:default.save", "src/a.ts:save"} <= set(
        graph.definitions
    )


def test_skips_minified_and_oversized_javascript(repo, monkeypatch):
    monkeypatch.setattr(typescript, "_MAX_FILE_BYTES", 100)
    _write(repo, "static/vendor.min.js", "function pay() {}\n")
    _write(repo, "dist/index.js", "function pay() {}\n" + "// padding\n" * 20)
    _write(repo, "src/a.ts", "export function pay() {}\n")

    graph = build_typescript_graph(repo)

    assert set(graph.definitions) == {"src/a.ts:pay"}
    assert graph.unparsed_files == []


def test_a_jsx_element_counts_as_a_call_to_its_component(repo):
    _write(repo, "src/Button.tsx", "export function Button(props) {\n  return null;\n}\n")
    _write(repo, "src/Panel.tsx", "export function Panel(props) {\n  return null;\n}\n")
    _write(repo, "src/div.ts", "export function div() {}\n")
    _write(
        repo,
        "src/App.tsx",
        "import * as ui from './ui';\n"
        "export function App() {\n"
        "  return (\n"
        "    <div>\n"
        '      <Button label="x" />\n'
        "      <ui.Panel>hi</ui.Panel>\n"
        "    </div>\n"
        "  );\n"
        "}\n",
    )

    graph = build_typescript_graph(repo)

    assert _callers(graph, "src/Button.tsx:Button") == [("src/App.tsx", 5)]
    assert _callers(graph, "src/Panel.tsx:Panel") == [("src/App.tsx", 6)]
    assert _callers(graph, "src/div.ts:div") == []


def test_indexes_tsx_and_javascript_files(repo):
    _write(repo, "src/math.js", "export const add = (a, b) => a + b;\n")
    _write(repo, "src/legacy.cjs", "function sum(xs) { return xs.reduce(add, 0); }\n")
    _write(
        repo,
        "src/App.tsx",
        "export function App() {\n  return <button onClick={() => add(1, 2)} />;\n}\n",
    )
    _write(repo, "src/cast.ts", "export const n = () => add(<number>value, 1);\n")

    graph = build_typescript_graph(repo)

    assert set(graph.definitions) == {
        "src/math.js:add",
        "src/legacy.cjs:sum",
        "src/App.tsx:App",
        "src/cast.ts:n",
    }
    assert sorted(_callers(graph, "src/math.js:add")) == [("src/App.tsx", 2), ("src/cast.ts", 1)]


def test_a_file_with_a_syntax_error_still_contributes_what_parsed(repo):
    _write(repo, "src/a.ts", "export function helper() {}\nconst broken = ;\n")

    graph = build_typescript_graph(repo)

    assert "src/a.ts:helper" in graph.definitions
    assert graph.unparsed_files == []


def test_lists_a_non_utf8_file_as_unparsed(repo):
    (repo / "a.ts").write_bytes(b"export const s = '\xff';\n")
    subprocess.run(["git", "add", "-N", "a.ts"], cwd=repo, check=True)

    graph = build_typescript_graph(repo)

    assert graph.unparsed_files == ["a.ts"]


def test_python_files_get_the_same_graph_as_build_python_graph(repo):
    _write(repo, "pkg/a.py", "def helper():\n    return 1\n")
    _write(repo, "pkg/b.py", "def use():\n    return helper()\n")
    _write(repo, "src/a.ts", "export function helper() {}\n")

    graph = build_graph(repo)
    python = build_python_graph(repo)

    assert {k: v for k, v in graph.definitions.items() if k.startswith("pkg.")} == (
        python.definitions
    )
    assert {k: v for k, v in graph.callers.items() if k.startswith("pkg.")} == python.callers
    assert "src/a.ts:helper" in graph.definitions


def test_skips_typescript_without_the_ts_extra(repo, monkeypatch, capsys):
    def missing():
        raise ImportError("No module named 'tree_sitter'")

    monkeypatch.setattr(typescript, "_parsers", missing)
    _write(repo, "pkg/a.py", "def helper():\n    return 1\n")
    _write(repo, "src/a.ts", "export function helper() {}\n")

    graph = build_graph(repo)

    assert set(graph.definitions) == {"pkg.a.helper"}
    assert capsys.readouterr().err.count("marginal-review[ts]") == 1


def test_no_note_without_the_ts_extra_when_there_are_no_typescript_files(repo, monkeypatch, capsys):
    def missing():
        raise ImportError("No module named 'tree_sitter'")

    monkeypatch.setattr(typescript, "_parsers", missing)
    _write(repo, "pkg/a.py", "def helper():\n    return 1\n")

    build_graph(repo)

    assert capsys.readouterr().err == ""


def test_a_typescript_crash_keeps_the_python_graph(repo, monkeypatch, capsys):
    def crash(_repo_root):
        raise RuntimeError("parser blew up")

    monkeypatch.setattr(source, "build_typescript_graph", crash)
    _write(repo, "pkg/a.py", "def helper():\n    return 1\n")
    _write(repo, "src/a.ts", "export function helper() {}\n")

    graph = build_graph(repo)

    assert set(graph.definitions) == {"pkg.a.helper"}
    assert "parser blew up" in capsys.readouterr().err


@pytest.mark.parametrize(
    "caller",
    [
        "export const load = (text: string) => JSON.parse(text);\n",
        "export function pick(seen: Set<string>) {\n  seen.parse('k');\n}\n",
        "export class Form {\n  read() {\n    return this.parse();\n  }\n}\n",
        "export const load = () => api.client.parse();\n",
    ],
    ids=["global", "parameter", "this", "chain"],
)
def test_a_call_on_an_object_never_reaches_a_module_function(repo, caller):
    """#442: `JSON.parse(...)` isn't a call to the repo's only top-level `parse`."""
    _write(repo, "src/App.tsx", "export function parse(text: string) {}\n")
    _write(repo, "src/use.ts", caller)

    graph = build_typescript_graph(repo)

    assert _callers(graph, "src/App.tsx:parse") == []


def test_a_call_on_an_imported_namespace_still_reaches_its_function(repo):
    _write(repo, "src/utils.ts", "export function parse(text: string) {}\n")
    _write(repo, "src/use.ts", "import * as utils from './utils';\nutils.parse('x');\n")

    graph = build_typescript_graph(repo)

    assert _callers(graph, "src/utils.ts:parse") == [("src/use.ts", 2)]


@pytest.mark.parametrize(
    "caller",
    [
        "export function show(keyOf: (f: F) => string, f: F) {\n  return keyOf(f);\n}\n",
        "export const show = ({ keyOf }: Props) => keyOf(1);\n",
        "export function show() {\n  const keyOf = (f: F) => f.id;\n  return keyOf(1);\n}\n",
        "export function show() {\n  return keyOf(1);\n  function keyOf(f) {}\n}\n",
        "export function show(xs) {\n  for (const keyOf of xs) keyOf();\n}\n",
    ],
    ids=["parameter", "destructured-parameter", "const", "hoisted-function", "for-of"],
)
def test_a_locally_bound_name_never_reaches_a_top_level_definition(repo, caller):
    """#442: a `keyOf` parameter isn't the repo's top-level `keyOf`."""
    _write(repo, "src/Reviews.tsx", "export function keyOf(f: F) {}\n")
    _write(repo, "src/Quality.tsx", caller)

    graph = build_typescript_graph(repo)

    assert _callers(graph, "src/Reviews.tsx:keyOf") == []


def test_a_default_value_reads_the_outer_name(repo):
    _write(repo, "src/Reviews.tsx", "export function keyOf(f: F) {}\n")
    _write(repo, "src/Quality.tsx", "export function show(k = keyOf(1)) {}\n")

    graph = build_typescript_graph(repo)

    assert _callers(graph, "src/Reviews.tsx:keyOf") == [("src/Quality.tsx", 1)]


def test_doesnt_guess_a_method_a_module_function_shares_a_name_with(repo):
    _write(repo, "src/store.ts", "export class Store {\n  add(x: number) {}\n}\n")
    _write(repo, "src/Cost.tsx", "export function add(a: number, b: number) {}\n")
    _write(repo, "src/use.ts", "export const mark = (seen: Set<number>) => seen.add(1);\n")

    graph = build_typescript_graph(repo)

    assert _callers(graph, "src/store.ts:Store.add") == []


def test_a_javascript_module_function_still_makes_a_method_call_ambiguous(repo):
    """Preferring `.ts` over `.js` must not drop the function that makes `add` ambiguous."""
    _write(repo, "src/store.ts", "export class Store {\n  add(x: number) {}\n}\n")
    _write(repo, "lib/math.js", "export function add(a, b) {}\n")
    _write(repo, "src/use.ts", "export const mark = (seen: Set<number>) => seen.add(1);\n")

    graph = build_typescript_graph(repo)

    assert _callers(graph, "src/store.ts:Store.add") == []


@pytest.mark.parametrize(
    ("caller", "line"),
    [
        ("const utils = require('./utils');\nutils.parse('x');\n", 2),
        (
            "export function load() {\n"
            "  const utils = require('./utils');\n"
            "  return utils.parse('x');\n"
            "}\n",
            3,
        ),
        ("import utils = require('./utils');\nutils.parse('x');\n", 2),
    ],
    ids=["require", "require-in-function", "import-require"],
)
def test_a_call_on_a_required_module_still_reaches_its_function(repo, caller, line):
    _write(repo, "src/utils.ts", "export function parse(text: string) {}\n")
    _write(repo, "src/use.ts", caller)

    graph = build_typescript_graph(repo)

    assert _callers(graph, "src/utils.ts:parse") == [("src/use.ts", line)]


def test_an_import_alias_binds_only_the_alias(repo):
    """`{ client as api }` binds `api`; `client.parse()` is on some other object."""
    _write(repo, "src/utils.ts", "export function parse(text: string) {}\n")
    _write(
        repo,
        "src/use.ts",
        "import { client as api } from './x';\nconst client = make();\nclient.parse('x');\n",
    )

    graph = build_typescript_graph(repo)

    assert _callers(graph, "src/utils.ts:parse") == []


def test_a_call_through_an_import_never_means_the_files_own_function(repo):
    _write(
        repo,
        "src/a.ts",
        "import * as path from 'path';\nexport function join() {}\npath.join('x');\njoin();\n",
    )

    graph = build_typescript_graph(repo)

    assert _callers(graph, "src/a.ts:join") == [("src/a.ts", 4)]


def test_records_how_each_caller_was_linked(repo):
    _write(repo, "src/a.ts", "export function pay() {}\n")
    _write(repo, "src/b.ts", "function fmt() {}\nexport const show = () => fmt() + pay();\n")

    graph = build_typescript_graph(repo)

    how = {n: [(s.source, s.resolution) for s in sites] for n, sites in graph.callers.items()}
    assert how == {
        "src/b.ts:fmt": [("tree_sitter", "same_file")],
        "src/a.ts:pay": [("tree_sitter", "name_only")],
    }
