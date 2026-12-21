import pytest

from marginal.config.schema import Level, LevelRule, ModelSpec, ReviewLevels
from marginal.graph import CallSite, ChangedDefinition, Definition, SymbolGraph
from marginal.review.evidence import Checks
from marginal.review.render import why_lines
from marginal.review.routing import LevelCall, route_files, seen_text
from marginal.review.schema import Finding, Severity

# The recommended setup: docs are always light, a test change of at most 50
# lines is light, and deep's rules are checked first.
LEVELS = ReviewLevels(
    deep=Level(
        model="reviewer",
        rules=[LevelRule(paths=["*/auth/*"]), LevelRule(outside_callers=True)],
    ),
    light=Level(
        model="light_reviewer",
        rules=[
            LevelRule(paths=["docs/*", "*.md", "*.rst"]),
            LevelRule(paths=["tests/*", "*_test.*", "test_*.*"], max_changed_lines=50),
        ],
    ),
)
DOCS = "review.levels.light.rules[0]: paths docs/*, *.md, *.rst"
SMALL = (
    "review.levels.light.rules[1]: paths tests/*, *_test.*, test_*.* and at most 50 changed lines"
)
AUTH = "review.levels.deep.rules[0]: paths */auth/*"
CALLERS = "review.levels.deep.rules[1]: callers outside the diff"
NO_RULE = "no level rule matched"


def patch(added=0, removed=0, context=3, at=1):
    """A one-hunk diff adding and removing lines, starting at line `at`."""
    return (
        f"@@ -{at},{context + removed} +{at},{context + added} @@\n"
        + " same\n" * context
        + "-old\n" * removed
        + "+new\n" * added
    )


def file(name, added=0, removed=0, **patch_args):
    return {"filename": name, "patch": patch(added, removed, **patch_args)}


def changed(name, file_name, callers=()):
    definition = Definition(qualified_name=name, file=file_name, line_start=1, line_end=9)
    return ChangedDefinition(
        definition=definition,
        callers=[CallSite(source="ast", resolution="import", file=f, line=1) for f in callers],
    )


@pytest.mark.parametrize(
    ("changed_file", "callers", "level", "reason"),
    [
        # docs are always light, whatever the size
        (file("docs/guide.md", added=3), [], "light", DOCS),
        (file("docs/guide.md", added=5000), [], "light", DOCS),
        (file("README.md", added=400), [], "light", DOCS),  # *.md matches at any depth
        (file("guides/setup.rst", removed=120), [], "light", DOCS),
        # a test change of at most 50 lines is light: added plus removed, not file length
        (file("tests/test_app.py", added=50), [], "light", SMALL),
        (file("tests/test_app.py", added=25, removed=25), [], "light", SMALL),
        (file("tests/test_big.py", added=3, removed=3, context=3, at=4200), [], "light", SMALL),
        (file("pkg/app_test.go", added=10), [], "light", SMALL),
        (file("web/test_ui.ts", added=10), [], "light", SMALL),
        (file("tests/test_app.go", added=51), [], "standard", NO_RULE),
        (file("tests/test_app.py", added=30, removed=21), [], "standard", NO_RULE),
        # a small change to source code is not light: size isn't reach
        (file("src/big.py", added=3, removed=3, context=3, at=4200), [], "standard", NO_RULE),
        (file("src/app.go", added=1), [], "standard", NO_RULE),
        # a blank line in a hunk (context with its space stripped) is not a change
        ({"filename": "tests/test_a.py", "patch": patch(added=50) + "\n\n\n"}, [], "light", SMALL),
        # a removed `---` or `----` line is a change, not a file header
        ({"filename": "tests/init.sql", "patch": patch() + "----\n" * 51}, [], "standard", NO_RULE),
        # no diff to count (binary, or too big for GitHub): never under the limit
        ({"filename": "tests/logo.png"}, [], "standard", NO_RULE),
        ({"filename": "tests/test_app.py", "patch": ""}, [], "standard", NO_RULE),
        # deep's rules come first, even for docs and small changes
        (file("src/auth/token.py", added=1), [], "deep", AUTH),
        (file("src/auth/README.md", added=2), [], "deep", AUTH),
        (file("src/api.py", added=3), ["src/web.py"], "deep", CALLERS),
        (file("tests/test_api.py", added=3), ["tests/conftest.py"], "deep", CALLERS),
        (file("src/api.py", added=300), ["src/web.py"], "deep", CALLERS),
    ],
)
def test_each_file_resolves_to_one_level(changed_file, callers, level, reason):
    name = str(changed_file["filename"])
    definitions = [changed(f"{name}.f", name, callers)] if callers else []

    [route] = route_files([changed_file], LEVELS, SymbolGraph(), definitions)

    assert (route.level, route.reason) == (level, reason)


def test_without_levels_every_file_is_standard():
    files = [file("docs/a.md", added=1), file("src/auth/x.py", added=900)]

    routes = route_files(files, ReviewLevels(), None, [])

    assert [(r.level, r.reason) for r in routes] == [("standard", NO_RULE)] * 2


def test_conditions_in_one_rule_must_all_hold():
    levels = ReviewLevels(
        light=Level(
            model="light_reviewer", rules=[LevelRule(paths=["tests/*"], max_changed_lines=10)]
        )
    )

    routes = route_files(
        [file("tests/a.py", added=5), file("tests/b.py", added=20), file("src/c.py", added=5)],
        levels,
        None,
        [],
    )

    assert [r.level for r in routes] == ["light", "standard", "standard"]


def test_without_a_deep_level_a_small_change_to_a_widely_called_helper_is_light():
    levels = ReviewLevels(light=LEVELS.light)
    used = [changed("helpers.make", "tests/helpers.py", ["tests/test_web.py"])]

    [route] = route_files([file("tests/helpers.py", added=3)], levels, SymbolGraph(), used)

    assert (route.level, route.reason) == ("light", SMALL)


def test_outside_callers_needs_the_code_graph():
    # Code graph off or failed: no changed definitions are known, so the rule can't hold.
    [route] = route_files([file("src/api.py", added=300)], LEVELS, None, [])

    assert route.level == "standard"


def test_a_file_linked_to_a_deep_file_is_deep():
    graph = SymbolGraph(
        callers={
            "auth.check": [
                CallSite(source="ast", resolution="import", file="tests/test_auth.py", line=3)
            ]
        }
    )

    routes = route_files(
        [file("src/auth/check.py", added=2), file("tests/test_auth.py", added=4)],
        LEVELS,
        graph,
        [changed("auth.check", "src/auth/check.py")],
    )

    assert [(r.level, r.reason) for r in routes] == [
        ("deep", AUTH),
        ("deep", "linked by a call to src/auth/check.py"),
    ]


def test_a_chain_of_links_reaches_the_highest_level():
    graph = SymbolGraph(
        callers={
            "b.f": [CallSite(source="ast", resolution="import", file="src/a.py", line=1)],
            "c.g": [CallSite(source="ast", resolution="import", file="src/b.py", line=1)],
        }
    )

    routes = route_files(
        [file("src/a.py", added=1), file("src/b.py", added=1), file("src/auth/c.py", added=1)],
        LEVELS,
        graph,
        [changed("b.f", "src/b.py"), changed("c.g", "src/auth/c.py")],
    )

    assert [r.level for r in routes] == ["deep", "deep", "deep"]


def test_unlinked_files_keep_their_own_level():
    graph = SymbolGraph(
        callers={
            "auth.check": [
                CallSite(source="ast", resolution="import", file="src/auth/other.py", line=3)
            ]
        }
    )

    routes = route_files(
        [file("src/auth/check.py", added=2), file("docs/a.md", added=4)],
        LEVELS,
        graph,
        [changed("auth.check", "src/auth/check.py")],
    )

    assert [r.level for r in routes] == ["deep", "light"]


def test_a_finding_from_a_split_review_says_what_its_call_read():
    files = [{"filename": f"src/{n}.py"} for n in "abc"]
    standard = LevelCall("standard", ModelSpec(provider="openai", model="gpt-6.1"), None, files)
    stand_in = LevelCall(
        "standard",
        ModelSpec(provider="anthropic", model="claude-opus-5-5"),
        None,
        files[:1],
        fallback_for="light",
    )
    finding = Finding(file="src/a.py", line=None, severity=Severity.HIGH, message="m", trigger="t")
    finding._checks = Checks(quotes=(), trigger_concrete=True, caller_shown=False)
    finding._seen = seen_text(standard, 6)

    assert "- **Seen:** 🔍 Standard · gpt-6.1 · 3 of 6 files" in why_lines(finding)
    assert seen_text(stand_in, 6) == "👀 Quick look · claude-opus-5-5 · 1 of 6 files"
