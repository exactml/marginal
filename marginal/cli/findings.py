"""List the findings marginal still has open on a PR: `marginal findings`.

The input a coding agent needs to fix or answer them, read-only and with no
model call.
"""

from __future__ import annotations

import json
import re
import sys

from marginal.cli.propose import trusted_author
from marginal.config.schema import PermissionsConfig
from marginal.github.client import GitHubClient
from marginal.github.errors import GitHubError
from marginal.review.render import SEVERITY_EMOJI, is_review_summary
from marginal.review.schema import Severity
from marginal.review.verdict import (
    PRE_EXISTING,
    REVIEWED_BEFORE,
    last_body_findings,
    open_finding_comments,
)

_RANK = {severity: rank for rank, severity in enumerate(SEVERITY_EMOJI)}
_FIELD = re.compile(r"^- \*\*(Trigger|Assumed):\*\* (.*)$", re.M)


def run_findings(repo: str, pr_number: int, *, output_format: str = "text") -> int:
    """Print marginal's open findings on `pr_number`, most serious first, and
    how many more sit in the summary body without a thread. Errors print one
    stderr line and exit 1."""
    client = GitHubClient(repo, PermissionsConfig())
    try:
        comments = client.list_review_comments(pr_number)
        threads = client.list_review_threads(pr_number)
        trusted = trusted_author(client)
        summaries = [
            r.get("body")
            for r in client.list_reviews(pr_number)
            if is_review_summary(r.get("body")) and trusted(r)
        ]
        # Only marginal's account or a writer, replies included: a look-alike
        # finding would reach a coding agent as one to act on, and a pasted
        # resolution marker would hide a real one from it.
        comments = [c for c in comments if trusted(c)]
    except GitHubError as exc:
        print(f"marginal findings: {exc}", file=sys.stderr)
        return 1
    found = sorted(open_finding_comments(comments, threads), key=lambda c: _RANK[c[1][0]])
    findings = [_finding(comment, *open_finding) for comment, open_finding in found]
    in_summary = len(last_body_findings(summaries))
    if output_format == "json":
        print(
            json.dumps({"pr": pr_number, "findings": findings, "in_summary": in_summary}, indent=2)
        )
        return 0
    for f in findings:
        tag = " (pre-existing)" if f["pre_existing"] else ""
        tag = tag or (" (on code reviewed before)" if f["reviewed_before"] else "")
        print(f"{f['severity']}{tag}  {f['file']}:{f['line']}  {f['message']}  [{f['id']}]")
    if in_summary:
        print(f"+ {in_summary} open in the summary body, without a thread")
    if not findings and not in_summary:
        print("No open findings")
    return 0


def _finding(comment: dict[str, object], severity: Severity, tag: str) -> dict[str, object]:
    """One open finding comment as plain fields."""
    body = str(comment.get("body") or "")
    # The message is the paragraph(s) between the badge and the folded "Why" block.
    message = body.split("\n\n", 1)[-1].split("<details>", 1)[0].split("<!--", 1)[0].strip()
    fields = dict(_FIELD.findall(body))
    return {
        "id": comment["id"],
        "url": comment.get("html_url"),
        "severity": severity.value,
        "pre_existing": tag == PRE_EXISTING,
        # Minor, in code a later push didn't change: it doesn't block.
        "reviewed_before": tag == REVIEWED_BEFORE,
        "file": comment.get("path"),
        # An outdated comment (its line left the diff) has only its original line.
        "line": comment.get("line") or comment.get("original_line"),
        "message": message,
        "trigger": fields.get("Trigger", ""),
        "assumptions": [a for a in fields.get("Assumed", "").split("; ") if a],
    }
