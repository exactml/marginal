"""Sum up what happens to marginal's findings: `marginal stats`.

Read from the PR threads marginal already writes, with no model call.
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta

from marginal.cli.compact import DISMISSAL_REPLY
from marginal.cli.propose import trusted_author
from marginal.config.schema import PermissionsConfig
from marginal.github.client import GitHubClient
from marginal.github.errors import GitHubError
from marginal.review.cost import Totals, add, label, money, runs_in, total_usd, usage_in
from marginal.review.dedup import by_in, cites_in
from marginal.review.render import SEVERITY_EMOJI, calls_in, is_review_summary
from marginal.review.replies import RESOLVED_MARKER, is_marginal_comment

# The badge a finding comment opens with; a bug that was on the base branch
# opens `🟣 **High** · already on the base branch` (`🟠 **High** · 🟣
# pre-existing` before 0.7.0), and older comments add `· 92% confidence`.
_BADGE = re.compile(
    r"^(?:🔴|🟠|🟡|⚪|🟣|🔁) \*\*(Critical|High|Medium|Low)\*\*"
    r"(?P<pre> · (?:🟣 pre-existing|already on the base branch))?"
)
# Counted apart from the severities, like the verdict and labels do.
PRE_EXISTING = "pre_existing"
OUTCOMES = ("fixed", "dismissed", "open")
# The `by_level` bucket of findings posted before marginal recorded their level.
UNKNOWN = "unknown"


def run_stats(
    repo: str, *, days: int = 30, output_format: str = "text", pr_number: int | None = None
) -> int:
    """Print what happened to marginal's findings on the PRs it reviewed that
    were updated in the last `days`, or on PR `pr_number` alone, with each of
    its review rounds. Errors print one stderr line and exit 1."""
    client = GitHubClient(repo, PermissionsConfig())
    since = datetime.now(UTC) - timedelta(days=days)
    try:
        trusted = trusted_author(client)
        prs = []
        found = [client.get_pull_request(pr_number)] if pr_number else _updated_since(client, since)
        for pr in found:
            pr_stats = _pr_stats(client, pr, trusted)
            if pr_stats is not None:
                prs.append(pr_stats)
    except GitHubError as exc:
        print(f"marginal stats: {exc}", file=sys.stderr)
        return 1
    result = summarize(repo, days, prs)
    if output_format == "json":
        print(json.dumps(result, indent=2))
    else:
        lines = _text(result)
        if pr_number and result["prs"]:
            lines += _rounds_text(result["prs"][0]["runs"])
        print("\n".join(lines))
    return 0


def finding_outcomes(
    comments: list[dict[str, object]],
    threads: list[dict[str, object]],
    trusted: Callable[[dict[str, object]], bool] = lambda _: True,
) -> list[tuple[str, str, str | None]]:
    """`(severity, outcome, by)` of each marginal finding in `comments`; see
    `finding_rows`."""
    return [
        (r["severity"], r["outcome"], r["by"]) for r in finding_rows(comments, threads, trusted)
    ]


def finding_rows(
    comments: list[dict[str, object]],
    threads: list[dict[str, object]],
    trusted: Callable[[dict[str, object]], bool] = lambda _: True,
) -> list[dict[str, object]]:
    """Each marginal finding in `comments`: its severity (`PRE_EXISTING` for
    one tagged pre-existing), outcome, the `level:provider:model:effort` that
    found it (`by`, None before marginal recorded it), where it is, and its
    message. Fixed when marginal's re-check resolved it, dismissed when
    marginal closed it on a person's reply or someone resolved the thread by
    hand, open otherwise. Only a `trusted` author's findings and resolution
    replies count, so a pasted marker or look-alike can't change the numbers."""
    closed_by_marginal = {
        c.get("in_reply_to_id"): bool(DISMISSAL_REPLY.match(str(c.get("body") or "")))
        for c in comments
        if RESOLVED_MARKER in str(c.get("body") or "") and trusted(c)
    }
    resolved = {t["comment_id"] for t in threads if t["is_resolved"]}
    rows = []
    for comment in comments:
        body = str(comment.get("body") or "")
        match = _BADGE.match(body)
        if comment.get("in_reply_to_id") or not match or not is_marginal_comment(body):
            continue
        if not trusted(comment):  # a pasted look-alike isn't one of marginal's findings
            continue
        if comment["id"] in closed_by_marginal:
            outcome = "dismissed" if closed_by_marginal[comment["id"]] else "fixed"
        else:
            outcome = "dismissed" if comment["id"] in resolved else "open"
        rows.append(
            {
                "id": comment["id"],
                "severity": PRE_EXISTING if match.group("pre") else match.group(1).lower(),
                "outcome": outcome,
                "by": by_in(body),
                # The accepted claim it rests on, None for most.
                "cites": cites_in(body),
                "path": comment.get("path"),
                # An outdated comment (its line pushed out of the diff) keeps `original_line`.
                "line": comment.get("line") or comment.get("original_line"),
                "url": comment.get("html_url"),
                "created_at": comment.get("created_at"),
                "message": _message(body),
            }
        )
    return rows


def _message(body: str) -> str:
    """A finding comment's message: the paragraphs between its badge line and
    the collapsed details or hidden markers."""
    text = body.split("\n", 1)[1] if "\n" in body else ""
    for end in ("<details>", "<sub>", "<!--"):
        text = text.split(end, 1)[0]
    return text.strip()


def summarize(repo: str, days: int, prs: list[dict[str, object]]) -> dict[str, object]:
    """Totals and rates over `prs` (each from `_pr_stats`)."""
    severities = Counter(s for pr in prs for s in pr["severities"])
    outcomes = Counter({o: sum(pr[o] for pr in prs) for o in OUTCOMES})
    posted = sum(severities.values())
    reviews = sum(pr["reviews"] for pr in prs)
    return {
        "repo": repo,
        "days": days,
        "prs_reviewed": len(prs),
        "model_reviews": reviews,
        "reviews_per_pr": round(reviews / len(prs), 2) if prs else None,
        "findings": {
            "posted": posted,
            "by_severity": {s.value: severities[s.value] for s in SEVERITY_EMOJI},
            "pre_existing": severities[PRE_EXISTING],
            **{o: outcomes[o] for o in OUTCOMES},
            **{f"{o}_rate": round(outcomes[o] / posted, 2) if posted else None for o in OUTCOMES},
            "by_level": _by_level(prs),
        },
        "citations": _citations(prs),
        "cost": _cost(prs),
        "prs": [
            {k: v for k, v in pr.items() if k not in ("severities", "by", "cited", "usage")}
            | {"cost_usd": _pr_cost(pr["usage"]), "by_model": pr["usage"]}
            for pr in prs
        ],
    }


def _by_level(prs: list[dict[str, object]]) -> dict[str, dict[str, object]]:
    """Finding outcomes by the level, provider, model and effort that found
    them, most posted first, so a team sees what a cheaper level costs in
    quality. Findings posted before marginal recorded it go under `UNKNOWN`."""
    counts = Counter((by or UNKNOWN, outcome) for pr in prs for by, outcome in pr["by"])
    posted = Counter(by or UNKNOWN for pr in prs for by, _ in pr["by"])
    return {
        key: {
            "posted": n,
            **{o: counts[key, o] for o in OUTCOMES},
            **{f"{o}_rate": round(counts[key, o] / n, 2) for o in ("fixed", "dismissed")},
        }
        for key, n in posted.most_common()
    }


def _citations(prs: list[dict[str, object]]) -> dict[str, dict[str, object]]:
    """Per accepted claim, the findings that cited it, by outcome, and on
    which PRs, most cited first: a claim cited by fixed findings earns its
    place in the knowledge folder; one never cited may not."""
    counts = Counter((claim, outcome) for pr in prs for claim, outcome in pr["cited"])
    cited = Counter(claim for pr in prs for claim, _ in pr["cited"])
    return {
        claim: {
            "cited": n,
            **{o: counts[claim, o] for o in OUTCOMES},
            "prs": [pr["number"] for pr in prs if any(c == claim for c, _ in pr["cited"])],
        }
        for claim, n in cited.most_common()
    }


def _pr_cost(totals: Totals) -> float | None:
    """A PR's cost, or None when it has no totals or a call has no price,
    as in `review --format json`: a partial sum would understate it."""
    usd, unpriced = total_usd(totals)
    return None if not totals or unpriced else usd


def _cost(prs: list[dict[str, object]]) -> dict[str, object]:
    """What the reviews cost, by provider, model and effort. PRs reviewed
    before marginal recorded cost have no totals and are left out."""
    totals: Totals = {}
    for pr in prs:
        totals = add(totals, pr["usage"])
    usd, unpriced = total_usd(totals)
    # Averaged over the PRs whose every call has a price, so a PR reviewed on
    # an unpriced model doesn't pull the average down.
    priced = [(c, pr["fixed"]) for pr in prs if (c := _pr_cost(pr["usage"])) is not None]
    known = [c for c, _ in priced]
    fixed = sum(f for _, f in priced)
    return {
        "usd": round(usd, 4),
        "prs": sum(1 for pr in prs if pr["usage"]),
        "usd_per_pr": round(sum(known) / len(known), 4) if known else None,
        # Over the same priced PRs, so their cost isn't spread over fixes it didn't buy.
        "usd_per_fixed_finding": round(sum(known) / fixed, 4) if fixed else None,
        "unpriced_calls": unpriced,
        "by_model": totals,
    }


def _pr_stats(
    client: GitHubClient, pr: dict[str, object], trusted: Callable[[dict[str, object]], bool]
) -> dict[str, object] | None:
    """One PR's reviews and finding outcomes, or `None` if marginal never reviewed it."""
    number = int(pr["number"])
    summaries = [
        r.get("body")
        for r in client.list_reviews(number)
        if is_review_summary(r.get("body")) and trusted(r)
    ]
    if not summaries:
        return None
    rows = finding_rows(
        client.list_review_comments(number), client.list_review_threads(number), trusted
    )
    outcomes = [(r["severity"], r["outcome"], r["by"]) for r in rows]
    counts = Counter(outcome for _, outcome, _ in outcomes)
    # The highest running count marks the summary with the newest cost.
    latest = max(reversed(summaries), key=calls_in)
    return {
        "number": number,
        "title": pr.get("title"),
        "merged": bool(pr.get("merged_at")),
        "created_at": pr.get("created_at"),
        "merged_at": pr.get("merged_at"),
        # Reviews before the count existed have no marker: each counts as one.
        "reviews": max(map(calls_in, summaries)) or len(summaries),
        "findings": len(outcomes),
        **{o: counts[o] for o in OUTCOMES},
        "severities": [s for s, _, _ in outcomes],
        "by": [(by, outcome) for _, outcome, by in outcomes],
        "cited": [(r["cites"], r["outcome"]) for r in rows if r["cites"]],
        "usage": usage_in(latest),
        "runs": _runs(summaries),
    }


def _runs(summaries: list[object]) -> list[dict[str, object]]:
    """Each review round recorded on the PR, in order, with its cost (None
    when a call has no price). A summary holds its own round and the pushes
    after it that posted nothing."""
    runs = sorted(
        (run for body in summaries for run in runs_in(body)),
        key=lambda run: run.get("review") or 0,
    )
    return [
        {k: run.get(k) for k in ("review", "date", "posted")}
        | {"kind": run.get("kind", "review")}
        | {"cost_usd": _pr_cost(run["models"]), "by_model": run["models"]}
        for run in runs
    ]


def _updated_since(client: GitHubClient, since: datetime) -> Iterator[dict[str, object]]:
    """The PRs updated since `since`, newest first, a page at a time."""
    page = 1
    while batch := client.list_recent_pull_requests(page):
        for pr in batch:
            if _parse_time(pr["updated_at"]) < since:
                return
            yield pr
        page += 1


def _text(result: dict[str, object]) -> list[str]:
    findings = result["findings"]
    lines = [
        f"marginal stats · {result['repo']} · last {result['days']} days",
        f"PRs reviewed: {result['prs_reviewed']} · model reviews: {result['model_reviews']}"
        + (f" ({result['reviews_per_pr']} per PR)" if result["reviews_per_pr"] else ""),
    ]
    lines += _cost_text(result["cost"])
    if not findings["posted"]:
        return [*lines, "Findings: none posted"]
    by_severity = " ".join(
        f"{emoji} {findings['by_severity'][s.value]}" for s, emoji in SEVERITY_EMOJI.items()
    ) + (f" · 🟣 {findings['pre_existing']} pre-existing" if findings["pre_existing"] else "")
    outcome = " · ".join(f"{findings[o]} {o} ({findings[f'{o}_rate']:.0%})" for o in OUTCOMES)
    return [
        *lines,
        f"Findings: {findings['posted']} posted · {by_severity}",
        f"Outcome: {outcome}",
        *_by_level_text(findings["by_level"]),
        *_citations_text(result["citations"]),
    ]


def _by_level_text(by_level: dict[str, dict[str, object]]) -> list[str]:
    # Only findings from before the marker: nothing to compare yet.
    if set(by_level) <= {UNKNOWN}:
        return []
    lines = ["By level:"]
    for key, entry in by_level.items():
        level, _, model = key.partition(":")
        name = "unknown (posted before marginal recorded it)" if key == UNKNOWN else level
        lines.append(
            f"  {name}{'' if key == UNKNOWN else ' · ' + label(model)}: {entry['posted']} posted"
            + "".join(
                f" · {entry[o]} {o} ({entry[f'{o}_rate']:.0%})" for o in ("fixed", "dismissed")
            )
        )
    return lines


def _citations_text(citations: dict[str, dict[str, object]]) -> list[str]:
    lines = ["Accepted knowledge cited:"] if citations else []
    for claim, entry in citations.items():
        prs = ", ".join(f"#{n}" for n in entry["prs"])
        outcome = " · ".join(f"{entry[o]} {o}" for o in OUTCOMES if entry[o])
        lines.append(f"  {claim}: {entry['cited']} finding(s) · {outcome} · {prs}")
    return lines


def _rounds_text(runs: list[dict[str, object]]) -> list[str]:
    lines = ["Reviews:"] if runs else []
    for run in runs:
        cost = "price unknown" if run["cost_usd"] is None else money(run["cost_usd"])
        if run["kind"] == "compact":
            quiet = " · marginal compact"
        else:
            quiet = "" if run["posted"] else " · nothing new posted"
        lines.append(f"  #{run['review']} · {run['date']} · {cost}{quiet}")
    return lines


def _cost_text(cost: dict[str, object]) -> list[str]:
    if not cost["prs"]:
        return []
    per_pr = cost["usd_per_pr"]
    lines = [
        f"Cost: {money(cost['usd'])} over {cost['prs']} PRs"
        + (f" ({money(per_pr)} per PR)" if per_pr is not None else "")
        + (
            f" · {money(per_fix)} per fixed finding"
            if (per_fix := cost["usd_per_fixed_finding"]) is not None
            else ""
        )
        + (f" · {cost['unpriced_calls']} calls not priced" if cost["unpriced_calls"] else "")
    ]
    by_model = sorted(cost["by_model"].items(), key=lambda kv: -(kv[1].get("usd") or 0))
    for key, entry in by_model:
        price = "price unknown" if entry.get("usd") is None else money(entry["usd"])
        lines.append(f"  {label(key)}: {price} · {entry.get('calls') or 0} calls")
    return lines


def _parse_time(value: object) -> datetime:
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
