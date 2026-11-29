"""What is still open on a PR, as one machine-readable verdict -- no model call.

Read from marginal's own review threads after a run, so it answers "is
anything left?" rather than "what did this push add?".
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass

from marginal.review.render import calls_in
from marginal.review.replies import RESOLVED_MARKER, is_marginal_comment
from marginal.review.schema import Severity

# The badge an inline finding opens with: `🟠 **High**`, optionally
# followed by `· 🟣 pre-existing`.
_BADGE = re.compile(
    r"^(?:🔴|🟠|🟡|⚪) \*\*(Critical|High|Medium|Low)\*\*(?P<pre> · 🟣 pre-existing)?"
)
_RANK = {severity: rank for rank, severity in enumerate(Severity)}
_SEVERITIES = {severity.value for severity in Severity}

# Opens the hidden line in the check run's summary that a machine reads back.
VERDICT_MARKER = "<!-- marginal:verdict"

# One open finding: its severity, and whether it's pre-existing.
OpenFinding = tuple[Severity, bool]

# Records the findings a reviewed run put in the summary body, which have no
# thread: a later run that skips the model reads them back from here.
_BODY_MARKER = re.compile(r"<!-- marginal:open-in-body:([a-z:,]*) -->")


@dataclass(frozen=True)
class Verdict:
    """The open findings on a PR and what they add up to."""

    # `success`, `failure`, or `neutral` when `fail_on` is off.
    conclusion: str
    counts: dict[Severity, int]
    pre_existing: int
    fail_on: Severity | None
    # Why this push's diff never reached the model, if it didn't.
    unreviewed: str | None = None

    def as_dict(self) -> dict[str, object]:
        return {
            "conclusion": self.conclusion,
            "open": sum(self.counts.values()) + self.pre_existing,
            **{s.value: self.counts.get(s, 0) for s in Severity},
            "pre_existing": self.pre_existing,
            "fail_on": self.fail_on.value if self.fail_on else None,
            "reviewed": self.unreviewed is None,
        }


def open_finding_comments(
    comments: list[dict[str, object]], threads: list[dict[str, object]]
) -> list[tuple[dict[str, object], OpenFinding]]:
    """Each marginal inline finding whose thread isn't resolved, by hand or
    by marginal's resolution reply, with its severity and pre-existing tag."""
    resolved = {t["comment_id"] for t in threads if t["is_resolved"]}
    resolved |= {
        c.get("in_reply_to_id") for c in comments if RESOLVED_MARKER in str(c.get("body") or "")
    }
    found = []
    for comment in comments:
        body = str(comment.get("body") or "")
        if comment.get("in_reply_to_id") or comment["id"] in resolved:
            continue
        match = _BADGE.match(body)
        if match and is_marginal_comment(body):
            found.append((comment, (Severity(match.group(1).lower()), bool(match.group("pre")))))
    return found


def open_thread_findings(
    comments: list[dict[str, object]], threads: list[dict[str, object]]
) -> list[OpenFinding]:
    return [finding for _, finding in open_finding_comments(comments, threads)]


def with_body_marker(body: str, in_body: list[OpenFinding]) -> str:
    """`body` recording `in_body` as its open summary-body findings, and
    recording none when `in_body` is empty."""
    if not in_body and not _BODY_MARKER.search(body):
        return body
    body = _BODY_MARKER.sub("", body).rstrip()
    if not in_body:
        return body
    record = ",".join(s.value + (":pre" if pre else "") for s, pre in in_body)
    return f"{body}\n<!-- marginal:open-in-body:{record} -->"


def last_body_findings(bodies: list[str | None]) -> list[OpenFinding]:
    """The summary-body findings recorded by the last reviewed run: the one
    of `bodies` (oldest first) with the highest review count, newest on a tie,
    where that run wrote its record."""
    latest = max(reversed(bodies), key=calls_in, default=None)
    match = _BODY_MARKER.search(latest or "")
    if match is None:
        return []
    return [
        (Severity(item.removesuffix(":pre")), item.endswith(":pre"))
        for item in match.group(1).split(",")
        if item.removesuffix(":pre") in _SEVERITIES
    ]


def build_verdict(
    open_findings: list[OpenFinding], fail_on: Severity | None, *, unreviewed: str | None = None
) -> Verdict:
    """Sum `open_findings` up. With `fail_on`, fail on an open finding the PR
    introduced at or above it (a pre-existing one never fails), and on a push
    the model didn't review (`unreviewed` says why), so padding a PR, pushing
    past the review limit or adding a skip label can't get it past the check."""
    counts = Counter(s for s, pre in open_findings if not pre)
    if fail_on is None:
        conclusion = "neutral"
    elif unreviewed is not None or any(_RANK[s] >= _RANK[fail_on] for s in counts):
        conclusion = "failure"
    else:
        conclusion = "success"
    pre_existing = sum(pre for _, pre in open_findings)
    return Verdict(conclusion, dict(counts), pre_existing, fail_on, unreviewed)


def check_output(verdict: Verdict) -> dict[str, str]:
    """The check run's `output`: a title with the open counts, most serious
    first, and a summary ending with the hidden verdict line."""
    parts = [f"{verdict.counts[s]} {s.value}" for s in reversed(Severity) if verdict.counts.get(s)]
    if verdict.pre_existing:
        parts.append(f"{verdict.pre_existing} pre-existing")
    if verdict.fail_on:
        summary = (
            f"Fails on an open finding at or above `{verdict.fail_on.value}` (`review.fail_on`)."
        )
    else:
        summary = "Informational: set `review.fail_on` to fail this check on open findings."
    data = json.dumps(verdict.as_dict(), sort_keys=True)
    title = "Open findings: " + ", ".join(parts) if parts else "No open findings"
    if verdict.unreviewed is not None:
        title = f"Not reviewed: {verdict.unreviewed} · {title}"
    return {
        "title": title,
        "summary": f"{summary}\n\n{VERDICT_MARKER} {data} -->",
    }


def step_outputs(verdict: Verdict) -> str:
    """`name=value` lines for `$GITHUB_OUTPUT`."""
    data = verdict.as_dict()
    names = ["conclusion", "open", *(s.value for s in Severity), "pre_existing"]
    return "".join(f"{name}={data[name]}\n" for name in names)
