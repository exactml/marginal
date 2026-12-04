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
DIFF = "@@ -1 +1,2 @@\n+# finance reconciles to the cent\n+total = round_down(total)"


def _knowledge(statement, quote, why, why_quote, why_from):
    return Knowledge(
        kind="rule",
        statement=statement,
        about="shop/pricing.py",
        evidence=Evidence(file="shop/pricing.py", line=2, quote=quote),
        why=why,
        why_quote=why_quote,
        why_from=why_from,
    )


def test_a_reason_quoted_from_the_pr_body_is_kept():
    rule = _knowledge(
        "Orders of 100 or more ship free.",
        "if order.total >= 100:",
        "Marketing promised it for the 2026 campaign.",
        "marketing promised   free shipping over 100",  # case and spacing don't matter
        "pr_body",
    )

    assert has_stated_why(rule, SOURCES, DIFF)


@pytest.mark.parametrize(
    "why",
    [
        "x has to exceed 20.",  # a synonym of the code
        "Because x must be greater than 20.",  # the statement again
    ],
)
def test_a_reason_that_only_restates_the_code_is_dropped(why):
    sources = {**SOURCES, "pr_body": f"Validate input. {why}"}
    rule = _knowledge("x must be greater than 20.", "if x > 20:", why, why, "pr_body")

    assert not has_stated_why(rule, sources, DIFF)


def test_a_reason_not_found_in_the_source_it_names_is_dropped():
    # Real words, but from the commit messages, not the PR body.
    rule = _knowledge(
        "Totals round down.",
        "total = round_down(total)",
        "Finance reconciles to the cent.",
        "Finance reconciles to the cent",
        "pr_body",
    )

    assert not has_stated_why(rule, SOURCES, DIFF)
    assert has_stated_why(rule.model_copy(update={"why_from": "commit"}), SOURCES, DIFF)


def test_a_reason_from_a_comment_in_the_diff_is_kept():
    rule = _knowledge(
        "Totals round down.",
        "total = round_down(total)",
        "Finance reconciles every total to the cent.",
        "finance reconciles to the cent",
        "code_comment",
    )

    assert has_stated_why(rule, SOURCES, DIFF)


@pytest.mark.parametrize(
    ("why", "why_quote", "why_from"),
    [
        ("", "", ""),  # no reason at all
        ("Marketing promised it for 2026.", "promised", "pr_body"),  # quote too short to tell
        ("Marketing promised it for 2026.", "Marketing promised free shipping", ""),  # no source
    ],
)
def test_knowledge_without_a_usable_quote_is_dropped(why, why_quote, why_from):
    rule = _knowledge("Orders of 100 ship free.", "if total >= 100:", why, why_quote, why_from)

    assert not has_stated_why(rule, SOURCES, DIFF)


def test_code_names_count_as_the_words_they_are_made_of():
    # `maxRetries`/`MAX_RETRIES` already say "max" and "retries".
    rule = _knowledge(
        "Requests are retried.",
        "maxRetries = MAX_RETRIES",
        "Max retries for requests.",
        "max retries for requests are",
        "pr_body",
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
