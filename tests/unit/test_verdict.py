import json

from marginal.review import Severity
from marginal.review.replies import RESOLVED_MARKER
from marginal.review.verdict import (
    VERDICT_MARKER,
    build_verdict,
    check_output,
    last_body_findings,
    open_thread_findings,
    step_outputs,
    with_body_marker,
)

_FP = "<!-- marginal:finding:0123456789abcdef -->"


def _comment(id, body, reply_to=None):
    return {"id": id, "body": body, "in_reply_to_id": reply_to}


def test_open_thread_findings_skips_resolved_threads_replies_and_other_comments():
    comments = [
        _comment(1, f"🟠 **High**\n\nBlocks the loop.\n{_FP}"),
        _comment(2, f"🔴 **Critical** · 🟣 pre-existing\n\nOld bug.\n{_FP}"),
        _comment(3, f"🟡 **Medium**\n\nResolved by hand.\n{_FP}"),
        _comment(4, f"⚪ **Low**\n\nResolved by marginal.\n{_FP}"),
        _comment(5, f"✅ **Resolved**: fixed\n\n{RESOLVED_MARKER}", reply_to=4),
        _comment(6, "🟠 **High** written by a person, no marker"),
        _comment(7, "thanks, will fix", reply_to=1),
    ]
    threads = [{"id": "T3", "is_resolved": True, "comment_id": 3}]

    assert open_thread_findings(comments, threads) == [
        (Severity.HIGH, ""),
        (Severity.CRITICAL, "pre_existing"),
    ]


def test_verdict_fails_at_or_above_fail_on_and_passes_below_it():
    assert build_verdict([(Severity.HIGH, "")], Severity.HIGH).conclusion == ("failure")
    assert build_verdict([(Severity.MEDIUM, "")], Severity.HIGH).conclusion == ("success")


def test_a_pre_existing_finding_never_fails_the_verdict():
    verdict = build_verdict([(Severity.CRITICAL, "pre_existing")], Severity.LOW)

    assert verdict.conclusion == "success"
    assert verdict.as_dict()["open"] == 1
    assert verdict.as_dict()["pre_existing"] == 1


def test_verdict_is_neutral_without_fail_on():
    assert build_verdict([(Severity.HIGH, "")], None).conclusion == "neutral"


def test_a_push_the_model_didnt_review_fails_under_fail_on():
    verdict = build_verdict([], Severity.HIGH, unreviewed="over review.max_prompt_tokens")

    assert verdict.conclusion == "failure"
    assert check_output(verdict)["title"] == (
        "Not reviewed: over review.max_prompt_tokens · No open findings"
    )
    assert build_verdict([], None, unreviewed="a draft").conclusion == "neutral"


def test_a_skip_the_config_asked_for_is_skipped_unless_open_findings_block_it():
    skipped = build_verdict([], Severity.HIGH, unreviewed="a label", skipped=True)

    assert skipped.conclusion == "skipped"
    assert skipped.as_dict()["reviewed"] is False
    assert (
        build_verdict(
            [(Severity.LOW, "")], Severity.HIGH, unreviewed="a label", skipped=True
        ).conclusion
        == "skipped"
    )
    # A label skips the review, not what an earlier review found.
    assert (
        build_verdict(
            [(Severity.HIGH, "")], Severity.HIGH, unreviewed="a label", skipped=True
        ).conclusion
        == "failure"
    )


def test_check_output_lists_open_counts_most_serious_first_with_a_hidden_verdict():
    verdict = build_verdict(
        [(Severity.LOW, ""), (Severity.HIGH, ""), (Severity.HIGH, "pre_existing")], Severity.HIGH
    )

    output = check_output(verdict)

    assert output["title"] == "Open findings: 1 high, 1 low, 1 pre-existing"
    hidden = output["summary"].split(VERDICT_MARKER, 1)[1].removesuffix(" -->")
    assert json.loads(hidden) == {
        "conclusion": "failure",
        "open": 3,
        "critical": 0,
        "high": 1,
        "medium": 0,
        "low": 1,
        "pre_existing": 1,
        "reviewed_before": 0,
        "fail_on": "high",
        "reviewed": True,
    }


def test_check_output_with_nothing_open():
    output = check_output(build_verdict([], None))

    assert output["title"] == "No open findings"


def test_step_outputs_are_name_value_lines():
    verdict = build_verdict([(Severity.HIGH, "")], Severity.HIGH)

    assert step_outputs(verdict) == (
        "conclusion=failure\nopen=1\nlow=0\nmedium=0\nhigh=1\ncritical=0\npre_existing=0\n"
        "reviewed_before=0\n"
    )


def test_summary_body_findings_round_trip_through_the_marker():
    in_body = [(Severity.HIGH, ""), (Severity.LOW, "pre_existing")]
    summary = "### 👾 marginal review\n<!-- marginal:calls:2 -->"
    marked = with_body_marker(with_body_marker(summary, [(Severity.MEDIUM, "")]), in_body)

    assert marked.count("marginal:open-in-body") == 1
    assert last_body_findings([marked]) == in_body
    assert last_body_findings([with_body_marker(marked, [])]) == []
    assert with_body_marker("no findings in the body", []) == "no findings in the body"
    assert last_body_findings([]) == []


def test_body_findings_come_from_the_last_reviewed_summary_not_the_newest():
    """The record is written to the summary that got the latest review count,
    which isn't the newest one when a newer summary couldn't be edited."""
    recorded = with_body_marker(
        "### 👾 marginal review\n<!-- marginal:calls:3 -->", [(Severity.HIGH, "")]
    )
    newer = "### 👾 marginal review\n<!-- marginal:calls:2 -->"

    assert last_body_findings([recorded, newer]) == [(Severity.HIGH, "")]


def test_a_finding_on_code_reviewed_before_is_counted_but_never_fails():
    verdict = build_verdict(
        [(Severity.MEDIUM, "reviewed_before"), (Severity.LOW, "")], Severity.MEDIUM
    )

    assert verdict.conclusion == "success"
    assert verdict.as_dict()["reviewed_before"] == 1
    assert verdict.as_dict()["open"] == 2
    assert check_output(verdict)["title"] == "Open findings: 1 low, 1 on code reviewed before"


def test_the_reviewed_before_tag_is_read_from_the_badge_and_the_body_record():
    marker = "<!-- marginal:finding:0123456789abcdef -->"
    body = f"🟡 **Medium** · 🔁 on code reviewed before\n\nx\n{marker}"
    summary = with_body_marker(
        "### 👾 marginal review\n<!-- marginal:calls:2 -->", [(Severity.LOW, "reviewed_before")]
    )

    assert open_thread_findings([{"id": 1, "body": body}], []) == [
        (Severity.MEDIUM, "reviewed_before")
    ]
    assert last_body_findings([summary]) == [(Severity.LOW, "reviewed_before")]
    # A record written before tags had names.
    old = "x\n<!-- marginal:calls:1 -->\n<!-- marginal:open-in-body:high:pre -->"
    assert last_body_findings([old]) == [(Severity.HIGH, "pre_existing")]


def test_tagged_badges_are_read_in_both_the_new_and_the_old_wording():
    old_pre = f"🔴 **Critical** · 🟣 pre-existing\n\nx\n{_FP}"
    new_pre = f"🟣 **Critical** · already on the base branch\n\nx\n{_FP}"
    old_earlier = f"🟡 **Medium** · 🔁 on code reviewed before\n\nx\n{_FP}"
    new_earlier = f"🔁 **Medium** · on code reviewed before\n\nx\n{_FP}"
    comments = [
        _comment(i, body) for i, body in enumerate([old_pre, new_pre, old_earlier, new_earlier])
    ]

    assert open_thread_findings(comments, []) == [
        (Severity.CRITICAL, "pre_existing"),
        (Severity.CRITICAL, "pre_existing"),
        (Severity.MEDIUM, "reviewed_before"),
        (Severity.MEDIUM, "reviewed_before"),
    ]
    # Neither tag blocks, in either wording.
    found = open_thread_findings(comments, [])
    assert build_verdict(found, Severity.LOW).conclusion == "success"
