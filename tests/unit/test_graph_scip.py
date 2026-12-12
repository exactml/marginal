import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from marginal.context import graph_and_context
from marginal.graph import build_graph
from marginal.graph.errors import UnreadableIndexError
from marginal.graph.indexes.scip import read_scip_index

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
            ("shop/report.py", 12),
            ("tests/check_order.py", 5),
        ],
        "shop.order/order_size": [("shop/report.py", 8)],  # `key=order_size`
        "shop.order/Order#save": [("shop/checkout.py", 6)],
        "shop.order/User#save": [("shop/admin.py", 5)],
    }


def test_typescript_callers_resolve_aliases_and_same_named_methods():
    _, callers = _callers("ts")

    assert callers == {
        "src/order.ts/calcTotal": [
            ("src/checkout.ts", 4),
            ("src/legacy.ts", 4),  # `ct(...)`, imported `as ct`
            ("src/report.ts", 16),
            ("test/order.test.ts", 5),
        ],
        "src/order.ts/orderSize": [
            ("src/report.ts", 8),
            ("src/report.ts", 8),
            ("src/report.ts", 12),  # `orders.map(orderSize)`
        ],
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
    # Classes and fields aren't callables.
    assert not {"src/order.ts/Order", "src/order.ts/User", "src/order.ts/Order#lines"} & set(
        graph.definitions
    )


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


def _context(tmp_path, files):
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

    assert _context(tmp_path, files) == [("shop.order/Order#save", [("shop/checkout.py", 6)])]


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

    graph = build_graph(tmp_path, "index.scip")

    assert ("shop/late.py", 5) in [(s.file, s.line) for s in graph.callers["shop.order/calc_total"]]
    assert graph.definitions["shop.late.late"].file == "shop/late.py"
    assert [(s.file, s.line) for s in graph.callers["shop.late.late"]] == [("shop/late.py", 9)]
    # An indexed file's definitions come from the index only.
    assert "shop.order.calc_total" not in graph.definitions
