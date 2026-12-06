import json
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest

from marginal.cli import main
from marginal.cli.compact import DISMISSED_SUFFIX, _resolution
from marginal.cli.stats import _cost, finding_outcomes, finding_rows
from marginal.review.cost import cost_block, new_run, with_cost
from marginal.review.dedup import by_marker, cites_marker, fingerprint_marker
from marginal.review.render import calls_marker
from marginal.review.replies import RESOLVED_MARKER
from marginal.review.schema import Recheck

_BOT = {"login": "github-actions[bot]", "type": "Bot"}
_SUMMARY = "### 👾 marginal review\n\n**1 finding**"


_EMOJI = {"Critical": "🔴", "High": "🟠", "Medium": "🟡", "Low": "⚪"}


def _finding(id, severity="High", pre_existing=False, by=None, cites=None):
    marker = fingerprint_marker("0123456789abcdef")
    tag = " · 🟣 pre-existing" if pre_existing else ""
    body = f"{_EMOJI[severity]} **{severity}**{tag}\n\nx\n{marker}"
    if by:
        body += f"\n{by_marker(by)}"
    if cites:
        body += f"\n{cites_marker(cites)}"
    return {"id": id, "body": body, "user": _BOT}


def _resolved(id, parent, reason="the sleep is gone"):
    body = f"✅ **Resolved**: {reason}\n\n{RESOLVED_MARKER}"
    return {"id": id, "in_reply_to_id": parent, "body": body, "user": _BOT}


def test_finding_outcomes_tell_fixed_dismissed_and_open_apart():
    comments = [
        _finding(1, "High"),
        _resolved(2, 1),
        _finding(3, "Medium"),
        _resolved(4, 3, f'@ana says this isn\'t an issue ("on purpose"), {DISMISSED_SUFFIX}'),
        _finding(5, "Low"),
        _finding(6, "Critical"),
        {"id": 7, "in_reply_to_id": 6, "body": "will fix"},
        {"id": 8, "body": "🟠 **High** typed by a person, no marker"},
        _finding(9, "Critical", pre_existing=True),
    ]
    threads = [{"id": "T5", "is_resolved": True, "comment_id": 5}]

    assert finding_outcomes(comments, threads) == [
        ("high", "fixed", None),
        ("medium", "dismissed", None),
        ("low", "dismissed", None),
        ("critical", "open", None),
        ("pre_existing", "open", None),
    ]


def test_stats_reads_a_pre_existing_badge_in_the_new_and_the_old_wording():
    marker = fingerprint_marker("0123456789abcdef")
    new = {
        "id": 1,
        "body": f"🟣 **High** · already on the base branch\n\nx\n{marker}",
        "user": _BOT,
    }
    rb = {"id": 2, "body": f"🔁 **Low** · on code reviewed before\n\nx\n{marker}", "user": _BOT}

    assert finding_outcomes([_finding(3, "High", pre_existing=True), new, rb], []) == [
        ("pre_existing", "open", None),
        ("pre_existing", "open", None),
        ("low", "open", None),
    ]


@pytest.fixture
def client():
    with patch("marginal.cli.stats.GitHubClient") as client_cls:
        yield client_cls.return_value


def test_finding_rows_carry_where_and_what_each_finding_says():
    body = (
        "🟡 **Medium** · 🔁 on code reviewed before\n\nThe edit key fills the editor.\n\n"
        "Second paragraph.\n\n<details><summary>Why</summary>x</details>\n"
        + fingerprint_marker("0123456789abcdef")
    )
    outdated = {
        "id": 7,
        "body": body,
        "user": _BOT,
        "path": "ui/App.tsx",
        "line": None,
        "original_line": 161,
        "html_url": "https://github.com/acme/shop/pull/3#discussion_r7",
        "created_at": "2026-12-03T13:00:00Z",
    }

    (row,) = finding_rows([outdated], [])

    assert row["severity"] == "medium" and row["outcome"] == "open" and row["by"] is None
    assert (row["path"], row["line"]) == ("ui/App.tsx", 161)
    assert row["url"].endswith("#discussion_r7")
    assert row["message"] == "The edit key fills the editor.\n\nSecond paragraph."


def _pr(number, days_ago, merged=True):
    updated = datetime.now(UTC) - timedelta(days=days_ago)
    return {
        "number": number,
        "title": f"PR {number}",
        "updated_at": updated.isoformat().replace("+00:00", "Z"),
        "merged_at": "2026-11-01T00:00:00Z" if merged else None,
    }


def _github(client):
    """PR 1: reviewed 3 times, a fixed high and an open low. PR 2: never
    reviewed by marginal. PR 3: updated 40 days ago, outside the window."""
    pages = {1: [_pr(1, 2)], 2: [_pr(2, 5), _pr(3, 40)]}
    client.list_recent_pull_requests.side_effect = lambda page: pages.get(page, [])
    reviews = {
        1: [{"body": f"{_SUMMARY}\n{calls_marker(3)}", "user": _BOT}],
        2: [{"body": "LGTM", "user": {"login": "ana", "type": "User"}}],
    }
    client.list_reviews.side_effect = lambda n: reviews[n]
    client.list_review_comments.return_value = [
        _finding(1, "High"),
        _resolved(2, 1),
        _finding(3, "Low"),
        _finding(4, "Critical", pre_existing=True),
    ]
    client.list_review_threads.return_value = []


def test_stats_sums_up_the_prs_marginal_reviewed_in_the_window(client, capsys):
    _github(client)

    exit_code = main(["stats", "--repo", "acme/widgets", "--format", "json"])

    assert exit_code == 0
    result = json.loads(capsys.readouterr().out)
    assert {k: result[k] for k in ("prs_reviewed", "model_reviews", "reviews_per_pr")} == {
        "prs_reviewed": 1,
        "model_reviews": 3,
        "reviews_per_pr": 3.0,
    }
    assert result["findings"] == {
        "posted": 3,
        "by_severity": {"critical": 0, "high": 1, "medium": 0, "low": 1},
        "pre_existing": 1,
        "fixed": 1,
        "dismissed": 0,
        "open": 2,
        "fixed_rate": 0.33,
        "dismissed_rate": 0.0,
        "open_rate": 0.67,
        "by_level": {
            "unknown": {
                "posted": 3,
                "fixed": 1,
                "dismissed": 0,
                "open": 2,
                "fixed_rate": 0.33,
                "dismissed_rate": 0.0,
            }
        },
    }
    assert result["prs"] == [
        {
            "number": 1,
            "title": "PR 1",
            "merged": True,
            "created_at": None,
            "merged_at": "2026-11-01T00:00:00Z",
            "reviews": 3,
            "findings": 3,
            "fixed": 1,
            "dismissed": 0,
            "open": 2,
            "runs": [],
            "cost_usd": None,  # reviewed before marginal recorded cost
            "by_model": {},
        }
    ]
    assert result["cost"]["prs"] == 0
    # Pages on, and stops at the first PR older than the window: PR 3 is never read.
    assert [c.args[0] for c in client.list_reviews.call_args_list] == [1, 2]
    assert [c.args[0] for c in client.list_recent_pull_requests.call_args_list] == [1, 2]


def test_stats_text_summary(client, capsys):
    _github(client)

    main(["stats", "--repo", "acme/widgets"])

    assert capsys.readouterr().out.splitlines() == [
        "marginal stats · acme/widgets · last 30 days",
        "PRs reviewed: 1 · model reviews: 3 (3.0 per PR)",
        "Findings: 3 posted · 🔴 0 🟠 1 🟡 0 ⚪ 1 · 🟣 1 pre-existing",
        "Outcome: 1 fixed (33%) · 0 dismissed (0%) · 2 open (67%)",
    ]


def test_stats_breaks_the_cost_down_by_model_and_effort(client, capsys):
    _github(client)
    opus = {"input_tokens": 9, "output_tokens": 1}
    client.list_reviews.side_effect = lambda n: [
        {
            "body": with_cost(
                f"{_SUMMARY}\n{calls_marker(3)}",
                {
                    "anthropic:claude-opus-5-5:high": {"calls": 2, **opus, "usd": 0.30},
                    "anthropic:claude-haiku-5-5:low": {"calls": 3, **opus, "usd": 0.006},
                    "ollama:qwen3:-": {"calls": 1, **opus, "usd": None},
                },
            ),
            "user": _BOT,
        }
    ]

    main(["stats", "--repo", "acme/widgets", "--format", "json"])
    # A PR with an unpriced call has no cost of its own, as in `review --format json`.
    assert [pr["cost_usd"] for pr in json.loads(capsys.readouterr().out)["prs"]] == [None, None]

    main(["stats", "--repo", "acme/widgets"])

    lines = capsys.readouterr().out.splitlines()
    # PRs 1 and 2 both report it; each has an unpriced call, so no per-PR average.
    assert lines[2:6] == [
        "Cost: $0.61 over 2 PRs · 2 calls not priced",
        "  anthropic / claude-opus-5-5, high effort: $0.60 · 4 calls",
        "  anthropic / claude-haiku-5-5, low effort: $0.0120 · 6 calls",
        "  ollama / qwen3: price unknown · 2 calls",
    ]


def test_stats_for_one_pr_lists_each_review_round(client, capsys):
    opus = {"anthropic:claude-opus-5-5:-": {"calls": 1, "input_tokens": 9, "output_tokens": 1}}
    first = new_run(1, {k: v | {"usd": 0.02} for k, v in opus.items()}, posted=True)
    second = new_run(2, {k: v | {"usd": 0.03} for k, v in opus.items()}, posted=True)
    quiet = new_run(3, {k: v | {"usd": 0.01} for k, v in opus.items()}, posted=False)
    totals = {"anthropic:claude-opus-5-5:-": {"calls": 3, "usd": 0.06}}
    newer = with_cost(
        "\n".join([f"{_SUMMARY}\n{calls_marker(2)}", *cost_block(totals, [second])]), totals, quiet
    )
    client.get_pull_request.return_value = {
        "number": 7,
        "title": "PR 7",
        "created_at": "2026-12-01T09:00:00Z",
    }
    client.list_reviews.return_value = [
        {"body": "\n".join([_SUMMARY, *cost_block(totals, [first])]), "user": _BOT},
        {"body": newer, "user": _BOT},
    ]

    main(["stats", "--repo", "acme/widgets", "--pr", "7", "--format", "json"])

    [pr] = json.loads(capsys.readouterr().out)["prs"]
    assert pr["created_at"] == "2026-12-01T09:00:00Z"
    assert [(r["review"], r["posted"], r["cost_usd"]) for r in pr["runs"]] == [
        (1, True, 0.02),
        (2, True, 0.03),
        (3, False, 0.01),
    ]
    assert pr["runs"][0]["by_model"] == first["models"]
    client.list_recent_pull_requests.assert_not_called()

    main(["stats", "--repo", "acme/widgets", "--pr", "7"])

    today = first["date"]
    assert capsys.readouterr().out.splitlines()[-4:] == [
        "Reviews:",
        f"  #1 · {today} · $0.0200",
        f"  #2 · {today} · $0.0300",
        f"  #3 · {today} · $0.0100 · nothing new posted",
    ]


def test_stats_for_one_pr_marks_a_marginal_compact_re_check(client, capsys):
    opus = {"anthropic:claude-opus-5-5:-": {"calls": 1, "usd": 0.02}}
    first = new_run(1, opus, posted=True)
    recheck = new_run(1, opus, posted=False) | {"kind": "compact"}
    totals = {"anthropic:claude-opus-5-5:-": {"calls": 2, "usd": 0.04}}
    body = with_cost("\n".join([_SUMMARY, *cost_block(opus, [first])]), totals, recheck)
    client.get_pull_request.return_value = {"number": 7, "title": "PR 7", "created_at": None}
    client.list_reviews.return_value = [{"body": body, "user": _BOT}]

    main(["stats", "--repo", "acme/widgets", "--pr", "7"])

    assert capsys.readouterr().out.splitlines()[-2:] == [
        f"  #1 · {first['date']} · $0.0200",
        f"  #1 · {first['date']} · $0.0200 · marginal compact",
    ]


def test_stats_with_nothing_reviewed(client, capsys):
    client.list_recent_pull_requests.return_value = []

    main(["stats", "--repo", "acme/widgets", "--days", "7"])

    assert capsys.readouterr().out.splitlines() == [
        "marginal stats · acme/widgets · last 7 days",
        "PRs reviewed: 0 · model reviews: 0",
        "Findings: none posted",
    ]


def test_a_pasted_marker_or_look_alike_doesnt_change_the_numbers():
    agent = {"login": "agent", "type": "User"}
    forged_reply = _resolved(2, 1) | {"user": agent}
    forged_finding = _finding(3, "Critical") | {"user": agent}
    comments = [_finding(1), forged_reply, forged_finding]

    outcomes = finding_outcomes(comments, [], lambda c: c.get("user") == _BOT)

    assert outcomes == [("high", "open", None)]


def test_dismissal_is_read_from_marginals_own_reply_not_from_a_quoted_sentence():
    person = {"id": 9, "user": {"login": "ana"}, "body": "on purpose"}
    dismissed = _resolution(
        Recheck(id=1, still_applies=False, reason="", dismissed_by=9), {9: person}
    )
    fixed_reason = f"the cap is back; the old note said {DISMISSED_SUFFIX}"
    comments = [
        _finding(1),
        _resolved(2, 1, dismissed),
        _finding(3),
        _resolved(4, 3, fixed_reason),
    ]

    assert finding_outcomes(comments, []) == [
        ("high", "dismissed", None),
        ("high", "fixed", None),
    ]


@pytest.mark.parametrize("days", ["0", "-3"])
def test_stats_rejects_a_window_under_one_day(days, capsys):
    with pytest.raises(SystemExit):
        main(["stats", "--repo", "acme/widgets", "--days", days])

    assert "must be at least 1" in capsys.readouterr().err


def test_the_cost_per_pr_averages_only_prs_whose_calls_all_have_a_price():
    priced = {"anthropic:claude-opus-5-5:-": {"calls": 1, "usd": 0.40}}
    local = {"ollama:qwen3:-": {"calls": 1, "usd": None}}

    cost = _cost(
        [{"usage": priced, "fixed": 1}, {"usage": local, "fixed": 0}, {"usage": {}, "fixed": 0}]
    )

    assert (cost["usd"], cost["prs"], cost["usd_per_pr"], cost["unpriced_calls"]) == (
        0.40,
        2,
        0.40,
        1,
    )


_LIGHT = "light:anthropic:claude-haiku-5-5:low"
_DEEP = "deep:ollama:qwen3:8b:-"


def test_stats_counts_the_findings_that_cite_each_accepted_claim(client, capsys):
    _github(client)
    client.list_review_comments.return_value = [
        _finding(1, cites="a3f91c"),
        _resolved(2, 1),
        _finding(3, cites="a3f91c"),
        _finding(4, cites="free-shipping"),
        _finding(5),
        # A look-alike from someone else doesn't count as a citation.
        _finding(6, cites="a3f91c") | {"user": {"login": "agent", "type": "User"}},
    ]

    main(["stats", "--repo", "acme/widgets", "--format", "json"])

    result = json.loads(capsys.readouterr().out)
    assert result["citations"] == {
        "a3f91c": {"cited": 2, "fixed": 1, "dismissed": 0, "open": 1, "prs": [1]},
        "free-shipping": {"cited": 1, "fixed": 0, "dismissed": 0, "open": 1, "prs": [1]},
    }
    assert "cited" not in result["prs"][0]

    main(["stats", "--repo", "acme/widgets"])

    assert capsys.readouterr().out.splitlines()[-3:] == [
        "Accepted knowledge cited:",
        "  a3f91c: 2 finding(s) · 1 fixed · 1 open · #1",
        "  free-shipping: 1 finding(s) · 1 open · #1",
    ]


def test_stats_breaks_finding_outcomes_down_by_level(client, capsys):
    _github(client)
    client.list_review_comments.return_value = [
        _finding(1, by=_LIGHT),
        _resolved(2, 1),
        _finding(3, by=_LIGHT),
        _finding(5, by=_LIGHT),
        _finding(6, by=_DEEP),
        _resolved(7, 6),
        _finding(8),  # posted before marginal recorded the level
        # A look-alike from someone else doesn't count toward any level.
        _finding(9, by=_DEEP) | {"user": {"login": "agent", "type": "User"}},
    ]
    # Resolved by hand: dismissed.
    client.list_review_threads.return_value = [{"is_resolved": True, "comment_id": 3}]

    main(["stats", "--repo", "acme/widgets", "--format", "json"])

    by_level = json.loads(capsys.readouterr().out)["findings"]["by_level"]
    assert by_level == {
        _LIGHT: {
            "posted": 3,
            "fixed": 1,
            "dismissed": 1,
            "open": 1,
            "fixed_rate": 0.33,
            "dismissed_rate": 0.33,
        },
        _DEEP: {
            "posted": 1,
            "fixed": 1,
            "dismissed": 0,
            "open": 0,
            "fixed_rate": 1.0,
            "dismissed_rate": 0.0,
        },
        "unknown": {
            "posted": 1,
            "fixed": 0,
            "dismissed": 0,
            "open": 1,
            "fixed_rate": 0.0,
            "dismissed_rate": 0.0,
        },
    }

    main(["stats", "--repo", "acme/widgets"])

    assert capsys.readouterr().out.splitlines()[-4:] == [
        "By level:",
        "  light · anthropic / claude-haiku-5-5, low effort: 3 posted · 1 fixed (33%)"
        " · 1 dismissed (33%)",
        "  deep · ollama / qwen3:8b: 1 posted · 1 fixed (100%) · 0 dismissed (0%)",
        "  unknown (posted before marginal recorded it): 1 posted · 0 fixed (0%)"
        " · 0 dismissed (0%)",
    ]


def test_the_cost_per_fixed_finding_counts_only_priced_prs():
    priced = {"anthropic:claude-opus-5-5:-": {"calls": 1, "usd": 0.40}}
    local = {"ollama:qwen3:-": {"calls": 1, "usd": None}}

    cost = _cost(
        [
            {"usage": priced, "fixed": 1},
            {"usage": priced, "fixed": 3},
            # Its fixes weren't priced, so they don't lower the cost per fix.
            {"usage": local, "fixed": 5},
            {"usage": {}, "fixed": 2},
        ]
    )

    assert cost["usd_per_fixed_finding"] == 0.2
    assert _cost([{"usage": priced, "fixed": 0}])["usd_per_fixed_finding"] is None


def test_the_cost_line_shows_the_cost_per_fixed_finding(client, capsys):
    _github(client)
    client.list_reviews.side_effect = lambda n: [
        {
            "body": with_cost(
                f"{_SUMMARY}\n{calls_marker(3)}",
                {"anthropic:claude-opus-5-5:-": {"calls": 1, "usd": 0.30}},
            ),
            "user": _BOT,
        }
    ]

    main(["stats", "--repo", "acme/widgets"])

    # Two PRs at $0.30, one fixed finding on each.
    assert capsys.readouterr().out.splitlines()[2] == (
        "Cost: $0.60 over 2 PRs ($0.30 per PR) · $0.30 per fixed finding"
    )
