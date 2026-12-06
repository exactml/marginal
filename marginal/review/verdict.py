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
from marginal.review.schema import Finding, Severity

# The badge an inline finding opens with: `🟠 **High**`, or a tagged one,
# `🟣 **High** · already on the base branch` or `🔁 **Low** · on code reviewed
# before`. Comments before 0.7.0 wrote `🟠 **High** · 🟣 pre-existing` and
# `· 🔁 on code reviewed before`, and still count.
_BADGE = re.compile(
    r"^(?:🔴|🟠|🟡|⚪|🟣|🔁) \*\*(Critical|High|Medium|Low)\*\*"
    r"(?P<pre> · (?:🟣 pre-existing|already on the base branch))?"
    r"(?P<earlier> · (?:🔁 )?on code reviewed before)?"
)
_RANK = {severity: rank for rank, severity in enumerate(Severity)}
_SEVERITIES = {severity.value for severity in Severity}

# Opens the hidden line in the check run's summary that a machine reads back.
VERDICT_MARKER = "<!-- marginal:verdict"

# A finding with either tag is counted and shown but never fails the verdict:
# the bug was on the base branch, or it's minor and in code a later push
# didn't change (`review.later_push_min_severity`).
PRE_EXISTING = "pre_existing"
REVIEWED_BEFORE = "reviewed_before"
_TAGS = (PRE_EXISTING, REVIEWED_BEFORE)

# One open finding: its severity, and its tag ("" when it can block).
OpenFinding = tuple[Severity, str]

# Records the findings a reviewed run put in the summary body, which have no
# thread: a later run that skips the model reads them back from here.
_BODY_MARKER = re.compile(r"<!-- marginal:open-in-body:([a-z_:,]*) -->")


@dataclass(frozen=True)
class Verdict:
    """The open findings on a PR and what they add up to."""

    # `success`, `failure`, `skipped` (a skip the config asked for), or
    # `neutral` when `fail_on` is off.
    conclusion: str
    # The findings that can block, by severity; tagged ones by tag.
    counts: dict[Severity, int]
    tagged: dict[str, int]
    fail_on: Severity | None
    # Why this push's diff never reached the model, if it didn't.
    unreviewed: str | None = None

    def as_dict(self) -> dict[str, object]:
        return {
            "conclusion": self.conclusion,
            "open": sum(self.counts.values()) + sum(self.tagged.values()),
            **{s.value: self.counts.get(s, 0) for s in Severity},
            **{tag: self.tagged.get(tag, 0) for tag in _TAGS},
            "fail_on": self.fail_on.value if self.fail_on else None,
            "reviewed": self.unreviewed is None,
        }


def finding_tag(finding: Finding) -> str:
    """`finding`'s tag as an `OpenFinding` records it."""
    if finding.pre_existing:
        return PRE_EXISTING
    return REVIEWED_BEFORE if finding.reviewed_before else ""


def open_finding_comments(
    comments: list[dict[str, object]], threads: list[dict[str, object]]
) -> list[tuple[dict[str, object], OpenFinding]]:
    """Each marginal inline finding whose thread isn't resolved, by hand or
    by marginal's resolution reply, with its severity and tag."""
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
            tag = PRE_EXISTING if match.group("pre") else ""
            tag = tag or (REVIEWED_BEFORE if match.group("earlier") else "")
            found.append((comment, (Severity(match.group(1).lower()), tag)))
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
    record = ",".join(s.value + (f":{tag}" if tag else "") for s, tag in in_body)
    return f"{body}\n<!-- marginal:open-in-body:{record} -->"


def last_body_findings(bodies: list[str | None]) -> list[OpenFinding]:
    """The summary-body findings recorded by the last reviewed run: the one
    of `bodies` (oldest first) with the highest review count, newest on a tie,
    where that run wrote its record."""
    latest = max(reversed(bodies), key=calls_in, default=None)
    match = _BODY_MARKER.search(latest or "")
    if match is None:
        return []
    found = []
    for item in match.group(1).split(","):
        severity, _, tag = item.partition(":")
        # `pre` is how records written before the tags had names said it.
        tag = PRE_EXISTING if tag == "pre" else tag
        if severity in _SEVERITIES and tag in ("", *_TAGS):
            found.append((Severity(severity), tag))
    return found


def build_verdict(
    open_findings: list[OpenFinding],
    fail_on: Severity | None,
    *,
    unreviewed: str | None = None,
    skipped: bool = False,
) -> Verdict:
    """Sum `open_findings` up. With `fail_on`, fail on an open finding the PR
    introduced at or above it (a tagged one never fails), and on a push the
    model didn't review (`unreviewed` says why), so padding a PR or pushing
    past the review limit can't get it past the check. A push `skipped` on
    purpose (a skip label, a draft, a bot) is `skipped` instead, which passes
    a required check -- unless findings already open block it: a label skips
    the review, not what an earlier one found."""
    counts = Counter(s for s, tag in open_findings if not tag)
    if fail_on is None:
        conclusion = "neutral"
    elif any(_RANK[s] >= _RANK[fail_on] for s in counts):
        conclusion = "failure"
    elif skipped:
        conclusion = "skipped"
    elif unreviewed is not None:
        conclusion = "failure"
    else:
        conclusion = "success"
    tagged = Counter(tag for _, tag in open_findings if tag)
    return Verdict(conclusion, dict(counts), dict(tagged), fail_on, unreviewed)


def check_output(verdict: Verdict) -> dict[str, str]:
    """The check run's `output`: a title with the open counts, most serious
    first, and a summary ending with the hidden verdict line."""
    parts = [f"{verdict.counts[s]} {s.value}" for s in reversed(Severity) if verdict.counts.get(s)]
    if verdict.tagged.get(PRE_EXISTING):
        parts.append(f"{verdict.tagged[PRE_EXISTING]} pre-existing")
    if verdict.tagged.get(REVIEWED_BEFORE):
        parts.append(f"{verdict.tagged[REVIEWED_BEFORE]} on code reviewed before")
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
    names = ["conclusion", "open", *(s.value for s in Severity), *_TAGS]
    return "".join(f"{name}={data[name]}\n" for name in names)
