import pytest

from marginal.context.knowledge import AcceptedClaim
from marginal.review import Evidence
from marginal.review.prompt import build_accepted_section
from marginal.review.schema import Knowledge
from marginal.review.why import has_stated_why, linked_issues, why_section

SOURCES = {
    "pr_body": "Free shipping\n\nMarketing promised free shipping over 100 for the 2026 campaign.",
    "commit": "Round totals down\n\nFinance reconciles to the cent, so never round up.",
    "issue": "",
    "reply": "",
}
DIFF = (
    "@@ -1 +1,3 @@\n"
    "+# finance reconciles every total to the cent\n"
    "+total = round_down(total)\n"
    "+FREE_SHIPPING_MIN = 100  # legal asked for this in the 2025 audit\n"
)


def _knowledge(statement, quote, why_quote, why_from):
    return Knowledge(
        kind="rule",
        statement=statement,
        about="shop/pricing.py",
        evidence=Evidence(file="shop/pricing.py", line=2, quote=quote),
        why_quote=why_quote,
        why_from=why_from,
    )


def test_a_reason_quoted_from_the_pr_body_is_kept():
    rule = _knowledge(
        "Orders of 100 or more ship free.",
        "if order.total >= 100:",
        "marketing promised   free shipping over 100 for the 2026",  # case and spacing don't matter
        "pr_body",
    )

    assert has_stated_why(rule, SOURCES, DIFF)


@pytest.mark.parametrize(
    "why_quote",
    [
        "x has to exceed 20 here.",  # a synonym of the code
        "Because x must be greater than 20.",  # the statement again
    ],
)
def test_a_reason_that_only_restates_the_code_is_dropped(why_quote):
    sources = {**SOURCES, "pr_body": f"Validate input. {why_quote}"}
    rule = _knowledge("x must be greater than 20.", "if x > 20:", why_quote, "pr_body")

    assert not has_stated_why(rule, sources, DIFF)


def test_a_reason_not_found_in_the_source_it_names_is_dropped():
    # Real words, but from the commit messages, not the PR body.
    rule = _knowledge(
        "Totals round down.",
        "total = round_down(total)",
        "Finance reconciles to the cent, so never round up",
        "pr_body",
    )

    assert not has_stated_why(rule, SOURCES, DIFF)
    assert has_stated_why(rule.model_copy(update={"why_from": "commit"}), SOURCES, DIFF)


@pytest.mark.parametrize(
    "why_quote",
    ["finance reconciles every total to the cent", "legal asked for this in the 2025 audit"],
)
def test_a_reason_from_a_comment_in_the_diff_is_kept(why_quote):
    rule = _knowledge("Totals round down.", "total = round_down(total)", why_quote, "code_comment")

    assert has_stated_why(rule, SOURCES, DIFF)


def test_a_code_comment_quote_must_come_from_a_comment_not_the_code():
    # The line is in the diff, but it's code: nobody wrote a reason there.
    rule = _knowledge("Totals round down.", "if x:", "total = round_down(total)", "code_comment")

    assert not has_stated_why(rule, SOURCES, DIFF)


@pytest.mark.parametrize(
    ("why_quote", "why_from"),
    [
        ("", ""),  # no reason at all
        ("promised", "pr_body"),  # too short to tell where it's from
        ("Marketing promised free shipping over 100", ""),  # no source
    ],
)
def test_knowledge_without_a_usable_quote_is_dropped(why_quote, why_from):
    rule = _knowledge("Orders of 100 ship free.", "if total >= 100:", why_quote, why_from)

    assert not has_stated_why(rule, SOURCES, DIFF)


def test_code_names_count_as_the_words_they_are_made_of():
    # `maxRetries`/`MAX_RETRIES` already say "max" and "retries".
    rule = _knowledge(
        "Requests are retried.", "maxRetries = MAX_RETRIES", "max retries for requests", "pr_body"
    )

    assert not has_stated_why(rule, {"pr_body": "max retries for requests are"}, DIFF)


def test_linked_issues_are_read_from_closing_words():
    body = "Closes #12, fixes: #7 and resolves #12 again. See #99. Fix #3. Closed #4"

    assert linked_issues(body) == [12, 7, 3]


def test_the_why_section_names_each_source_and_skips_empty_ones():
    section = why_section(SOURCES)

    assert "(pr_body)" in section and "(commit)" in section
    assert "(issue)" not in section
    assert why_section({"issue": "", "reply": " "}) is None


def test_an_accepted_claims_reason_is_shown_to_the_reviewer():
    claim = AcceptedClaim(
        id="abc123",
        repo="shop",
        kind="rule",
        statement="Orders of 100 or more ship free.",
        why="Marketing promised it for the 2026 campaign.",
    )

    assert "ship free. Why: Marketing promised it" in build_accepted_section([claim])
