import importlib
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from marginal.context import graph_and_context
from marginal.graph import build_graph
from marginal.graph.errors import UnreadableIndexError
from marginal.graph.indexes.scip import _import_lines, _is_callable, read_scip_index

FIXTURES = Path(__file__).parent / "fixtures" / "scip"


def _callers(language):
    root = FIXTURES / language
    graph, _ = read_scip_index(root / "index.scip", root)
    return graph, {
        name: [(site.file, site.line) for site in sites] for name, sites in graph.callers.items()
    }


def test_python_callers_resolve_aliases_and_same_named_methods():
    _, callers = _callers("py")

    assert callers == {
        "shop.order/calc_total": [
            ("shop/checkout.py", 5),
            ("shop/legacy.py", 5),  # `ct(...)`, imported `as ct`
            ("shop/modcall.py", 6),  # `shop.order.calc_total(...)` after `import shop.order`
            ("shop/report.py", 12),
            ("tests/check_order.py", 5),
        ],
        "shop.order/order_size": [("shop/report.py", 8)],  # `key=order_size`
        "shop.order/Order": [("tests/check_order.py", 5)],  # `Order()`, not `order: Order`
        "shop.order/Order#save": [("shop/checkout.py", 6)],
        "shop.order/User#save": [("shop/admin.py", 5)],
    }


def test_typescript_callers_resolve_aliases_and_same_named_methods():
    _, callers = _callers("ts")

    assert callers == {
        "src/order.ts/calcTotal": [
            ("src/checkout.ts", 4),
            ("src/legacy.ts", 4),  # `ct(...)`, imported `as ct`
            ("src/modcall.ts", 5),  # `order.calcTotal(...)` after `import * as order`
            ("src/report.ts", 16),
            ("test/order.test.ts", 5),
        ],
        "src/order.ts/orderSize": [
            ("src/report.ts", 8),
            ("src/report.ts", 8),
            ("src/report.ts", 12),  # `orders.map(orderSize)`
        ],
        "src/order.ts/Order": [("test/order.test.ts", 4)],  # `new Order()`, not `o: Order`
        "src/order.ts/Order#save": [("src/checkout.ts", 5)],
        "src/order.ts/User#save": [("src/admin.ts", 4)],
        "test/order.test.ts/testCalcTotal": [("test/order.test.ts", 7)],
    }


@pytest.mark.parametrize("language", ["py", "ts"])
def test_multi_line_import_is_not_a_caller(language):
    _, callers = _callers(language)

    report = "shop/report.py" if language == "py" else "src/report.ts"
    import_lines = {1, 2, 3, 4, 5}
    assert not [
        site
        for sites in callers.values()
        for site in sites
        if site[0] == report and site[1] in import_lines
    ]


def test_definitions_span_their_body_including_an_arrow_function_const():
    graph, _ = _callers("ts")

    size = graph.definitions["src/order.ts/orderSize"]
    save = graph.definitions["src/order.ts/User#save"]
    assert (size.file, size.line_start, size.line_end) == ("src/order.ts", 7, 9)
    assert (save.line_start, save.line_end) == (19, 21)
    # Classes are, for their constructor calls; fields and interfaces aren't.
    assert {"src/order.ts/Order", "src/order.ts/User"} <= set(graph.definitions)
    assert not {"src/order.ts/Order#lines", "src/order.ts/Line"} & set(graph.definitions)


@pytest.mark.parametrize(
    ("language", "name"), [("py", "shop.config/RATES"), ("ts", "src/config.ts/RATES")]
)
def test_a_multi_line_constant_is_not_a_callable(language, name):
    graph, callers = _callers(language)

    assert name not in graph.definitions
    assert name not in callers


@pytest.mark.parametrize(
    ("hover", "callable_"),
    [
        ("```ts\nvar orderSize: (order: Order) => number\n```", True),
        ("```ts\nconst pick: <T>(items: T[]) => T\n```", True),
        ("```ts\nvar RATES: { EUR: number; USD: number; }\n```", False),
        ("```ts\nvar handlers: { onSave: () => void; }\n```", False),
    ],
)
def test_a_variable_is_callable_only_when_its_hover_type_is_a_function(hover, callable_):
    """Whatever span the indexer gives its definition."""
    assert _is_callable("scip-typescript npm fx 1.0.0 src/`a.ts`/x.", hover) is callable_


@pytest.mark.parametrize("content", [b"not a scip index", b""])
def test_unreadable_index_raises_unreadable_index_error(tmp_path, content):
    (tmp_path / "index.scip").write_bytes(content)

    with pytest.raises(UnreadableIndexError):
        read_scip_index(tmp_path / "index.scip", tmp_path)


def _python_repo(tmp_path):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "a.py").write_text("def helper():\n    return 1\n")
    (tmp_path / "b.py").write_text("from a import helper\n\n\ndef use():\n    return helper()\n")
    return [
        {
            "filename": "a.py",
            "patch": "@@ -1,2 +1,2 @@\n def helper():\n-    return 0\n+    return 1",
        }
    ]


def _track(tmp_path):
    """The graph reads only files git tracks; `git add -N` is enough."""
    subprocess.run(["git", "add", "-N", "."], cwd=tmp_path, check=True)


def _context(tmp_path, files):
    _track(tmp_path)
    _, context = graph_and_context(str(tmp_path), files, enabled=True)
    return [(c.definition.qualified_name, [(s.file, s.line) for s in c.callers]) for c in context]


def test_without_an_index_the_built_in_graph_is_used(tmp_path, capsys):
    files = _python_repo(tmp_path)

    assert _context(tmp_path, files) == [("a.helper", [("b.py", 5)])]
    assert capsys.readouterr().err == ""


def test_an_index_in_the_repo_root_is_read(tmp_path):
    shutil.copytree(FIXTURES / "py", tmp_path, dirs_exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    files = [{"filename": "shop/order.py", "patch": "@@ -13,2 +13,2 @@\n def save(self):\n-x\n+y"}]

    # The edit is inside `Order` too, whose callers are the calls that construct it.
    assert _context(tmp_path, files) == [
        ("shop.order/Order", [("tests/check_order.py", 5)]),
        ("shop.order/Order#save", [("shop/checkout.py", 6)]),
    ]


def test_a_corrupt_index_falls_back_with_a_warning(tmp_path, capsys):
    files = _python_repo(tmp_path)
    (tmp_path / "index.scip").write_bytes(b"not a scip index")

    assert _context(tmp_path, files) == [("a.helper", [("b.py", 5)])]
    assert "couldn't read SCIP index index.scip, using the built-in" in capsys.readouterr().err


def test_without_protobuf_the_index_falls_back_with_a_warning(tmp_path, capsys, monkeypatch):
    files = _python_repo(tmp_path)
    shutil.copy(FIXTURES / "py" / "index.scip", tmp_path)
    monkeypatch.setitem(sys.modules, "google.protobuf.message", None)

    assert _context(tmp_path, files) == [("a.helper", [("b.py", 5)])]
    assert "marginal-review[scip]" in capsys.readouterr().err


def test_files_the_index_misses_come_from_source(tmp_path):
    """`shop/late.py` was added after the index was built: its definition and
    its calls come from the Python builder, and its call into an indexed
    file lands under the index's name for that definition."""
    shutil.copytree(FIXTURES / "py", tmp_path, dirs_exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "shop" / "late.py").write_text(
        "from shop.order import calc_total\n\n\ndef late(order):\n"
        "    return calc_total(order, 'EUR')\n\n\ndef later(order):\n    return late(order)\n"
    )

    _track(tmp_path)

    graph = build_graph(tmp_path, "index.scip")

    assert ("shop/late.py", 5) in [(s.file, s.line) for s in graph.callers["shop.order/calc_total"]]
    assert graph.definitions["shop.late.late"].file == "shop/late.py"
    assert [(s.file, s.line) for s in graph.callers["shop.late.late"]] == [("shop/late.py", 9)]
    # An indexed file's definitions come from the index only.
    assert "shop.order.calc_total" not in graph.definitions


def test_a_call_from_an_indexed_file_into_a_new_file_is_kept(tmp_path):
    """An indexed file edited to call a function added after the index was
    built: the index can't hold that call, so the source graph's is kept."""
    shutil.copytree(FIXTURES / "py", tmp_path, dirs_exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "shop" / "late.py").write_text("def late(order):\n    return order\n")
    order = tmp_path / "shop" / "order.py"
    order.write_text(
        order.read_text()
        + "\n\nfrom shop.late import late\n\n\ndef use_late(order):\n    return late(order)\n"
    )

    _track(tmp_path)

    graph = build_graph(tmp_path, "index.scip")

    assert [s.file for s in graph.callers["shop.late.late"]] == ["shop/order.py"]


def test_a_malformed_index_falls_back_to_source(tmp_path, monkeypatch):
    shutil.copytree(FIXTURES / "py", tmp_path, dirs_exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)

    def broken(index, repo_root):
        raise IndexError("list index out of range")

    monkeypatch.setattr(importlib.import_module("marginal.graph.index"), "read_scip_index", broken)

    _track(tmp_path)

    graph = build_graph(tmp_path, "index.scip")

    assert "shop.order.calc_total" in graph.definitions


def test_skips_documents_outside_the_repo(tmp_path):
    """A crafted index (it can come from the PR) can't point at `../.env` or `/proc`."""
    from marginal.graph.indexes import scip_pb2

    index = scip_pb2.Index()
    for path in ("shop/a.py", "../outside.py", "/etc/passwd", "shop/../../x.py"):
        document = index.documents.add(relative_path=path)
        document.occurrences.add(
            range=[0, 4, 5], symbol="scip-python python shop 0 `shop.a`/f().", symbol_roles=1
        )
        document.occurrences.add(range=[1, 0, 1], symbol="scip-python python shop 0 `shop.a`/f().")
    (tmp_path / "shop").mkdir()
    (tmp_path / "shop" / "a.py").write_text("def f():\nf()\n")
    (tmp_path / "index.scip").write_bytes(index.SerializeToString())
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    _track(tmp_path)

    graph, files = read_scip_index(tmp_path / "index.scip", tmp_path)

    assert files == {"shop/a.py"}
    assert {s.file for sites in graph.callers.values() for s in sites} <= {"shop/a.py"}


def test_skips_documents_for_untracked_files(tmp_path):
    """An index built after `pip install .` also covers its untracked `build/lib/` copy."""
    from marginal.graph.indexes import scip_pb2

    index = scip_pb2.Index()
    for path, package in (("shop/a.py", "shop"), ("build/lib/shop/a.py", "build.lib.shop")):
        symbol = f"scip-python python shop 0 `{package}.a`/f()."
        document = index.documents.add(relative_path=path)
        document.occurrences.add(range=[0, 4, 5], symbol=symbol, symbol_roles=1)
        document.occurrences.add(range=[1, 0, 1], symbol=symbol)
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text("def f():\nf()\n")
    (tmp_path / "index.scip").write_bytes(index.SerializeToString())
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "-N", "shop"], cwd=tmp_path, check=True)

    graph, files = read_scip_index(tmp_path / "index.scip", tmp_path)

    assert files == {"shop/a.py"}
    assert [d.file for d in graph.definitions.values()] == ["shop/a.py"]


class _Occurrence:
    def __init__(self, line, symbol):
        self.range = [line, 0, 1]
        self.symbol = symbol
        self.symbol_roles = 0


def test_a_require_destructure_marks_only_its_own_lines():
    """The walk up from `} = require(...)` stops at its `const {`, not at the
    first `import` above it, so the call in between stays a caller."""
    text = [
        'import { Order } from "./order";',
        "export function total() {",
        "  return calcTotal();",
        "}",
        "const {",
        "  calcTotal,",
        '} = require("./order");',
    ]
    module = "scip-typescript npm fx 1.0.0 src/`order.ts`/"

    lines = _import_lines(text, [_Occurrence(0, module), _Occurrence(6, module)])

    assert lines == {0, 4, 5, 6}


def test_a_call_through_a_module_after_a_closing_brace_is_not_an_import():
    text = [
        'import * as order from "./order";',
        "function f(o) {",
        "  if (!o) {",
        "    return 0;",
        "  } else if (order.calcTotal(o) > 0) {",
        "    return 1;",
        "  }",
        "}",
        "import {",
        "  calcTotal,",
        '} from "./order";',
    ]
    module = "scip-typescript npm fx 1.0.0 src/`order.ts`/"

    lines = _import_lines(
        text, [_Occurrence(0, module), _Occurrence(4, module), _Occurrence(10, module)]
    )

    assert lines == {0, 8, 9, 10}


def test_typescript_files_the_index_misses_come_from_tree_sitter(tmp_path):
    """`src/late.ts` was added after the index was built: tree-sitter supplies
    its definition and calls, and its call into indexed `src/order.ts` lands
    under the index's name for `calcTotal`."""
    pytest.importorskip("tree_sitter_typescript")
    shutil.copytree(FIXTURES / "ts", tmp_path, dirs_exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "src" / "late.ts").write_text(
        'import { calcTotal } from "./order";\n\n'
        'export function late(o) {\n  return calcTotal(o, "EUR");\n}\n'
    )
    (tmp_path / "src" / "later.ts").write_text("late(null);\n")

    _track(tmp_path)

    graph = build_graph(tmp_path, "index.scip")

    assert graph.definitions["src/late.ts:late"].file == "src/late.ts"
    assert [(s.file, s.line) for s in graph.callers["src/late.ts:late"]] == [("src/later.ts", 1)]
    calc_total = next(
        n
        for n, d in graph.definitions.items()
        if d.file == "src/order.ts" and n.endswith("calcTotal")
    )
    assert ("src/late.ts", 4) in [(s.file, s.line) for s in graph.callers[calc_total]]


def _stale_index_repo(tmp_path):
    """The Python fixture with its index committed, then a PR that adds 3
    lines at the top of `shop/order.py` and a new file calling `calc_total`."""
    shutil.copytree(FIXTURES / "py", tmp_path, dirs_exist_ok=True)
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    subprocess.run([*git, "commit", "-qm", "base"], cwd=tmp_path, check=True)
    order = tmp_path / "shop" / "order.py"
    order.write_text("import decimal\n\n\n" + order.read_text())
    (tmp_path / "shop" / "late.py").write_text(
        "from shop.order import calc_total\n\n\n"
        "def late(order):\n    return calc_total(order, 'TRY')\n"
    )
    _track(tmp_path)
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=tmp_path, capture_output=True, text=True, check=True
    ).stdout
    return head.strip()


def _sites(graph, name):
    return sorted((site.file, site.line) for site in graph.callers.get(name, []))


@pytest.mark.parametrize("with_commit_file", [True, False])
def test_a_file_changed_since_the_index_was_built_comes_from_source(tmp_path, with_commit_file):
    commit = _stale_index_repo(tmp_path)
    if with_commit_file:
        (tmp_path / "index.scip.commit").write_text(commit + "\n")

    graph = build_graph(tmp_path, "index.scip")

    # `shop/order.py` moved 3 lines: its definitions come from source, at their new lines.
    calc_total = graph.definitions["shop.order.calc_total"]
    assert (calc_total.line_start, calc_total.line_end) == (4, 5)
    assert "shop.order/calc_total" not in graph.definitions
    # The index's precise callers stay: `ct(...)` through an alias, and `order.save()`.
    assert _sites(graph, "shop.order.calc_total") == [
        ("shop/checkout.py", 5),
        ("shop/late.py", 5),  # new file
        ("shop/legacy.py", 5),  # `ct`, which name match can't see
        ("shop/modcall.py", 6),
        ("shop/report.py", 12),
        ("tests/check_order.py", 5),
    ]
    assert _sites(graph, "shop.order.Order.save") == [("shop/checkout.py", 6)]
    # An unchanged file still comes from the index.
    assert "shop.report/grand_total" in graph.definitions


def test_a_body_edit_that_moves_no_line_is_caught_by_the_commit_file(tmp_path):
    """A new call at the end of an unchanged-looking file: only the commit file sees it."""
    commit = _stale_index_repo(tmp_path)
    (tmp_path / "index.scip.commit").write_text(commit)
    admin = tmp_path / "shop" / "admin.py"
    admin.write_text(
        admin.read_text().replace("import User", "import User, order_size")
        + "\n\ndef audit(order):\n    return order_size(order)\n"
    )

    graph = build_graph(tmp_path, "index.scip")

    assert ("shop/admin.py", 9) in _sites(graph, "shop.order.order_size")


def test_a_commit_missing_from_a_shallow_clone_is_compared_through_the_api(tmp_path):
    _stale_index_repo(tmp_path)
    (tmp_path / "index.scip.commit").write_text("a" * 40)
    asked = []

    def compare(base, head):
        asked.append((base, head))
        return [{"filename": "shop/order.py"}, {"filename": "shop/late.py"}]

    graph = build_graph(tmp_path, "index.scip", compare)

    head = asked[0][1]
    assert asked == [("a" * 40, head), (head, "a" * 40)]  # both ways
    assert "shop.order.calc_total" in graph.definitions


def test_an_index_past_the_compare_limit_falls_back_to_source(tmp_path, capsys):
    _stale_index_repo(tmp_path)
    (tmp_path / "index.scip.commit").write_text("a" * 40)

    graph = build_graph(tmp_path, "index.scip", lambda b, h: [{"filename": "x"}] * 300)

    assert not any("/" in name for name in graph.definitions)  # no index names
    assert "more than 300 files behind" in capsys.readouterr().err


def test_an_index_whose_changes_cant_be_listed_falls_back_to_source(tmp_path, capsys):
    """The commit isn't in the clone and the compare API fails."""
    _stale_index_repo(tmp_path)
    (tmp_path / "index.scip.commit").write_text("a" * 40)

    def compare(base, head):
        raise RuntimeError("404 Not Found")

    graph = build_graph(tmp_path, "index.scip", compare)

    assert not any("/" in name for name in graph.definitions)  # no index names
    err = capsys.readouterr().err
    assert "couldn't list files changed since aaaaaaa: 404 Not Found" in err
    assert "built from a commit marginal couldn't compare" in err


def test_compare_paths_are_read_relative_to_a_repo_root_below_the_top_folder(tmp_path):
    from marginal.graph.changes import ChangeDetector

    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "svc").mkdir()
    (tmp_path / "svc" / "index.scip.commit").write_text("a" * 40)
    (tmp_path / "svc" / "a.py").write_text("x = 1\n")
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    subprocess.run([*git, "commit", "-qm", "c"], cwd=tmp_path, check=True)

    changes = ChangeDetector(
        tmp_path / "svc",
        lambda b, h: [{"filename": "svc/a.py"}, {"filename": "other/b.py"}],
    ).since(Path("index.scip.commit"))

    assert changes.files == {"a.py"}


def test_a_definition_after_an_emoji_is_found_with_utf16_columns():
    from marginal.graph.indexes.scip import _at

    line = 'const s = "🎉"; function calcTotal() {}'
    start = len(line[: line.index("calcTotal")].encode("utf-16-le")) // 2

    assert "calcTotal" in _at(line, start, start + len("calcTotal"))
    start = len(line[: line.index("calcTotal")].encode())
    assert "calcTotal" in _at(line, start, start + len("calcTotal"))  # UTF-8 bytes


def test_a_stale_file_no_source_builder_reads_keeps_its_index_data(tmp_path):
    """A Go file the PR changed: the index's stale data beats nothing."""
    from marginal.graph.indexes import scip_pb2

    index = scip_pb2.Index()
    symbol = "scip-go gomod shop 0 `shop/order`/Total()."
    for path, role in (("order.go", 1), ("main.go", 0)):
        document = index.documents.add(relative_path=path)
        document.occurrences.add(range=[0, 5, 10], symbol=symbol, symbol_roles=role)
    (tmp_path / "order.go").write_text("func Total() {}\n")
    (tmp_path / "main.go").write_text("Total()\n")
    (tmp_path / "index.scip").write_bytes(index.SerializeToString())
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    subprocess.run([*git, "commit", "-qm", "c"], cwd=tmp_path, check=True)
    commit = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=tmp_path, capture_output=True, text=True, check=True
    ).stdout
    (tmp_path / "index.scip.commit").write_text(commit)
    (tmp_path / "order.go").write_text("func Total() {}\n// edited\n")
    (tmp_path / "main.go").write_text("Total()\n// edited\n")  # only calls, changed too

    graph = build_graph(tmp_path, "index.scip")

    assert _sites(graph, "shop/order/Total") == [("main.go", 1)]


def test_a_deleted_function_isnt_linked_to_a_method_of_the_same_name(tmp_path):
    """The PR removes top-level `calc_total`; a method `Order.calc_total` stays."""
    commit = _stale_index_repo(tmp_path)
    (tmp_path / "index.scip.commit").write_text(commit)
    order = tmp_path / "shop" / "order.py"
    order.write_text(
        order.read_text()
        .replace("def calc_total(order, currency):\n", "def _gone(order, currency):\n")
        .replace(
            '    def save(self):\n        print("order saved")',
            "    def calc_total(self):\n        return 0",
        )
    )

    graph = build_graph(tmp_path, "index.scip")

    assert ("shop/legacy.py", 5) not in _sites(graph, "shop.order.Order.calc_total")


def test_a_deleted_file_no_source_builder_reads_loses_its_index_data(tmp_path):
    from marginal.graph.indexes import scip_pb2

    index = scip_pb2.Index()
    symbol = "scip-go gomod shop 0 `shop/order`/Total()."
    for path, role in (("order.go", 1), ("main.go", 0)):
        document = index.documents.add(relative_path=path)
        document.occurrences.add(range=[0, 5, 10], symbol=symbol, symbol_roles=role)
    (tmp_path / "order.go").write_text("func Total() {}\n")
    (tmp_path / "main.go").write_text("Total()\n")
    (tmp_path / "index.scip").write_bytes(index.SerializeToString())
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    subprocess.run([*git, "commit", "-qm", "c"], cwd=tmp_path, check=True)
    commit = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=tmp_path, capture_output=True, text=True, check=True
    ).stdout
    (tmp_path / "index.scip.commit").write_text(commit)
    subprocess.run(["git", "rm", "-q", "order.go"], cwd=tmp_path, check=True)

    graph = build_graph(tmp_path, "index.scip")

    assert "shop/order/Total" not in graph.definitions


@pytest.mark.parametrize(
    "symbol, name",
    [
        ("scip-python python shop 0 `shop.order`/Order#save().", "save"),
        ("scip-typescript npm shop 0 src/`order.ts`/Order#", "Order"),
        ("scip-typescript npm shop 0 src/`order.ts`/calcTotal(+1).", "calcTotal"),
        ("scip-typescript npm shop 0 src/`order.ts`/`my-name`().", None),
        ("scip-typescript npm shop 0 src/`order.ts`/`a.b`.", None),
    ],
)
def test_the_short_name_is_read_off_a_symbol_unless_escaped(symbol, name):
    from marginal.graph.indexes.scip import _SHORT_NAME

    match = _SHORT_NAME.search(symbol)
    assert (match.group(1) if match else None) == name


def test_the_compare_path_counts_uncommitted_edits(tmp_path):
    from marginal.graph.changes import ChangeDetector

    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "index.scip.commit").write_text("a" * 40)
    (tmp_path / "a.py").write_text("x = 1\n")
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    subprocess.run([*git, "commit", "-qm", "c"], cwd=tmp_path, check=True)
    (tmp_path / "a.py").write_text("x = 2\n")

    changes = ChangeDetector(tmp_path, lambda b, h: []).since(Path("index.scip.commit"))

    assert changes.files == {"a.py"}


def test_a_call_only_file_with_shifted_lines_is_marked_moved():
    from marginal.graph.indexes.scip import _moved

    symbol = "scip-python python shop 0 `shop.order`/calc_total()."
    definitions = {symbol: None}
    reference = _Occurrence(4, symbol)
    reference.range = [4, 11, 21]
    calls = [
        "from shop.order import calc_total",
        "",
        "",
        "def f(order):",
        "    return calc_total(order)",
    ]

    assert not _moved(calls, [reference], definitions)
    assert _moved(["", "", *calls], [reference], definitions)  # 2 lines added on top


def test_a_reference_through_an_import_alias_is_not_moved():
    from marginal.graph.indexes.scip import _moved

    symbol = "scip-python python shop 0 `shop.order`/calc_total()."
    imported = _Occurrence(0, symbol)
    imported.range = [0, 23, 39]  # scip-python's import range: `calc_total as ct`
    reference = _Occurrence(4, symbol)
    reference.range = [4, 11, 13]
    text = [
        "from shop.order import calc_total as ct",
        "",
        "",
        "def f(order):",
        "    return ct(order)",
    ]

    assert not _moved(text, [imported, reference], {symbol: None})


def test_a_dunder_read_off_the_class_is_not_moved():
    from marginal.graph.indexes.scip import _moved

    symbol = "scip-python python shop 0 `shop.order`/Order#"
    definition = _Occurrence(0, symbol)
    definition.range = [0, 6, 11]
    definition.symbol_roles = 1
    reference = _Occurrence(2, symbol)
    reference.range = [2, 20, 27]  # scip-python's `self.__doc__` points at `Order#`
    text = ["class Order:", "    def describe(self):", "        return self.__doc__"]

    assert not _moved(text, [definition, reference], {symbol: None})
    # A function's reference landing on a dunder is still an edit since indexing.
    function = "scip-python python shop 0 `shop.order`/describe()."
    reference.symbol = function
    assert _moved(text, [reference], {function: None})


def test_a_src_layout_definition_is_linked_by_name(tmp_path):
    from marginal.graph.reconcile import _same_name

    names = ["src.shop.order.calc_total", "src.shop.order.Order.calc_total"]

    assert _same_name("shop.order/calc_total", names) == "src.shop.order.calc_total"
    assert _same_name("shop.order/Order#calc_total", names) == "src.shop.order.Order.calc_total"


def test_a_longer_name_or_an_unrelated_as_is_still_moved():
    from marginal.graph.indexes.scip import _moved

    symbol = "scip-python python shop 0 `shop.order`/calc()."
    reference = _Occurrence(1, symbol)
    reference.range = [1, 11, 15]

    # `calc_total` now sits where `calc` was recorded.
    assert _moved(["import shop", "    return calc_total(x)"], [reference], {symbol: None})
    # `with ... as f` isn't an import alias of `calc`.
    reference.range = [1, 11, 12]
    assert _moved(["with open(p) as f:", "    return f(x)    "], [reference], {symbol: None})


def test_a_reference_through_a_default_import_is_not_moved():
    from marginal.graph.indexes.scip import _moved

    symbol = "scip-typescript npm shop 0 src/`order.ts`/calcTotal()."
    imported = _Occurrence(0, symbol)
    imported.range = [0, 7, 11]
    reference = _Occurrence(1, symbol)
    reference.range = [1, 0, 4]
    text = ["import calc from './order';", "calc(order);"]

    assert not _moved(text, [imported, reference], {symbol: None})


def test_a_reference_through_a_require_destructuring_alias_is_not_moved():
    from marginal.graph.indexes.scip import _moved

    symbol = "scip-typescript npm shop 0 src/`order.js`/calcTotal()."
    imported = _Occurrence(0, symbol)
    imported.range = [0, 8, 17]  # only `calcTotal`
    reference = _Occurrence(1, symbol)
    reference.range = [1, 0, 2]
    text = ['const { calcTotal: ct } = require("./order");', "ct(order);"]

    assert not _moved(text, [imported, reference], {symbol: None})
    assert _moved([text[0], "xy(order);"], [imported, reference], {symbol: None})
    # An object key elsewhere on the import line isn't an alias.
    imported.range = [0, 8, 17]
    text = ['import {calcTotal} from "./order";const x={calcTotal:xy}', "xy(order);"]
    assert _moved(text, [imported, reference], {symbol: None})
    # Nor is the other branch of a ternary.
    ternary = _Occurrence(0, symbol)
    ternary.range = [0, 38, 47]
    text = ['import {calcTotal} from "./order";f(c?calcTotal:xy)', "xy(order);"]
    assert _moved(text, [imported, ternary, reference], {symbol: None})


def test_a_minified_line_is_encoded_once_for_all_its_occurrences():
    from marginal.graph.indexes.scip import _encoded, _moved

    symbol = "scip-typescript npm shop 0 src/`order.ts`/calcTotal()."
    calls = []
    for i in range(1000):
        call = _Occurrence(0, symbol)
        call.range = [0, i * 13, i * 13 + 9]
        calls.append(call)
    _encoded.cache_clear()

    assert not _moved(["calcTotal(a);" * 1000], calls, {symbol: None})
    assert _encoded.cache_info().misses == 1


def test_an_index_built_in_a_package_folder_reads_paths_from_its_project_root(tmp_path):
    """`cd web && scip-typescript index` writes `src/order.ts` for `web/src/order.ts`."""
    from marginal.graph.indexes import scip_pb2

    shutil.copytree(FIXTURES / "ts", tmp_path / "web")
    index = scip_pb2.Index()
    index.ParseFromString((tmp_path / "web" / "index.scip").read_bytes())
    index.metadata.project_root = (tmp_path / "web").as_uri()
    (tmp_path / "web" / "index.scip").write_bytes(index.SerializeToString())
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    _track(tmp_path)
    _, at_root = _callers("ts")

    graph, files = read_scip_index(tmp_path / "web" / "index.scip", tmp_path)

    assert files and all(f.startswith("web/") for f in files)
    assert {
        name: [(site.file, site.line) for site in sites] for name, sites in graph.callers.items()
    } == {name: [(f"web/{file}", line) for file, line in sites] for name, sites in at_root.items()}


def test_an_index_that_matches_no_repo_file_falls_back_with_a_warning(tmp_path, capsys):
    from marginal.graph.indexes import scip_pb2

    files = _python_repo(tmp_path)
    index = scip_pb2.Index()
    index.metadata.project_root = "file:///somewhere/else"
    index.documents.add(relative_path="src/elsewhere.py")
    (tmp_path / "index.scip").write_bytes(index.SerializeToString())

    assert _context(tmp_path, files) == [("a.helper", [("b.py", 5)])]
    assert "none of the 1 files in" in capsys.readouterr().err


def test_change_detection_names_each_outcome(tmp_path):
    from marginal.graph.changes import ChangeDetector

    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t"]
    (tmp_path / "a.py").write_text("x = 1\n")
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    subprocess.run([*git, "commit", "-qm", "c"], cwd=tmp_path, check=True)
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=tmp_path, capture_output=True, text=True, check=True
    ).stdout.strip()
    commit_file = Path("index.scip.commit")
    detector = ChangeDetector(tmp_path, lambda b, h: [{"filename": "a.py"}] * 300)

    assert detector.since(commit_file).status == "unknown"  # no commit file

    (tmp_path / commit_file).write_text("not a sha")
    assert detector.since(commit_file).status == "unknown"

    (tmp_path / commit_file).write_text(head)
    assert detector.since(commit_file).status == "known"  # in the clone: git diff

    (tmp_path / commit_file).write_text("b" * 40)
    assert detector.since(commit_file).status == "too_many"  # not in the clone: compare
    assert ChangeDetector(tmp_path).since(commit_file).status == "uncompared"  # no compare


@pytest.mark.parametrize("failing", ["HEAD", "--show-prefix"])
def test_a_git_failure_on_the_compare_path_is_uncompared(tmp_path, monkeypatch, failing):
    """Not an exception that drops the whole graph."""
    from marginal.graph.changes import ChangeDetector

    (tmp_path / "index.scip.commit").write_text("a" * 40)

    def git(self, *args):
        # `git diff <commit>` fails (not in the clone), then `rev-parse <failing>`.
        if args[-1] in ("a" * 40, failing):
            raise subprocess.CalledProcessError(128, ["git", *args])
        return ""

    monkeypatch.setattr(ChangeDetector, "_git", git)
    detector = ChangeDetector(tmp_path, lambda b, h: [])

    assert detector.since(Path("index.scip.commit")).status == "uncompared"


def _src_layout_repo(tmp_path, installed):
    """`src/shop/order.py` and a test importing it, indexed the way
    scip-python does with the project installed or not: uninstalled, the
    imported name is a `local` symbol and the call in the test is lost."""
    from marginal.graph.indexes import scip_pb2

    files = {
        "src/shop/__init__.py": "",
        "src/shop/order.py": "def calc_total(order):\n    return 0\n",
        "tests/test_order.py": (
            "from shop.order import calc_total\n\n\n"
            "def test_total():\n    assert calc_total(1) == 0\n"
        ),
        "tests/test_io.py": "from pandas import read_csv\n\n\ndef test_io():\n    read_csv('a')\n",
    }
    for path, text in files.items():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(text)
    calc = "scip-python python shop 0 `shop.order`/calc_total()."
    imported = calc if installed else "local 0"
    index = scip_pb2.Index()
    order = index.documents.add(relative_path="src/shop/order.py")
    order.occurrences.add(range=[0, 4, 14], symbol=calc, symbol_roles=1)
    test = index.documents.add(relative_path="tests/test_order.py")
    module = "scip-python python shop 0 `shop.order`/__init__:"
    test.occurrences.add(range=[0, 5, 15], symbol=module)
    test.occurrences.add(range=[0, 23, 33], symbol=imported)
    test.occurrences.add(range=[4, 11, 21], symbol=imported)
    io = index.documents.add(relative_path="tests/test_io.py")
    io.occurrences.add(range=[0, 5, 11], symbol="scip-python python shop 0 `pandas`/__init__:")
    io.occurrences.add(range=[0, 19, 27], symbol="local 0")
    (tmp_path / "index.scip").write_bytes(index.SerializeToString())
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    subprocess.run([*git, "commit", "-qm", "c"], cwd=tmp_path, check=True)
    commit = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=tmp_path, capture_output=True, text=True, check=True
    ).stdout
    (tmp_path / "index.scip.commit").write_text(commit)


def test_an_unresolved_import_of_the_repos_own_code_takes_the_built_in_graph(tmp_path, capsys):
    _src_layout_repo(tmp_path, installed=False)

    graph, files = read_scip_index(tmp_path / "index.scip", tmp_path)
    assert graph.unresolved_files == ["tests/test_order.py"]
    assert "tests/test_order.py" not in files
    # Only a third-party import (`pandas`) is unresolved: the index stays.
    assert "tests/test_io.py" in files

    graph = build_graph(tmp_path, "index.scip")

    # The call the index lost comes back from source, under the index's definition.
    assert _sites(graph, "shop.order/calc_total") == [("tests/test_order.py", 5)]
    err = capsys.readouterr().err
    assert "1 file(s) import this repo's own code that index.scip couldn't resolve" in err
    assert "changed since" not in err


def test_an_index_built_after_installing_is_used_as_is(tmp_path, capsys):
    _src_layout_repo(tmp_path, installed=True)

    graph, files = read_scip_index(tmp_path / "index.scip", tmp_path)

    assert graph.unresolved_files == []
    assert "tests/test_order.py" in files
    assert _sites(build_graph(tmp_path, "index.scip"), "shop.order/calc_total") == [
        ("tests/test_order.py", 5)
    ]
    assert "couldn't resolve" not in capsys.readouterr().err


def test_own_modules_are_read_from_where_python_imports_them():
    from marginal.graph.indexes.scip import _own_modules

    own = _own_modules(
        {
            "pyproject.toml",
            "src/shop/__init__.py",
            "src/shop/order.py",
            "packages/plugin/pyproject.toml",
            "packages/plugin/src/ns/b.py",
            "dags/databricks.py",
            "alembic/env.py",
            "marginal/__init__.py",
            "marginal/cli.py",
        }
    )

    assert {"shop", "shop.order", "ns", "ns.b"} <= own
    assert "order" not in own  # inside the `shop` package
    assert "databricks" not in own  # a third-party name, not a top-level module here
    assert "alembic" not in own  # migrations folder, not a package: `from alembic import op`
    assert {"marginal", "marginal.cli"} <= own  # a flat-layout package


def test_every_module_on_an_import_line_is_checked():
    from marginal.graph.indexes.scip import _imports_own_unresolved

    reference = _Occurrence(0, "local 0")
    own = {"shop", "shop.order"}

    assert _imports_own_unresolved(["import os, shop.order as so"], [reference], {0}, own)
    assert not _imports_own_unresolved(["import os, json"], [reference], {0}, own)
    continued = _Occurrence(1, "local 0")
    text = ["from shop.order \\", "    import calc_total"]
    assert _imports_own_unresolved(text, [continued], {0, 1}, own)


def test_an_import_alias_in_a_resolved_index_isnt_unresolved():
    from marginal.graph.indexes.scip import _imports_own_unresolved

    alias = _Occurrence(0, "local 0")
    alias.range = [0, 21, 23]  # `so`, which scip-python names `local` even when resolved

    assert not _imports_own_unresolved(["import shop.order as so"], [alias], {0}, {"shop.order"})


def test_a_call_into_a_decorated_definition_survives_the_merge():
    """The index starts `calc_total` at `@staticmethod`, the source at its `def`."""
    from marginal.graph.reconcile import _merge
    from marginal.graph.schema import CallSite, Definition, SymbolGraph

    index = SymbolGraph(
        definitions={
            "shop.order/Order#calc_total": Definition(
                qualified_name="shop.order/Order#calc_total",
                file="shop/order.py",
                line_start=2,
                line_end=4,
            )
        }
    )
    source = SymbolGraph(
        definitions={
            "shop.order.Order.calc_total": Definition(
                qualified_name="shop.order.Order.calc_total",
                file="shop/order.py",
                line_start=3,
                line_end=4,
            )
        },
        callers={
            "shop.order.Order.calc_total": [
                CallSite(source="ast", resolution="import", file="tests/test_order.py", line=5)
            ]
        },
    )

    merged = _merge(index, {"shop/order.py"}, source)

    assert _sites(merged, "shop.order/Order#calc_total") == [("tests/test_order.py", 5)]


_CLASS = "scip-python python shop 0 `shop.change`/Change#"


@pytest.mark.parametrize(
    ("hover", "callable_"),
    [
        ("```python\nclass Change:\n```", True),
        ("```python\n@dataclass(frozen=True)\nclass Change:\n```", True),
        ("```python\n@decorator(\n    arg,\n)\nclass Change:\n```", True),
        ("```python\n@dataclass\n@other\nclass Change(Base):\n```", True),
        ('```python\n@d(")")\nclass Change:\n```', True),
        ('```python\n@d(\n    "(",\n)\nclass Change:\n```', True),
        ("```python\n@property\ndef change(self) -> int\n```", False),
    ],
)
def test_a_decorated_class_is_callable(hover, callable_):
    """#441: scip-python puts a class's decorators first in its hover."""
    assert _is_callable(_CLASS, hover) is callable_


def test_a_class_without_a_hover_is_found_from_its_source_line(tmp_path):
    """#441: a class symbol with no hover is a class when its definition line is one."""
    from marginal.graph.indexes import scip_pb2

    index = scip_pb2.Index()
    symbol = "scip-python python shop 0 `shop.levels`/ReviewLevels#"
    definition = index.documents.add(relative_path="shop/levels.py")
    definition.occurrences.add(range=[0, 6, 18], symbol=symbol, symbol_roles=1)
    use = index.documents.add(relative_path="shop/use.py")
    use.occurrences.add(range=[1, 11, 23], symbol=symbol)
    (tmp_path / "shop").mkdir()
    (tmp_path / "shop" / "levels.py").write_text("class ReviewLevels(BaseModel):\n    pass\n")
    (tmp_path / "shop" / "use.py").write_text("def make():\n    return ReviewLevels()\n")
    (tmp_path / "index.scip").write_bytes(index.SerializeToString())
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    _track(tmp_path)

    graph, _ = read_scip_index(tmp_path / "index.scip", tmp_path)

    assert "shop.levels/ReviewLevels" in graph.definitions
    assert [(s.file, s.line) for s in graph.callers["shop.levels/ReviewLevels"]] == [
        ("shop/use.py", 2)
    ]


def _go_repo(tmp_path):
    """`main.go` calls `Total` in `order.go`; no source builder reads Go."""
    from marginal.graph.schema import CallSite, Definition, SymbolGraph

    (tmp_path / "order.go").write_text("func Total() {}\n")
    (tmp_path / "main.go").write_text("Total()\n")
    return SymbolGraph(
        definitions={
            "shop/order/Total": Definition(
                qualified_name="shop/order/Total", file="order.go", line_start=1, line_end=1
            )
        },
        callers={
            "shop/order/Total": [
                CallSite(file="main.go", line=1, source="scip", resolution="symbol")
            ]
        },
    )


@pytest.mark.parametrize(
    ("status", "changed", "text_check_passes", "stale"),
    [
        ("known", set(), True, False),
        ("known", {"main.go"}, True, True),
        ("unknown", set(), True, True),
        ("uncompared", set(), True, True),
        ("too_many", set(), True, True),
        ("known", set(), False, True),
    ],
    ids=["proven-current", "changed", "no-commit-file", "uncompared", "too-many", "text-check"],
)
def test_a_file_no_source_builder_reads_is_stale_unless_proven_current(
    tmp_path, status, changed, text_check_passes, stale
):
    """#445: index data kept for an unread file is flagged when it may be out of date."""
    from marginal.graph.changes import Changes
    from marginal.graph.reconcile import SymbolReconciler
    from marginal.graph.schema import SymbolGraph

    index = _go_repo(tmp_path)
    files = {"order.go", "main.go"} if text_check_passes else {"order.go"}
    reconciler = SymbolReconciler(tmp_path, lambda f: f.endswith(".py"), "index.scip")

    graph = reconciler.reconcile(index, files, SymbolGraph(), Changes(status, frozenset(changed)))

    assert [s.stale for s in graph.callers["shop/order/Total"]] == [stale]
