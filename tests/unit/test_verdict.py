import json

from marginal.review import Severity
from marginal.review.replies import RESOLVED_MARKER
from marginal.review.verdict import (
    VERDICT_MARKER,
    build_verdict,
    check_output,
    open_thread_findings,
    step_outputs,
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
        (Severity.HIGH, False),
        (Severity.CRITICAL, True),
    ]


def test_verdict_fails_at_or_above_fail_on_and_passes_below_it():
    assert build_verdict([(Severity.HIGH, False)], Severity.HIGH, reviewed=True).conclusion == (
        "failure"
    )
    assert build_verdict([(Severity.MEDIUM, False)], Severity.HIGH, reviewed=True).conclusion == (
        "success"
    )


def test_a_pre_existing_finding_never_fails_the_verdict():
    verdict = build_verdict([(Severity.CRITICAL, True)], Severity.LOW, reviewed=True)

    assert verdict.conclusion == "success"
    assert verdict.as_dict()["open"] == 1
    assert verdict.as_dict()["pre_existing"] == 1


def test_verdict_is_neutral_without_fail_on_or_without_a_review():
    open_high = [(Severity.HIGH, False)]

    assert build_verdict(open_high, None, reviewed=True).conclusion == "neutral"
    assert build_verdict(open_high, Severity.LOW, reviewed=False).conclusion == "neutral"


def test_check_output_lists_open_counts_most_serious_first_with_a_hidden_verdict():
    verdict = build_verdict(
        [(Severity.LOW, False), (Severity.HIGH, False), (Severity.HIGH, True)],
        Severity.HIGH,
        reviewed=True,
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
        "fail_on": "high",
    }


def test_check_output_with_nothing_open():
    output = check_output(build_verdict([], None, reviewed=True))

    assert output["title"] == "No open findings"


def test_step_outputs_are_name_value_lines():
    verdict = build_verdict([(Severity.HIGH, False)], Severity.HIGH, reviewed=True)

    assert step_outputs(verdict) == (
        "conclusion=failure\nopen=1\nlow=0\nmedium=0\nhigh=1\ncritical=0\npre_existing=0\n"
    )
