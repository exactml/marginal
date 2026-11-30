from marginal.config.schema import DeepLevel, LightLevel, ReviewLevels
from marginal.graph import CallSite, ChangedDefinition, Definition, SymbolGraph
from marginal.review.routing import Route, route_files

LEVELS = ReviewLevels(
    light=LightLevel(model="cheap", paths=["docs/*", "tests/*"], max_lines=5),
    deep=DeepLevel(model="reviewer", paths=["*/auth/*"]),
)


def file(name, lines=2, status="modified"):
    patch = "@@ -1,1 +1,1 @@\n" + "+x\n" * lines
    return {"filename": name, "patch": patch, "status": status}


def changed(name, file_name, callers=()):
    definition = Definition(qualified_name=name, file=file_name, line_start=1, line_end=9)
    return ChangedDefinition(
        definition=definition, callers=[CallSite(file=f, line=1) for f in callers]
    )


def levels_of(routes):
    return {r.filename: r.level for r in routes}


def test_without_levels_every_file_is_standard():
    routes = route_files([file("docs/a.md"), file("src/auth/x.py")], ReviewLevels(), None, [])

    assert levels_of(routes) == {"docs/a.md": "standard", "src/auth/x.py": "standard"}


def test_a_small_file_on_a_light_path_is_light():
    assert route_files([file("docs/a.md")], LEVELS, None, []) == [
        Route("docs/a.md", "light", "matches review.levels.light.paths, 2 lines")
    ]


def test_a_light_path_over_max_lines_is_standard():
    [route] = route_files([file("docs/a.md", lines=6)], LEVELS, None, [])

    assert route.level == "standard"
    assert "over light.max_lines" in route.reason


def test_a_light_path_without_a_diff_is_standard():
    [route] = route_files([{"filename": "docs/a.png"}], LEVELS, None, [])

    assert route.level == "standard"


def test_a_python_file_changing_a_definition_is_never_light():
    graph = SymbolGraph()
    routes = route_files(
        [file("tests/test_a.py")], LEVELS, graph, [changed("test_a.f", "tests/test_a.py")]
    )

    assert levels_of(routes) == {"tests/test_a.py": "standard"}


def test_a_python_file_the_graph_saw_change_nothing_in_is_light():
    routes = route_files([file("tests/conftest.py")], LEVELS, SymbolGraph(), [])

    assert levels_of(routes) == {"tests/conftest.py": "light"}


def test_a_python_file_the_graph_didnt_see_is_never_light():
    unparsed = SymbolGraph(unparsed_files=["tests/broken.py"])

    assert levels_of(route_files([file("tests/a.py")], LEVELS, None, [])) == {
        "tests/a.py": "standard"
    }
    assert levels_of(route_files([file("tests/broken.py")], LEVELS, unparsed, [])) == {
        "tests/broken.py": "standard"
    }
    assert levels_of(
        route_files([file("tests/old.py", status="removed")], LEVELS, SymbolGraph(), [])
    ) == {"tests/old.py": "standard"}


def test_a_deep_path_is_deep():
    [route] = route_files([file("src/auth/token.py")], LEVELS, None, [])

    assert (route.level, route.reason) == ("deep", "matches review.levels.deep.paths")


def test_a_definition_with_outside_callers_is_deep():
    routes = route_files(
        [file("src/api.py")], LEVELS, SymbolGraph(), [changed("api.get", "src/api.py", ["b.py"])]
    )

    assert levels_of(routes) == {"src/api.py": "deep"}


def test_outside_callers_stay_standard_without_a_deep_level():
    levels = ReviewLevels(light=LEVELS.light)
    routes = route_files(
        [file("src/api.py")], levels, SymbolGraph(), [changed("api.get", "src/api.py", ["b.py"])]
    )

    assert levels_of(routes) == {"src/api.py": "standard"}


def test_linked_files_share_the_higher_level():
    graph = SymbolGraph(callers={"auth.check": [CallSite(file="tests/test_auth.py", line=3)]})
    routes = route_files(
        [file("src/auth/check.py"), file("tests/test_auth.py")],
        LEVELS,
        graph,
        [changed("auth.check", "src/auth/check.py")],
    )

    assert routes[1] == Route("tests/test_auth.py", "deep", "linked by a call to src/auth/check.py")


def test_a_chain_of_links_reaches_the_highest_level():
    graph = SymbolGraph(
        callers={
            "b.f": [CallSite(file="tests/a.py", line=1)],
            "c.g": [CallSite(file="tests/b.py", line=1)],
        }
    )
    routes = route_files(
        [file("tests/a.py"), file("tests/b.py"), file("src/auth/c.py")],
        LEVELS,
        graph,
        [changed("b.f", "tests/b.py"), changed("c.g", "src/auth/c.py")],
    )

    assert levels_of(routes) == {
        "tests/a.py": "deep",
        "tests/b.py": "deep",
        "src/auth/c.py": "deep",
    }


def test_removed_dash_lines_count_as_changed_lines():
    # A removed Markdown rule shows as `----`; GitHub patches have no file headers.
    patch = "@@ -1,6 +1,1 @@\n intro\n" + "----\n" * 6
    [route] = route_files([{"filename": "docs/a.md", "patch": patch}], LEVELS, None, [])

    assert route.level == "standard"
