"""What is still open on a PR, as one machine-readable verdict -- no model call.

Read from marginal's own review threads after a run, so it answers "is
anything left?" rather than "what did this push add?".
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass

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

    # `success`, `failure`, or `neutral` when `fail_on` is off or nothing was reviewed.
    conclusion: str
    counts: dict[Severity, int]
    pre_existing: int
    fail_on: Severity | None

    def as_dict(self) -> dict[str, object]:
        return {
            "conclusion": self.conclusion,
            "open": sum(self.counts.values()) + self.pre_existing,
            **{s.value: self.counts.get(s, 0) for s in Severity},
            "pre_existing": self.pre_existing,
            "fail_on": self.fail_on.value if self.fail_on else None,
        }


def open_thread_findings(
    comments: list[dict[str, object]], threads: list[dict[str, object]]
) -> list[OpenFinding]:
    """Each marginal inline finding whose thread isn't resolved, by hand or
    by marginal's resolution reply."""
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
            found.append((Severity(match.group(1).lower()), bool(match.group("pre"))))
    return found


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
    """The summary-body findings the newest of `bodies` (oldest first)
    records; an older one's record is out of date."""
    match = _BODY_MARKER.search((bodies or [None])[-1] or "")
    if match is None:
        return []
    return [
        (Severity(item.removesuffix(":pre")), item.endswith(":pre"))
        for item in match.group(1).split(",")
        if item.removesuffix(":pre") in _SEVERITIES
    ]


def build_verdict(
    open_findings: list[OpenFinding], fail_on: Severity | None, *, reviewed: bool
) -> Verdict:
    """Sum `open_findings` up. With `fail_on`, fail on an open finding the PR
    introduced at or above it; a pre-existing one never fails."""
    counts = Counter(s for s, pre in open_findings if not pre)
    if fail_on is None or not reviewed:
        conclusion = "neutral"
    elif any(_RANK[s] >= _RANK[fail_on] for s in counts):
        conclusion = "failure"
    else:
        conclusion = "success"
    return Verdict(conclusion, dict(counts), sum(pre for _, pre in open_findings), fail_on)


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
    return {
        "title": "Open findings: " + ", ".join(parts) if parts else "No open findings",
        "summary": f"{summary}\n\n{VERDICT_MARKER} {data} -->",
    }


def step_outputs(verdict: Verdict) -> str:
    """`name=value` lines for `$GITHUB_OUTPUT`."""
    data = verdict.as_dict()
    names = ["conclusion", "open", *(s.value for s in Severity), "pre_existing"]
    return "".join(f"{name}={data[name]}\n" for name in names)
