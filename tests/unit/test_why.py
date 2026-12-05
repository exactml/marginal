import pytest
from pydantic import ValidationError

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

    assert has_stated_why(rule, SOURCES)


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

    assert not has_stated_why(rule, sources)


def test_a_reason_not_found_in_the_source_it_names_is_dropped():
    # Real words, but from the commit messages, not the PR body.
    rule = _knowledge(
        "Totals round down.",
        "total = round_down(total)",
        "Finance reconciles to the cent, so never round up",
        "pr_body",
    )

    assert not has_stated_why(rule, SOURCES)
    assert has_stated_why(rule.model_copy(update={"why_from": "commit"}), SOURCES)


def test_a_code_comment_is_not_a_source():
    # Anyone reading the code already sees its comments.
    with pytest.raises(ValidationError):
        _knowledge("Totals round down.", "x", "legal asked for it in the audit", "code_comment")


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

    assert not has_stated_why(rule, SOURCES)


def test_code_names_count_as_the_words_they_are_made_of():
    # `maxRetries`/`MAX_RETRIES` already say "max" and "retries".
    rule = _knowledge(
        "Requests are retried.", "maxRetries = MAX_RETRIES", "max retries for requests", "pr_body"
    )

    assert not has_stated_why(rule, {"pr_body": "max retries for requests are"})


def test_linked_issues_are_read_from_closing_words():
    body = "Closes #12, fixes: #7 and resolves #12 again. See #99. Fix #3. Closed #4"

    assert linked_issues(body) == [12, 7, 3]


def test_the_why_section_names_each_source_and_skips_empty_ones():
    section = why_section(SOURCES)

    assert "(pr_body)" in section and "(commit)" in section
    assert "(issue)" not in section
    assert why_section({"issue": "", "reply": " "}) is None


def test_the_why_section_is_capped_and_every_source_keeps_its_share():
    long = {"pr_body": "a" * 10_000, "commit": "b" * 10_000}
    section = why_section({**long, "issue": "#12 the auditors asked for hourly rotation"})

    assert len(section) < 6_500
    assert "(commit)" in section and "the auditors asked for hourly rotation" in section


def test_replies_are_checked_but_not_repeated_in_the_section():
    # The prompt's replies section already shows them.
    assert why_section({"reply": "we chose this for the auditors"}) is None


def test_a_quote_that_only_describes_the_change_or_repeats_the_statement_is_dropped():
    # The prompt keeps the reason out of the statement, so one in both adds nothing.
    rule = _knowledge(
        "Customer orders of 100 get free delivery.",
        "FREE_SHIPPING_MIN = 100",
        "Customer orders totaling 100 get free delivery",
        "pr_body",
    )

    sources = {"pr_body": "Customer orders totaling 100 get free delivery"}
    assert not has_stated_why(rule, sources)


def test_an_accepted_claims_reason_is_shown_to_the_reviewer():
    claim = AcceptedClaim(
        id="abc123",
        repo="shop",
        kind="rule",
        statement="Orders of 100 or more ship free.",
        why="Marketing promised it for the 2026 campaign.",
    )

    assert "ship free. Why: Marketing promised it" in build_accepted_section([claim])
