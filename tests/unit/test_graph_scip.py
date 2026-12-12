from pathlib import Path

import pytest

from marginal.graph.scip import read_scip_index

FIXTURES = Path(__file__).parent / "fixtures" / "scip"


def _callers(language):
    root = FIXTURES / language
    graph = read_scip_index(root / "index.scip", root)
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
def test_unreadable_index_raises_value_error(tmp_path, content):
    (tmp_path / "index.scip").write_bytes(content)

    with pytest.raises(ValueError):
        read_scip_index(tmp_path / "index.scip", tmp_path)
