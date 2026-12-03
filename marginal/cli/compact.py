"""`marginal compact`: re-check marginal's open findings on a PR, close stale ones."""

from __future__ import annotations

import asyncio
import re
import sys
from difflib import SequenceMatcher

from marginal.cli.propose import trusted_author
from marginal.config.errors import ConfigError
from marginal.config.schema import ModelSpec, PermissionsConfig
from marginal.context import load_base_config
from marginal.github.client import GitHubClient
from marginal.github.errors import GitHubError
from marginal.providers.base import reset_usage, usage
from marginal.providers.errors import (
    MissingCredentialsError,
    ProviderAPIError,
    ProviderError,
    ProviderResponseError,
)
from marginal.providers.factory import get_provider
from marginal.review.cost import add, new_run, run_totals, usage_in, with_cost
from marginal.review.dedup import _MARKER
from marginal.review.prompt import RECHECK_INSTRUCTIONS, estimate_tokens
from marginal.review.redact import redact_patches, redact_secrets
from marginal.review.render import calls_in, is_review_summary
from marginal.review.replies import RESOLVED_MARKER, is_marginal_comment
from marginal.review.routing import LevelCall
from marginal.review.schema import Recheck, RecheckResponse

COMPACT_HEADING = "### 🧹 marginal compact"

# Characters kept from each person's comment quoted in the re-check prompt.
_ANSWER_CHARS = 600
# Lines on each side of a finding shown with it in the re-check prompt.
_CODE_AROUND = 10


def run_compact(repo: str, pr_number: int, path: str = ".", *, comment: bool = False) -> int:
    """Re-check marginal's still-open inline findings on `pr_number` against
    the PR's current diff, and print which are resolved.

    An open finding is one of marginal's own inline comments (fingerprint
    marker or severity badge) whose thread has no earlier resolution reply. A
    finding whose file the PR no longer changes is resolved outright; the rest
    go to `models.reviewer` in one call, which keeps a finding open unless the
    current diff clearly no longer has the problem. A finding the model leaves
    out of its answer stays open.

    With `comment`, each resolved finding gets a reply in its thread ending in
    `RESOLVED_MARKER`, so a later run skips it, and its thread is resolved
    (collapsed in GitHub's UI). A failure to resolve is reported but doesn't
    fail the run. A thread already resolved by hand counts as closed. Without
    `comment`, nothing is posted. With `comment`, the re-check's model call
    is also added to the cost footer of marginal's newest summary on the PR.
    A PR with no open findings is a no-op that never calls the model.

    Errors follow `marginal review`'s contract: one stderr line and exit 1,
    or exit 3 when the reviewer's credentials are missing. A prompt over
    `review.max_prompt_tokens` re-checks nothing and exits 0.
    """
    # From the PR's base commit, like `marginal review`: the PR can't change it.
    base_client = GitHubClient(repo, PermissionsConfig())
    try:
        pull_request = base_client.get_pull_request(pr_number)
        config, _ = load_base_config(base_client, pull_request, path)
    except ConfigError as exc:
        print(f"marginal compact: {exc}", file=sys.stderr)
        return 1
    except GitHubError as exc:
        print(f"marginal compact: {exc}", file=sys.stderr)
        return 1
    reviewer_model = config.models.get("reviewer")
    if reviewer_model is None:
        print(
            "marginal compact: needs models.reviewer in .marginal/config.yaml to re-check findings",
            file=sys.stderr,
        )
        return 1
    client = GitHubClient(repo, config.permissions)

    try:
        files = client.get_pull_request_files(pr_number)
        comments = client.list_review_comments(pr_number)
        threads = client.list_review_threads(pr_number)
        issue_comments = client.list_issue_comments(pr_number)
    except GitHubError as exc:
        print(f"marginal compact: {exc}", file=sys.stderr)
        return 1

    reset_usage()
    try:
        findings, verdicts = close_resolved_findings(
            client,
            reviewer_model,
            pr_number,
            files,
            comments,
            threads,
            issue_comments,
            max_prompt_tokens=config.review.max_prompt_tokens,
            head_sha=str(pull_request["head"]["sha"]),
            post=comment,
            log_prefix="marginal compact",
        )
    except CompactSkipped as exc:
        print(f"marginal compact: skipped re-checking: {exc}", file=sys.stderr)
        return 0
    except MissingCredentialsError as exc:
        print(f"marginal compact: {exc}", file=sys.stderr)
        return 3
    except (ProviderError, GitHubError) as exc:
        print(f"marginal compact: {exc}", file=sys.stderr)
        if comment:
            # A GitHub error after the model ran still leaves its call to pay for.
            _record_cost(client, pr_number, reviewer_model)
        return 1
    if comment:
        _record_cost(client, pr_number, reviewer_model)

    if not findings:
        print(f"{COMPACT_HEADING}\n\nNo open marginal findings on PR #{pr_number}.")
    else:
        print("\n".join(_summary_lines(pr_number, findings, verdicts)))
    return 0


def _record_cost(client: GitHubClient, pr_number: int, model_spec: ModelSpec) -> None:
    """Add the re-check's call to the cost footer of marginal's newest trusted
    summary, as a round that posted nothing. The review count stays: compact
    isn't a review. Best-effort: a failed edit is one stderr line."""
    this_run = run_totals([LevelCall("recheck", model_spec, "low", [], usage=usage())])
    if not this_run:
        return
    try:
        trusted = trusted_author(client)
        summaries = [
            r
            for r in client.list_reviews(pr_number)
            if is_review_summary(r.get("body")) and trusted(r) and r.get("id") is not None
        ]
        # The newest summary with the highest review count holds the PR's cost so far.
        latest = max(reversed(summaries), key=lambda r: calls_in(r.get("body")), default=None)
        if latest is None:
            return
        body = str(latest.get("body") or "")
        run = new_run(calls_in(body), this_run, posted=False) | {"kind": "compact"}
        client.update_review(
            pr_number, int(latest["id"]), with_cost(body, add(usage_in(body), this_run), run)
        )
    except GitHubError as exc:
        print(f"marginal compact: couldn't record the re-check's cost: {exc}", file=sys.stderr)


class CompactSkipped(Exception):
    """The re-check prompt is over `review.max_prompt_tokens`; no model was called."""


def close_resolved_findings(
    client: GitHubClient,
    model_spec: ModelSpec,
    pr_number: int,
    files: list[dict[str, object]],
    comments: list[dict[str, object]],
    threads: list[dict[str, object]],
    issue_comments: list[dict[str, object]],
    *,
    max_prompt_tokens: int,
    head_sha: str,
    post: bool,
    log_prefix: str,
) -> tuple[list[dict[str, object]], dict[object, Recheck]]:
    """Re-check marginal's open findings and, with `post`, close the resolved ones.

    Returns the open findings and the verdict for each one the model (or the
    file-left-the-diff rule) answered. A finding is closed when the current
    code no longer has the problem, or when a person's comment disputes it:
    the model matches each finding against the human replies in its thread
    and the human PR comments (`issue_comments`) posted after it, and a
    dismissal is only kept if it names one of those comments. A finding still
    open gets nothing posted. Raises `CompactSkipped` over budget, `ProviderError` from the
    model, and GitHub errors from posting a reply; a failed thread resolve is
    only reported on stderr under `log_prefix`. Shared by `marginal compact`
    and `marginal review --comment`'s re-check on later pushes.
    """
    # A thread someone already resolved in GitHub's UI counts as closed too.
    closed_by_hand = {t["comment_id"] for t in threads if t["is_resolved"]}
    thread_ids = {t["comment_id"]: t["id"] for t in threads}
    if post:
        # marginal already replied "Resolved" but the thread is still open: an
        # earlier resolve failed (an Actions token without `contents: write`).
        roots = {c["id"]: c for c in comments}
        for comment_id in _resolved_by_reply(comments) - closed_by_hand:
            if comment_id in thread_ids and comment_id in roots:
                _resolve_thread(client, thread_ids[comment_id], roots[comment_id], log_prefix)
    findings = [c for c in _open_findings(comments) if c["id"] not in closed_by_hand]
    if not findings:
        return [], {}

    patches = {str(f["filename"]): str(f["patch"]) for f in redact_patches(files)}
    verdicts = {
        c["id"]: Recheck(
            id=c["id"], still_applies=False, reason="its file is no longer changed by this PR"
        )
        for c in findings
        if c.get("path") not in patches
    }
    to_check = [c for c in findings if c["id"] not in verdicts]
    answers = _answers(to_check, comments, issue_comments)
    if to_check:
        code = _current_code(client, to_check, head_sha)
        prompt = _build_recheck_prompt(to_check, patches, answers, code)
        estimated_tokens = estimate_tokens(prompt)
        if estimated_tokens > max_prompt_tokens:
            raise CompactSkipped(
                f"the prompt is an estimated {estimated_tokens:,} tokens, over "
                f"review.max_prompt_tokens ({max_prompt_tokens:,}), so no model was called"
            )
        results = asyncio.run(_recheck(model_spec, prompt))
        for r in results:
            if r.id not in answers:
                continue
            # Only a person's comment this finding was shown with can dismiss it.
            if r.dismissed_by not in {a["id"] for a in answers[r.id]}:
                r = r.model_copy(update={"dismissed_by": None})
            verdicts[r.id] = r

    if post:
        by_id = {a["id"]: a for found in answers.values() for a in found}
        for c in findings:
            verdict = verdicts.get(c["id"])
            if verdict is None or not is_closed(verdict):
                continue
            client.reply_to_review_comment(
                pr_number,
                c["id"],
                f"✅ **Resolved**: {_resolution(verdict, by_id)}\n\n{RESOLVED_MARKER}",
            )
            if c["id"] in thread_ids:
                _resolve_thread(client, thread_ids[c["id"]], c, log_prefix)
    return findings, verdicts


def _resolved_by_reply(comments: list[dict[str, object]]) -> set[object]:
    """Ids of the findings whose thread already has marginal's resolution reply."""
    return {
        c.get("in_reply_to_id") for c in comments if RESOLVED_MARKER in str(c.get("body") or "")
    }


def _resolve_thread(
    client: GitHubClient, thread_id: str, comment: dict[str, object], log_prefix: str
) -> None:
    """Best-effort: the reply already records the resolution, so a token that
    can't resolve threads costs only the collapse, not the run."""
    try:
        client.resolve_review_thread(thread_id)
    except GitHubError as exc:
        print(
            f"{log_prefix}: replied on {_location(comment)} but couldn't resolve its thread "
            f"(in GitHub Actions the job needs `permissions: contents: write`): {exc}",
            file=sys.stderr,
        )


def _open_findings(comments: list[dict[str, object]]) -> list[dict[str, object]]:
    """marginal's own inline findings whose thread has no resolution reply yet."""
    closed = _resolved_by_reply(comments)
    return [
        c
        for c in comments
        if not c.get("in_reply_to_id")
        and c["id"] not in closed
        and is_marginal_comment(str(c.get("body") or ""))
    ]


def _current_code(
    client: GitHubClient, findings: list[dict[str, object]], head_sha: str
) -> dict[object, str]:
    """The numbered lines around each finding at the PR's head, by finding id.
    A fix that restores the base branch's line drops out of the diff, so
    without these the model can't see it."""
    paths = sorted({str(c["path"]) for c in findings})
    # An outdated comment (its line no longer in the diff, as after a restore)
    # has only `original_line`, a line in the commit it was posted on.
    posted_on = {str(c.get("original_commit_id")) for c in findings if not c.get("line")}
    try:
        texts = client.get_files(paths, head_sha)
    except GitHubError:
        return {}  # the re-check still has the diff, as before
    originals = {}
    for commit in posted_on:
        try:  # a commit gone after a force-push only loses its own findings' code
            originals[commit] = client.get_files(paths, commit)
        except GitHubError:
            pass
    code = {}
    for c in findings:
        path = str(c["path"])
        if path not in texts:
            continue
        lines = texts[path].splitlines()
        line = c.get("line")
        if not line:
            original = originals.get(str(c.get("original_commit_id")), {}).get(path)
            line = _line_at_head(original, lines, c.get("original_line"))
        if line:
            start = max(int(line) - 1 - _CODE_AROUND, 0)
            end = int(line) + _CODE_AROUND
            numbered = (f"{n}: {text}" for n, text in enumerate(lines[start:end], start + 1))
            code[c["id"]] = redact_secrets("\n".join(numbered))
    return code


def _line_at_head(original: str | None, head: list[str], line: object) -> int | None:
    """Where `line` of `original` is in `head`, following the edits between
    them; None when it can't be placed, so no wrong code is shown."""
    if original is None or not line:
        return None
    n = int(line) - 1
    matcher = SequenceMatcher(None, original.splitlines(), head, autojunk=False)
    for _, i1, i2, j1, j2 in matcher.get_opcodes():
        if i1 <= n < i2 and j2 > j1:
            return j1 + min(n - i1, j2 - j1 - 1) + 1
    return None


def _build_recheck_prompt(
    findings: list[dict[str, object]],
    patches: dict[str, str],
    answers: dict[object, list[dict[str, object]]],
    code: dict[object, str],
) -> str:
    """The instructions, each finding with its id, location, the current code
    around it and its thread's human replies, then the other human PR
    comments, then the current diff of every file those findings are in (each
    file once)."""
    blocks = []
    for c in findings:
        replies = [a for a in answers[c["id"]] if a.get("in_reply_to_id") == c["id"]]
        blocks.append(
            "\n".join(
                [
                    f"--- finding {c['id']} at {_location(c)} ---",
                    _MARKER.sub("", str(c.get("body") or "")).strip(),
                    *([f"Current code around it:\n{code[c['id']]}"] if c["id"] in code else []),
                    *(_quote(a, "reply") for a in replies),
                ]
            )
        )
    shared = {
        a["id"]: a for found in answers.values() for a in found if not a.get("in_reply_to_id")
    }
    others = ["Other pull request comments:", *(_quote(a, "comment") for a in shared.values())]
    diffs = [
        f"--- {file} ---\n{patches[file]}" for file in dict.fromkeys(c["path"] for c in findings)
    ]
    return "\n\n".join(
        [RECHECK_INSTRUCTIONS, *blocks, *(others if shared else []), "Current diff:", *diffs]
    )


def _answers(
    findings: list[dict[str, object]],
    comments: list[dict[str, object]],
    issue_comments: list[dict[str, object]],
) -> dict[object, list[dict[str, object]]]:
    """For each finding, the people's comments that could answer it: human
    replies in its own thread, and human PR comments posted after it."""
    people = [c for c in issue_comments if _is_person(c)]
    return {
        f["id"]: [c for c in comments if c.get("in_reply_to_id") == f["id"] and _is_person(c)]
        + [c for c in people if str(c.get("created_at") or "") > str(f.get("created_at") or "")]
        for f in findings
    }


def _is_person(comment: dict[str, object]) -> bool:
    body = str(comment.get("body") or "").strip()
    user = comment.get("user") or {}
    return bool(body) and user.get("type") != "Bot" and not is_marginal_comment(body)


def _quote(comment: dict[str, object], kind: str) -> str:
    login = (comment.get("user") or {}).get("login", "someone")
    text = redact_secrets(str(comment.get("body") or "").strip())
    if len(text) > _ANSWER_CHARS:
        text = text[:_ANSWER_CHARS].rstrip() + " [...]"
    return f"{kind} {comment['id']} by @{login}: {text}"


def is_closed(verdict: Recheck) -> bool:
    return not verdict.still_applies or verdict.dismissed_by is not None


DISMISSED_SUFFIX = "so marginal is closing it."
# marginal's whole reply closing a finding a person disputed, as `_resolution`
# writes it; `marginal stats` tells a dismissal from a fix by it. Anchored at
# both ends, so a fix whose reason happens to quote the sentence isn't one.
DISMISSAL_REPLY = re.compile(
    r"^✅ \*\*Resolved\*\*: @\S+ says this isn't an issue \(\".*\"\), "
    + re.escape(DISMISSED_SUFFIX)
    + r"\s*"
    + re.escape(RESOLVED_MARKER)
    + r"\s*$",
    re.S,
)


def _resolution(verdict: Recheck, by_id: dict[object, dict[str, object]]) -> str:
    """Why a closed finding is closed: who dismissed it, or the code change."""
    if verdict.dismissed_by is None:
        return verdict.reason
    comment = by_id[verdict.dismissed_by]
    login = (comment.get("user") or {}).get("login", "someone")
    first_line = str(comment.get("body") or "").strip().splitlines()[0]
    quote = first_line if len(first_line) <= 120 else first_line[:117].rstrip() + "..."
    return f'@{login} says this isn\'t an issue ("{quote}"), {DISMISSED_SUFFIX}'


async def _recheck(model_spec: ModelSpec, prompt: str) -> list[Recheck]:
    provider = get_provider(model_spec)
    # Matching findings to the current code needs little thinking, so low
    # effort saves output tokens; the main review keeps the model default.
    try:
        result = await provider.generate_structured(prompt, schema=RecheckResponse, effort="low")
    except ProviderAPIError as exc:
        # A model without effort support rejects the request (400): retry
        # without it. Another 400 fails again, unbilled; other errors aren't retried.
        if exc.status != 400:
            raise
        result = await provider.generate_structured(prompt, schema=RecheckResponse)
    if not isinstance(result, RecheckResponse):
        raise ProviderResponseError(
            f"expected a RecheckResponse from generate_structured, got {type(result).__name__}"
        )
    return result.results


def _summary_lines(
    pr_number: int, findings: list[dict[str, object]], verdicts: dict[object, Recheck]
) -> list[str]:
    resolved = sum(1 for c in findings if c["id"] in verdicts and is_closed(verdicts[c["id"]]))
    lines = [
        COMPACT_HEADING,
        "",
        f"**PR #{pr_number}**: re-checked {len(findings)} open finding(s) · "
        f"✅ {resolved} resolved · ⏳ {len(findings) - resolved} still open",
        "",
    ]
    for c in findings:
        verdict = verdicts.get(c["id"])
        if verdict is None:
            lines.append(f"- ⏳ `{_location(c)}`: no answer from the model, left open")
        elif verdict.dismissed_by is not None:
            lines.append(
                f"- ✅ `{_location(c)}`: dismissed in comment {verdict.dismissed_by}. "
                f"{verdict.reason}"
            )
        elif verdict.still_applies:
            lines.append(f"- ⏳ `{_location(c)}`: still applies. {verdict.reason}")
        else:
            lines.append(f"- ✅ `{_location(c)}`: resolved. {verdict.reason}")
    return lines


def _location(comment: dict[str, object]) -> str:
    # An outdated comment (its line pushed out of the diff) keeps `original_line`.
    line = comment.get("line") or comment.get("original_line")
    return f"{comment.get('path')}:{line}" if line else str(comment.get("path"))
