"""Render a review as Markdown: the verdict, finding badges, inline
comments, and the warning lines that name what wasn't reviewed."""

from __future__ import annotations

import fnmatch
import hashlib
import html
import re
from collections.abc import Sequence

from marginal.graph.diff import _hunk_ranges
from marginal.review.dedup import by_marker, cites_marker, fingerprint_marker, fingerprint_of
from marginal.review.prompt import (
    CALLEES,
    CALLERS,
    ENCLOSING,
    PR_MAP,
    RELEASE_NOTES,
    WHY,
    ContextUsed,
    PromptOverBudget,
)
from marginal.review.redact import redact_secrets
from marginal.review.schema import Finding, Severity

SEVERITY_EMOJI = {
    Severity.CRITICAL: "🔴",
    Severity.HIGH: "🟠",
    Severity.MEDIUM: "🟡",
    Severity.LOW: "⚪",
}
PRE_EXISTING_EMOJI = "🟣"
# Opened the summary lines saying the review didn't see all of the diff, up
# to 0.6.0; `_partial` still reads them on older summaries.
INCOMPLETE_COVERAGE = "⚠️ **Incomplete review coverage**"
NO_DIFF = "⚠️ **No diff available**"
# Hidden: this summary's review left part of the diff out.
PARTIAL_MARKER = "<!-- marginal:partial -->"
REVIEWED_BEFORE_EMOJI = "🔁"
# Found by a registry lookup, not the model.
DEPENDENCY_TAG = "📦 dependency"


# A posted finding widens to its verified quotes this close to its own line;
# a quote further away is context, not the code the comment is about.
_MAX_SPAN_DISTANCE = 10


# Every review marginal posts opens with this, which is how a re-run spots
# that it has already reviewed a PR.
REVIEW_HEADING = "### 👾 marginal review"
# Headings earlier releases opened with: a review they posted on a PR that's
# still open counts as marginal's own, or upgrading would post it again.
_EARLIER_HEADINGS = ("### 🤖 marginal review",)


def is_review_summary(body: str | None) -> bool:
    """Whether `body` is a review summary marginal posted, by any release."""
    return any(heading in (body or "") for heading in (REVIEW_HEADING, *_EARLIER_HEADINGS))


def review_limit_marker(max_reviews: int) -> str:
    """Hidden in the review-limit notice, so later pushes don't post it again.
    It names the limit, so a raised one gets its own notice when it's reached."""
    return f"<!-- marginal:review-limit:{max_reviews} -->"


# Hidden in marginal's latest review summary: how many times the model reviewed
# this PR, counting runs that posted nothing, so the limit caps what was spent.
_CALLS_MARKER = re.compile(r"<!-- marginal:calls:(\d+) -->")


def calls_marker(calls: int) -> str:
    return f"<!-- marginal:calls:{calls} -->"


def calls_in(body: str | None) -> int:
    """The model reviews a review body records, or 0 if it has no marker."""
    match = _CALLS_MARKER.search(body or "")
    return int(match.group(1)) if match else 0


def with_calls_marker(body: str, calls: int) -> str:
    """`body` with its model-review count replaced by `calls`."""
    return f"{_CALLS_MARKER.sub('', body).rstrip()}\n{calls_marker(calls)}"


def summary_heading(text: str) -> str:
    """The summary's first line: marginal's heading and what it found."""
    return f"{REVIEW_HEADING} · {text}"


def alert(kind: str, title: str, text: str) -> list[str]:
    """A GitHub alert box (`NOTE`, `WARNING` or `CAUTION`) with a bold title."""
    # Every line quoted: a provider error can span several.
    return ["", f"> [!{kind}]", f"> **{title}**", *(f"> {line}" for line in text.splitlines())]


def review_limit_notice(max_reviews: int) -> str:
    """The one notice posted once a PR has had `max_reviews` reviews."""
    return "\n".join(
        [
            # Not `summary_heading`: a notice isn't a review summary, so cost and
            # run records never land on it.
            "### 👾 marginal · ⏸️ Not reviewed: review limit reached",
            *alert(
                "WARNING",
                f"This PR has had {max_reviews} review{'s' if max_reviews != 1 else ''}",
                "That's the limit (`review.max_reviews_per_pr`), so this push and later ones "
                "aren't reviewed. Findings already open still count. Raise it in "
                "`.marginal/config.yaml` on the base branch to allow more.",
            ),
            review_limit_marker(max_reviews),
        ]
    )


# Shown when no model reviewed the diff, so a half-done setup points at the gap.
NO_REVIEWER_HEADING = "ℹ️ Set up a model to review"
NO_REVIEWER_LINES = alert(
    "NOTE",
    "No reviewer model",
    "marginal is installed but `models.reviewer` isn't set, so it only read the PR. "
    "Add one to `.marginal/config.yaml`: "
    "[setup guide](https://github.com/exactml/marginal#quickstart).",
)
BUDGET_HEADING = "⏸️ Not reviewed: the diff is too big"


def config_change_lines(filenames: list[str], base_sha: str | None) -> list[str]:
    """Say so when the PR edits `.marginal/`, since this review didn't use its edits."""
    if base_sha is None or not any(name.startswith(".marginal/") for name in filenames):
        return []
    return alert(
        "NOTE",
        "This PR changes `.marginal/`",
        "This review used the settings on the base branch. Yours apply once this PR is merged.",
    )


def verdict_text(
    findings: list[Finding], fail_on: Severity | None, *, already_posted: int = 0
) -> str:
    """What the summary's heading says about `findings`, everything this
    review found: how many block under `fail_on` (a tagged one never does),
    or that none were found.

    `already_posted` counts the ones an earlier run on this PR already
    flagged. They still block, so "nothing new" isn't read as "nothing wrong".
    """
    order = list(SEVERITY_EMOJI)
    blocking = [
        f
        for f in findings
        if fail_on is not None
        and not (f.pre_existing or f.reviewed_before)
        and order.index(f.severity) <= order.index(fail_on)
    ]
    earlier = f" · {already_posted} flagged earlier on this PR" if already_posted else ""
    if not findings:
        return "✅ No issues found"
    count = f"{len(findings)} finding{'s' if len(findings) != 1 else ''}"
    if fail_on is None:
        return f"💬 {count}{earlier}"
    if not blocking:
        new = already_posted < len(findings)
        return ("✅ Nothing blocking · " + count if new else "✅ No new issues") + earlier
    rest = len(findings) - len(blocking)
    return f"⚠️ {len(blocking)} to fix" + (f" · {rest} more" if rest else "") + earlier


def finding_title(finding: Finding) -> str:
    """The finding's short title, or its message's first sentence for one
    without (a dependency check's, or a model that left it blank)."""
    text = " ".join((finding.title or finding.message).split())
    if not finding.title:
        text = re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0]
        text = text if len(text) <= 80 else text[:79].rstrip() + "…"
    return redact_secrets(text).replace("|", "\\|")


def _diff_link(pull_request: dict[str, object], file: str, line: int | None) -> str | None:
    """The PR's diff at `file` (and `line`), or None without the PR's URL."""
    url = pull_request.get("html_url")
    if not url:
        return None
    anchor = hashlib.sha256(file.encode()).hexdigest()
    return f"{url}/files#diff-{anchor}" + (f"R{line}" if line is not None else "")


def findings_table(
    findings: list[Finding],
    pull_request: dict[str, object],
    attached: set[int],
    on_file: set[int] = frozenset(),
) -> list[str]:
    """One row per finding: its severity (or its tag, which never blocks), a
    short title, and where it is, linked to that line of the diff. One whose
    id isn't in `attached` has no comment of its own, so it says so. One in
    `on_file` was posted on its whole file: its line isn't in the diff, so the
    link goes to the file."""
    if not findings:
        return []
    rows = ["", "| | What | Where |", "|---|---|---|"]
    for f in findings:
        badge = finding_badge(f, with_location=False)
        place = f.file if f.line is None else f"{f.file}:{f.line}"
        link = _diff_link(pull_request, f.file, None if id(f) in on_file else f.line)
        if id(f) not in attached:
            where = f"`{place}` · not attached"
        else:
            where = f"[`{place}`]({link})" if link else f"`{place}`"
        rows.append(f"| {badge} | {finding_title(f)} | {where} |")
    return rows


_DROPPED_LABELS = {
    RELEASE_NOTES: "release notes",
    WHY: "what people wrote",
    CALLEES: "callees",
    CALLERS: "callers",
    ENCLOSING: "enclosing functions",
    PR_MAP: "other levels' files",
}


def _plural(count: int, singular: str) -> str:
    return f"{count} {singular if count == 1 else singular + 's'}"


def context_lines(used: ContextUsed | None) -> list[str]:
    """One summary line listing the extra context the review used, and any
    section `review.max_prompt_tokens` dropped. `[]` when there was none."""
    if used is None:
        return []
    parts = []
    if used.callers:
        parts.append(_plural(used.callers, "caller"))
    if used.callees:
        parts.append(_plural(used.callees, "callee"))
    if used.enclosing:
        parts.append(_plural(used.enclosing, "enclosing function"))
    if used.accepted:
        parts.append(_plural(used.accepted, "accepted rule"))
    parts += [f"{_DROPPED_LABELS.get(item, item)} dropped (budget)" for item in used.dropped]
    if not parts:
        return []
    return ["", f"Context: {' · '.join(parts)}"]


def read_sentence(reviewed: int, total: int) -> list[str]:
    """Said when a review found nothing: how much of the PR it read."""
    return [
        "",
        f"Read **{reviewed} of {total}** changed files and found nothing it could back "
        "with evidence.",
    ]


# The README section that explains how a review works, linked from every summary.
HOW_IT_WORKS = "https://github.com/exactml/marginal#how-it-works"


def footer_lines(pull_request: dict[str, object]) -> list[str]:
    """The summary's last line: the commit it reviewed, how to dispute a
    finding, and where to read how marginal reviews."""
    sha = str((pull_request.get("head") or {}).get("sha") or "")
    repo_url = ((pull_request.get("base") or {}).get("repo") or {}).get("html_url")
    commit = f"[`{sha[:7]}`]({repo_url}/commit/{sha})" if repo_url and sha else f"`{sha[:7]}`"
    return [
        "",
        f"<sub>{commit} · Reply to a finding to dispute it · "
        f"[How marginal reviews]({HOW_IT_WORKS})</sub>",
    ]


_SEVERITY_LABELS = {f"marginal:{severity.value}" for severity in Severity}


def severity_labels(findings: list[Finding]) -> list[str]:
    """One `marginal:<severity>` label per severity among `findings`, most
    serious first. The fixed prefix keeps marginal off labels it doesn't own."""
    # Labels are for what the PR itself introduced.
    present = {finding.severity for finding in findings if not finding.pre_existing}
    return [f"marginal:{severity.value}" for severity in SEVERITY_EMOJI if severity in present]


def stale_severity_labels(pull_request: dict[str, object], wanted: list[str]) -> list[str]:
    """The severity labels on `pull_request` that aren't in `wanted` -- a
    severity no finding still earns. Any other label, even one starting
    `marginal:`, isn't marginal's."""
    names = [str(label["name"]) for label in pull_request.get("labels") or []]
    return [name for name in names if name in _SEVERITY_LABELS and name not in wanted]


def finding_badge(finding: Finding, *, with_location: bool) -> str:
    """Render a finding's severity as one line, e.g. `🔴 **Critical**` --
    optionally suffixed with its file location, for contexts (like a review's
    overall body) that aren't already anchored to that location the way an
    inline comment is.
    """
    severity = finding.severity.value.title()
    # A tagged finding never blocks, so its tag replaces the severity's colour.
    if finding.pre_existing:
        badge = f"{PRE_EXISTING_EMOJI} **{severity}** · already on the base branch"
    elif finding.reviewed_before:
        badge = f"{REVIEWED_BEFORE_EMOJI} **{severity}** · on code reviewed before"
    else:
        badge = f"{SEVERITY_EMOJI[finding.severity]} **{severity}**"
    if finding.dependency:
        badge += f" · {DEPENDENCY_TAG}"
    if with_location:
        location = finding.file if finding.line is None else f"{finding.file}:{finding.line}"
        badge += f" — `{location}`"
    return badge


def summary_badge(finding: Finding) -> str:
    """`finding_badge` and its location, in HTML: GitHub shows Markdown
    inside a `<summary>` as typed."""
    location = finding.file if finding.line is None else f"{finding.file}:{finding.line}"
    text = f"{finding_badge(finding, with_location=False)} · `{location}`"
    text = html.escape(text, quote=False)
    return re.sub(r"`([^`]*)`", r"<code>\1</code>", re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text))


def finding_lines(finding: Finding) -> list[str]:
    """Render one `Finding` as its badge, message and "Why" block, each its
    own paragraph."""
    badge = finding_badge(finding, with_location=True)
    return ["", badge, "", finding.message, *why_lines(finding)]


def why_lines(finding: Finding) -> list[str]:
    """A folded "Why marginal flagged this" block: the trigger, each verified
    quote, the assumptions and, on a split review, what the model saw.
    Model-written text goes through `redact_secrets`, like everything else
    marginal posts."""
    checks = finding.checks
    if checks is None:
        return []
    verified = [e for e, ok in zip(finding.evidence, checks.quotes, strict=False) if ok]
    lines = ["", "<details><summary>Why marginal flagged this</summary>", ""]
    if finding.trigger:
        lines.append(f"- **Trigger:** {redact_secrets(finding.trigger)}")
    if verified:
        lines.append(
            "- **Evidence:** "
            + " · ".join(f"`{e.file}:{e.line}` {_code_span(e.quote)} ✓" for e in verified)
        )
    if finding.assumptions:
        lines.append("- **Assumed:** " + "; ".join(redact_secrets(a) for a in finding.assumptions))
    if finding.seen:
        lines.append(f"- **Seen:** {finding.seen}")
    return [*lines, "", "</details>"]


def _code_span(text: str) -> str:
    text = redact_secrets(" ".join(text.split()))
    return f"`` {text} ``" if "`" in text else f"`{text}`"


def redaction_warning_lines(redacted_files: list[str]) -> list[str]:
    """Render a warning naming `redacted_files`, or `[]` if none were redacted.

    Folded into the same review body as the header and findings rather than
    a second comment -- `marginal review --comment` posts exactly one
    `create_review` per run, so this rides along with it.
    """
    if not redacted_files:
        return []
    files_list = ", ".join(f"`{filename}`" for filename in redacted_files)
    return alert(
        "WARNING",
        "Redacted a likely secret",
        f"In {files_list}, before the diff reached the model. If it's real, rotate it: "
        "it's in the PR's history.",
    )


def build_inline_comments(
    findings: list[Finding], patches: dict[str, str | None]
) -> list[dict[str, object]]:
    """Build one GitHub review `comments` entry per line-anchored finding.

    A finding with no `line` is left out here -- callers should fall back to
    including it in the review's overall body instead, so it isn't silently
    dropped. The comment's own file/line already anchors it in the diff, so
    its badge skips repeating the location. Each body ends with the
    finding's hidden fingerprint marker, so a later run can skip it, and
    the level and model that found it, for `marginal stats`.
    """
    return [
        {
            "path": finding.file,
            **_span_fields(comment_span(finding, patches)),
            "body": comment_body(finding, patches),
        }
        for finding in findings
        if finding.line is not None
    ]


def comment_body(
    finding: Finding, patches: dict[str, str | None], *, with_location: bool = False
) -> str:
    """A finding's review comment, inline or on its whole file. An inline one
    already sits on its line, so its badge skips the location."""
    return "\n".join(
        [
            finding_badge(finding, with_location=with_location),
            "",
            finding.message,
            *why_lines(finding),
            "",
            dispute_hint(finding),
            "",
            fingerprint_marker(fingerprint_of(finding, patches)),
            *([by_marker(finding.by)] if finding.by else []),
            *([cites_marker(finding.cites)] if finding.cites else []),
        ]
    )


# Ends every finding comment: the one thing about marginal people don't find alone.
DISPUTE_HINT = "<sub>Reply to dispute it; it closes by itself once fixed.</sub>"


def dispute_hint(finding: Finding) -> str:
    """`DISPUTE_HINT`, saying first that a tagged finding doesn't block the PR."""
    if finding.pre_existing:
        why = "This was here before your PR and doesn't block it. "
    elif finding.reviewed_before:
        why = "It's on code an earlier review already saw, so it doesn't block this PR. "
    else:
        return DISPUTE_HINT
    return DISPUTE_HINT.replace("<sub>", f"<sub>{why}", 1)


def anchorable(finding: Finding, patches: dict[str, str | None]) -> bool:
    """Whether GitHub accepts an inline comment at `finding`'s line: it must
    fall inside one of its file's diff hunks. GitHub rejects the whole review
    (422) over a single comment anchored anywhere else, so such a finding goes
    in the review body instead."""
    patch = patches.get(finding.file)
    return (
        finding.line is not None
        and bool(patch)
        and any(start <= finding.line <= end for start, end in _hunk_ranges(str(patch)))
    )


def comment_span(finding: Finding, patches: dict[str, str | None]) -> tuple[int, int] | None:
    """The lines `finding` covers: its own line widened to its verified quotes
    in the same diff hunk, at most `_MAX_SPAN_DISTANCE` lines away. GitHub
    accepts a multi-line comment only within one hunk. `None` without a line."""
    if finding.line is None:
        return None
    line = finding.line
    hunks = _hunk_ranges(str(patches.get(finding.file) or ""))
    hunk = next((h for h in hunks if h[0] <= line <= h[1]), None)
    checks = finding.checks
    if hunk is None or checks is None:
        return line, line
    quoted = [
        e.line
        for e, verified in zip(finding.evidence, checks.quotes, strict=False)
        if verified
        and e.file == finding.file
        and hunk[0] <= e.line <= hunk[1]
        and abs(e.line - line) <= _MAX_SPAN_DISTANCE
    ]
    return min([line, *quoted]), max([line, *quoted])


def _span_fields(span: tuple[int, int] | None) -> dict[str, int | None]:
    """A review comment's `line`, plus `start_line` when it spans more than one."""
    if span is None:
        return {"line": None}
    start, end = span
    return {"start_line": start, "line": end} if start < end else {"line": end}


def budget_warning_lines(over_budget: PromptOverBudget | None) -> list[str]:
    """Render a warning that generation was skipped for size, or `[]`.

    First among the warnings: with no model call, nothing in the diff was
    reviewed, so the empty findings list must not read as a clean bill.
    """
    if over_budget is None:
        return []
    reason = str(over_budget)
    return alert(
        "CAUTION",
        "Nothing in this diff was reviewed",
        f"{reason[:1].upper()}{reason[1:]}. Raise `review.max_prompt_tokens`, or split the PR.",
    )


def is_ignored(filename: str, patterns: Sequence[str]) -> bool:
    """Whether `filename` matches a `review.ignore_paths` pattern: one with no
    `/` against the file name alone, otherwise against the whole path."""
    name = filename.rsplit("/", 1)[-1]
    return any(fnmatch.fnmatchcase(filename if "/" in p else name, p) for p in patterns)


# Names for the default `review.ignore_paths` patterns; a pattern the team
# added shows as itself.
_PATTERN_NAMES = {
    "*.lock": "lockfile",
    "package-lock.json": "lockfile",
    "pnpm-lock.yaml": "lockfile",
    "go.sum": "lockfile",
    "*.min.js": "minified",
    "*.min.css": "minified",
    "*_pb2.py": "generated protobuf",
    "*_pb2_grpc.py": "generated protobuf",
    "*.pb.go": "generated protobuf",
    "*.snap": "test snapshot",
    "__snapshots__/*": "test snapshot",
    "*/__snapshots__/*": "test snapshot",
}
NO_DIFF_REASON = "GitHub sent no diff: binary or too large"


def skipped_files(
    files: list[dict[str, object]], ignore_paths: Sequence[str]
) -> list[tuple[str, str]]:
    """`(filename, reason)` for each changed file the model didn't see: one
    `ignore_paths` keeps out, or one GitHub sent without a patch."""
    skipped = []
    for file in files:
        name = str(file["filename"])
        base = name.rsplit("/", 1)[-1]
        pattern = next(
            (p for p in ignore_paths if fnmatch.fnmatchcase(name if "/" in p else base, p)), None
        )
        if pattern is not None:
            skipped.append((name, _PATTERN_NAMES.get(pattern, f"matches `{pattern}`")))
        elif not file.get("patch"):
            skipped.append((name, NO_DIFF_REASON))
    return skipped


def partial_coverage_lines(
    pull_request: dict[str, object], files: list[dict[str, object]]
) -> list[str]:
    """A warning when GitHub returned fewer files than the PR changed (its
    3000-file cap), with the hidden marker that keeps a later push from
    skipping the review."""
    changed_files = pull_request.get("changed_files")
    if not (isinstance(changed_files, int) and changed_files > len(files)):
        return []
    missing = changed_files - len(files)
    return [
        *alert(
            "WARNING",
            "Partial review",
            f"GitHub returned {len(files):,} of {changed_files:,} changed files, so "
            f"{missing:,} {'wasn' if missing == 1 else 'weren'}'t reviewed. "
            "Split the PR to review the rest.",
        ),
        PARTIAL_MARKER,
    ]
