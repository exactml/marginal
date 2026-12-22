"""Fetch and summarize a pull request: `marginal review`."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal, get_args

from marginal.cli.compact import (
    DISMISSAL_REPLY,
    CompactSkipped,
    close_resolved_findings,
    is_closed,
)
from marginal.cli.propose import KNOWLEDGE_BRANCH, trusted_author
from marginal.config.errors import ConfigError
from marginal.config.schema import (
    MarginalConfig,
    ModelSpec,
    PermissionsConfig,
    ReviewConfig,
    ReviewLevels,
    ReviewTone,
)
from marginal.context import (
    graph_and_context,
    load_base_config,
    load_base_policies,
    read_ci_conclusion,
)
from marginal.context.dependencies import (
    bumps_section,
    checked_note,
    dependency_changes,
    dependency_findings,
)
from marginal.context.knowledge import KNOWLEDGE_DIR, AcceptedClaim, load_accepted
from marginal.context.local import LocalCheckout
from marginal.github.client import GitHubClient
from marginal.github.errors import GitHubError
from marginal.graph import ChangedDefinition, SymbolGraph
from marginal.graph.diff import _hunk_ranges
from marginal.providers.base import record_usage, reset_usage, usage
from marginal.providers.errors import MissingCredentialsError, ProviderError, ProviderResponseError
from marginal.providers.factory import get_provider
from marginal.review import Finding
from marginal.review.cost import (
    Run,
    Totals,
    cost_block,
    new_run,
    run_totals,
    total_usd,
    usage_in,
    with_cost,
)
from marginal.review.cost import add as add_cost
from marginal.review.dedup import (
    by_marker,
    current_fingerprints,
    fingerprint_marker,
    fingerprint_of,
    last_prompt_hash,
    nearby_fingerprints_of,
    posted_fingerprints,
    prompt_hash,
    prompt_marker,
    with_prompt_marker,
)
from marginal.review.evidence import (
    OVER_MAX_COMMENTS,
    CodeView,
    Decision,
    decide,
    on_reviewed_code,
)
from marginal.review.knowledge import knowledge_marker
from marginal.review.output import build_json_result
from marginal.review.prompt import (
    CALLEES,
    CALLERS,
    DROPPABLE_CONTEXT,
    ENCLOSING,
    PR_MAP,
    RELEASE_NOTES,
    WHY,
    ContextUsed,
    PromptOverBudget,
    build_callees_section,
    build_finding_prompt,
    build_graph_context_section,
    build_pr_map_section,
    callees_section,
    enclosing_section,
    estimate_tokens,
    graph_context_section,
)
from marginal.review.redact import redact_patches, redacted_filenames
from marginal.review.render import (
    BUDGET_HEADING,
    INCOMPLETE_COVERAGE,
    NO_DIFF,
    NO_DIFF_REASON,
    NO_REVIEWER_HEADING,
    NO_REVIEWER_LINES,
    PARTIAL_MARKER,
    anchorable,
    budget_warning_lines,
    build_inline_comments,
    calls_in,
    calls_marker,
    comment_body,
    config_change_lines,
    context_lines,
    finding_lines,
    findings_table,
    footer_lines,
    is_ignored,
    is_review_summary,
    partial_coverage_lines,
    read_sentence,
    redaction_warning_lines,
    review_limit_marker,
    review_limit_notice,
    severity_labels,
    skipped_files,
    stale_severity_labels,
    summary_badge,
    summary_heading,
    verdict_text,
    why_lines,
    with_calls_marker,
)
from marginal.review.replies import RESOLVED_MARKER, ReplyThread, maintainer_replies
from marginal.review.routing import (
    STANDARD,
    LevelCall,
    coverage_lines,
    level_calls,
    seen_text,
)
from marginal.review.schema import FindingsResponse, Knowledge, Severity
from marginal.review.verdict import (
    OpenFinding,
    Verdict,
    build_verdict,
    check_output,
    finding_tag,
    last_body_findings,
    open_thread_findings,
    step_outputs,
    with_body_marker,
)
from marginal.review.why import commit_text, has_stated_why, linked_issues, why_section

OutputFormat = Literal["text", "json"]


class _SamePrompt(Exception):
    """The built prompt is the one marginal's last review on this PR was given."""


def run_review(
    repo: str | None,
    pr_number: int | None,
    path: str = ".",
    *,
    base: str | None = None,
    head: str | None = None,
    comment: bool = False,
    output_format: OutputFormat = "text",
    provider: str | None = None,
    model: str | None = None,
    local: str | None = None,
) -> int:
    """Fetch `pr_number` from `repo` and print a summary in `output_format`.

    With `local` set to a git ref (e.g. `origin/master`), nothing is read from
    GitHub: it reviews the working tree under `path` -- local commits plus
    uncommitted changes to tracked files -- against where `HEAD` forked from
    that ref, with config and policies as of that fork point, just as a PR
    from here would be reviewed (`marginal.context.local.LocalCheckout`).

    `provider` and `model`, when given, replace `models.reviewer`'s for this
    run only, e.g. `provider="claude-code"` to review on the local Claude Code
    subscription while the committed config keeps CI on its API key.

    With `pr_number=None`, reviews the diff between commits `base` and `head`
    instead (`GitHubClient.get_compare_files`), with config and policies as of
    `base`. Nothing PR-only happens then: no earlier comments are read, so no
    maintainer replies or dedup, and `comment` must be off.

    Fetches the pull request, then loads `.marginal/config.yaml` and its
    policy files as of the PR's base commit (`load_base_config`), so the PR
    can't change the rules it's reviewed by; only when the base has no config
    yet does it fall back to the one under `path`. It builds a `GitHubClient`
    gated by that config's `permissions` and fetches the changed files.
    With the default `output_format="text"`, prints its
    title, state, base/head SHA, and the changed file list (collapsed behind
    a Markdown `<details>` block so it doesn't dominate the output on larger
    PRs).

    With `output_format="json"`, prints the object built by
    `marginal.review.output.build_json_result` instead. `--format` only changes what reaches
    stdout: it never changes what (if anything) gets posted to GitHub, and
    JSON mode prints nothing until the run has fully succeeded, so stdout is
    always either one complete JSON object or nothing at all -- never a
    partial one. Errors keep printing as a single plain-text line to stderr
    in both formats, so a JSON consumer distinguishes success from failure
    by exit code rather than by parsing stderr. Any other `output_format`
    raises `ValueError` before any network call is made.

    If `models.reviewer` is configured, also generates a bounded list of
    unvalidated, structured `Finding`s (up to `MAX_FINDINGS_PER_REVIEW`) from
    that model over the changed files' diffs -- each file's patch run
    through `marginal.review.redact_secrets` first, so a diff containing a
    recognizable secret shape never reaches the model with that value intact
    -- plus the content of any `config.policies` files (loaded via
    `marginal.policy.load_policies`, relative to `path`; a missing file is
    skipped with a warning rather than failing the review) and, under a
    separate "never flag" instruction, any `config.anti_policies` files
    (loaded the same way) describing deliberate tradeoffs the repo doesn't
    want re-litigated. Then it checks each finding and applies the posting
    rule (`marginal.review.evidence.decide`), with no further model call: a
    finding is posted only if at least one of its quoted lines is found at its
    line (within a couple of lines) and its trigger names code from the diff or
    the caller context; the rest are dropped with a reason. Posted findings are
    capped at `config.review.max_comments`, most severe first. Each one appends
    to the printed summary as a severity badge (e.g. `🔴 **Critical**`), its
    message, and a folded "Why marginal flagged this" block with its trigger,
    verified quotes and assumptions. Without `models.reviewer`, or if every
    finding is dropped, the summary stays metadata-only, same as if nothing
    was generated.

    Before any model call, the fully built prompt's size is estimated
    (`marginal.review.prompt.estimate_tokens`, a length heuristic) and checked against
    `config.review.max_prompt_tokens`. Over the cap, the model is never
    called -- marginal bills the user's own API key, so an unexpectedly huge
    prompt is skipped rather than paid for. That's a degraded review, not a
    failure: it prints a one-line stderr notice, exits 0, and the summary
    stays metadata-only plus a `⚠️ **Review skipped**` line, so it can't be
    mistaken for a review that found nothing. With `comment` set that
    summary is posted even if marginal already reviewed this PR, since the
    new push went unreviewed; `--format json` reports
    `"prompt_over_budget": true`.

    With `config.context.code_graph` (on by default), the prompt also names
    any definition this diff changes that's called from a file outside the
    diff -- `marginal.graph.build_graph` indexes the repo, and
    `marginal.graph.find_out_of_diff_callers` maps the diff's changed
    definitions to those out-of-diff call sites, each folded in as a short
    source snippet (bounded to `MAX_GRAPH_CONTEXT_CALLERS` total), and shows
    the unchanged definitions the diff's added lines call, each with its
    signature and the start of its body (`MAX_GRAPH_CONTEXT_CALLEES`). This is
    best-effort: a definition with no out-of-diff callers, `code_graph`
    turned off, or the graph failing to build at all (not a git checkout,
    `git` missing, a tracked file with invalid syntax) all leave the prompt
    exactly as it would be without this section -- never something that
    fails the review itself. The same graph gives the innermost definition
    around each change, whose source is shown too
    (`marginal.review.prompt.build_enclosing_section`).

    The prompt also carries any maintainer replies to marginal's own inline
    comments on this PR (`marginal.review.replies.maintainer_replies`), so
    the model doesn't raise a point a maintainer already answered again
    unless the code it's about changed. Bounded to the `MAX_REPLY_THREADS`
    most recent threads, each clipped; with no such replies the prompt is
    unchanged. Reading the comments needs only `permissions.read`, so this
    happens with or without `comment`.

    Changed files matching `config.review.ignore_paths` (lockfiles and
    minified assets by default; see `is_ignored`) stay in the file list but
    never reach the model or the code graph, and the summary says how many
    were left out. If every changed file is ignored, the model isn't called
    at all and the summary carries no verdict, since nothing was reviewed.

    If redaction actually masked something, the summary also gets a
    `⚠️ **Redacted a likely secret**` line naming the affected file(s) --
    this is folded into the same body/summary rather than becoming a
    second comment, so the client learns about it without a new
    `create_review` call.

    Similarly, if the reviewed file list doesn't fully cover what changed --
    GitHub's own 3000-file-per-PR cap left files out, or a file's patch was
    omitted for being too large or binary -- the summary gets a
    `⚠️ **Incomplete review coverage**` and/or `⚠️ **No diff available**`
    line naming the gap, so a review with no findings can't be mistaken for
    one that looked at everything and found nothing.

    If `comment` is set, also posts a PR review via
    `GitHubClient.create_review(..., event="COMMENT", comments=...)`. Each
    finding anchored to a `line` is posted as an inline `comments` entry
    instead of being folded into the review's overall body -- it still shows
    up in the printed summary above, just not duplicated into the body too.
    One with no identifiable line still falls back to the body, so it isn't
    silently dropped. With `permissions.write.labels` on, the PR also gets a
    `marginal:<severity>` label for each severity among the findings that
    survived (`GitHubClient.add_labels`), and loses any other `marginal:` label
    (`GitHubClient.remove_label`); a failure there only logs a line to stderr.
    Omitting `--comment` posts nothing back to GitHub.

    With `comment` set, a PR `_skip_reason` names -- `review.enabled` off,
    a draft, a bot author, or a `review.skip_labels` label -- gets no model
    call and nothing posted: one stderr line says why and it exits 0. So
    does a PR marginal already reviewed `review.max_reviews_per_pr` times,
    except that the first such run posts a notice saying the limit was reached.

    With `comment` set, marginal's reviews carry a hidden hash of the whole
    prompt the model was given and the config it ran with. A re-run whose hash
    matches the newest one on the PR makes no model call and posts nothing:
    one stderr line says so and it exits 0.

    Returns 0 on success. An invalid `.marginal/config.yaml` (`ConfigError`),
    a denied permission, missing/invalid token, GitHub API error, or
    `ProviderError` — whether raised while loading config, fetching,
    generating a finding, or (with `comment` set) posting — is caught here,
    printed as a single line to stderr, and turned into exit code 1 instead
    of propagating as a raw traceback. The one exception is a configured
    reviewer missing its required credentials (`MissingCredentialsError`),
    which exits 3 instead of 1 -- distinct enough for a caller (like
    `marginal-action`) to tell "needs fixing" apart from "expected, e.g. a
    forked PR that never got the secret" and react differently.
    """
    if output_format not in get_args(OutputFormat):
        raise ValueError(f"unknown output format: {output_format!r}")
    reset_usage()

    # Config and policies come from the PR's base commit, not its checkout:
    # otherwise the PR could rewrite the rules it's reviewed by. Read with
    # default permissions, since the config's own `permissions` aren't known yet.
    checkout = None
    try:
        if local is not None:
            checkout = LocalCheckout(path)
            # Config, callers and quotes are all found relative to the repo root.
            path = checkout.root
            # Only names the review in its header and JSON.
            repo = repo or os.path.basename(path)
            # `head` only labels the review: nothing reads a file at it, since
            # the diff, callers and quote checks all use the working tree.
            base, head = checkout.merge_base(local), checkout.head()
        base_client = checkout or GitHubClient(repo, PermissionsConfig())
        pull_request = (
            base_client.get_pull_request(pr_number)
            if pr_number is not None
            # Just enough of a PR's shape for the shared code below.
            else {"base": {"sha": base, "repo": {"full_name": repo}}, "head": {"sha": head}}
        )
        config, base_sha, policies, anti_policies = _load_rules(
            base_client, pull_request, path, provider, model
        )
    except (ConfigError, GitHubError) as exc:
        print(f"marginal review: {exc}", file=sys.stderr)
        return 1
    reviewer_model = config.models.get("reviewer")
    client = checkout or GitHubClient(repo, config.permissions)

    try:
        files = (
            client.get_pull_request_files(pr_number)
            if pr_number is not None
            else client.get_compare_files(base, head)
        )
        # Read once, up front: the prompt needs maintainer replies before
        # generating, and `--comment` needs the posted markers for dedup.
        review_comments = (
            client.list_review_comments(pr_number)
            if pr_number is not None and (reviewer_model is not None or comment)
            else []
        )
    except GitHubError as exc:
        print(f"marginal review: {exc}", file=sys.stderr)
        return 1

    # Only with `--comment`, so a draft can still be previewed locally.
    skip_reason = _skip_reason(config.review, pull_request) if comment else None
    if skip_reason is not None:
        print(f"marginal review: skipped, nothing posted -- {skip_reason}", file=sys.stderr)
        # A required check still needs this commit's verdict, from what's already open.
        # A required check still needs this commit's verdict, unless marginal is off.
        if config.review.enabled:
            _publish_verdict(
                client, config, pr_number, pull_request, None, unreviewed=skip_reason, skipped=True
            )
        return 0
    reviews: list[dict[str, object]] = []
    summaries: list[dict[str, object]] = []
    last_hash = None
    calls = 0
    changed_since = None
    if comment:
        try:
            reviews = client.list_reviews(pr_number)
            # Only reviews by marginal's own account or a writer count, so the PR's
            # author can't forge a marker to silence marginal or skip a push.
            trusted = trusted_author(client)
            summaries = [r for r in reviews if is_review_summary(r.get("body")) and trusted(r)]
            # Any summary: a run that posted nothing records it in one it can edit.
            last_hash = last_prompt_hash(r.get("body") for r in summaries)
            # The highest count any summary records; on a PR reviewed only
            # before the count existed, each summary counts as one.
            calls = max((calls_in(r.get("body")) for r in summaries), default=0) or len(summaries)
            if _at_review_limit(
                client, pr_number, reviews, calls, config.review.max_reviews_per_pr, trusted
            ):
                # The last review stands, and a required check needs this commit's verdict.
                _publish_verdict(
                    client,
                    config,
                    pr_number,
                    pull_request,
                    last_body_findings([r.get("body") for r in summaries]),
                    unreviewed="review.max_reviews_per_pr reached",
                )
                return 0
        except GitHubError as exc:
            print(f"marginal review: {exc}", file=sys.stderr)
            return 1
        # Only read when skipping or tagging can use it.
        if config.review.skip_rereview_paths or config.review.later_push_min_severity:
            changed_since = _changed_since_last_review(client, summaries, pull_request)
        # A re-run on a head marginal already reviewed is deliberate: never skipped.
        new_head = all(r.get("commit_id") != pull_request["head"]["sha"] for r in summaries)
        if (
            new_head
            and changed_since
            and _only_matching(changed_since, config.review.skip_rereview_paths)
        ):
            print(
                "marginal review: skipped, no model call -- every file changed since the "
                "last review matches review.skip_rereview_paths",
                file=sys.stderr,
            )
            # The last review stands: its findings are still what's open.
            in_body = last_body_findings([r.get("body") for r in summaries])
            _publish_verdict(client, config, pr_number, pull_request, in_body)
            return 0

    filenames = [str(file["filename"]) for file in files]
    ignore_paths = config.review.ignore_paths
    reviewed_files = [f for f in files if not is_ignored(str(f["filename"]), ignore_paths)]
    skipped = skipped_files(files, ignore_paths) if reviewer_model is not None else []
    partial_lines = partial_coverage_lines(pull_request, files) if reviewer_model else []
    if any(reason == NO_DIFF_REASON for _, reason in skipped) and not partial_lines:
        # A file with no diff wasn't reviewed: a later push mustn't skip its review.
        partial_lines = [PARTIAL_MARKER]

    try:
        (
            findings,
            dropped,
            redacted_files,
            over_budget,
            knowledge,
            reviewed_hash,
            calls_by_level,
            context_used,
        ) = _review_files(
            client,
            config,
            pull_request,
            reviewed_files,
            review_comments,
            path,
            policies,
            anti_policies,
            repo,
            last_hash,
        )
    except _SamePrompt:
        print("marginal review: same prompt as the last review, no model call", file=sys.stderr)
        # The last review stands: its summary-body findings are still open.
        in_body = last_body_findings([r.get("body") for r in summaries])
        _publish_verdict(client, config, pr_number, pull_request, in_body)
        return 0
    except MissingCredentialsError as exc:
        print(f"marginal review: {exc}", file=sys.stderr)
        return 3
    except ProviderError as exc:
        print(f"marginal review: {exc}", file=sys.stderr)
        return 1

    min_severity = config.review.later_push_min_severity
    if changed_since and min_severity:
        # A later push: a minor finding in code the last review already saw is
        # still posted, but tagged so it doesn't block. Fix loops converge
        # without hiding what each review finds.
        for finding in on_reviewed_code(findings, changed_since, Severity(min_severity)):
            finding._reviewed_before = True
    # Without a model call nothing was reviewed, so there's no verdict to give.
    reviewed = reviewer_model is not None and bool(reviewed_files) and over_budget is None
    fail_on = Severity(config.review.fail_on) if config.review.fail_on else None
    if reviewer_model is None:
        heading = NO_REVIEWER_HEADING
    elif over_budget is not None:
        heading = BUDGET_HEADING
    elif not files:
        heading = "⏭️ Nothing to review: no files changed"
    elif len(skipped) == len(files):
        heading = "⏭️ Nothing to review: every changed file was skipped"
    else:
        heading = None  # the verdict, once marginal knows which findings are new
    notes = (
        (NO_REVIEWER_LINES if reviewer_model is None else [])
        + config_change_lines(filenames, base_sha)
        + budget_warning_lines(over_budget)
        + redaction_warning_lines(redacted_files)
        + partial_lines
    )
    # What the PR changed, not what GitHub returned: it stops at 3000 files.
    changed = pull_request.get("changed_files")
    total = max(changed, len(files)) if isinstance(changed, int) else len(files)
    summary = _Summary(
        heading=heading,
        fail_on=fail_on,
        notes=notes,
        coverage=coverage_lines(calls_by_level, skipped, total) if over_budget is None else [],
        read=(len(files) - len(skipped), total),
        context=context_lines(context_used) if heading is None else [],
    )
    if output_format == "text":
        print(
            "\n".join(
                [summary_heading(heading or verdict_text(findings, fail_on))]
                # With no PR, nothing else names what was compared.
                + (_compared_line(pull_request, filenames) if pr_number is None else [])
                + [line for f in findings for line in finding_lines(f)]
                # Hidden markers are for GitHub, not the terminal.
                + [line for line in notes if not line.startswith("<!--")]
                + summary.coverage
                + summary.context
            )
        )

    patches = {str(file["filename"]): file.get("patch") for file in files}
    recheck: LevelCall | None = None
    comment_posted = False
    verdict = None
    if comment:
        fixed_ids: set[object] = set()
        before = usage()
        # Each later push re-checks what marginal flagged before, ahead of
        # posting, so a new finding isn't taken for a repeat of one this push
        # fixed. Only a resolved finding gets anything posted.
        if summaries and reviewed:
            fixed_ids = _close_resolved_findings(
                client,
                reviewer_model,
                config.review.max_prompt_tokens,
                pr_number,
                files,
                review_comments,
                str(pull_request["head"]["sha"]),
            )
            recheck = LevelCall(
                "recheck", reviewer_model, "low", [], usage=_usage_since(before, usage())
            )
        # The PR's cost so far is in the summary with the highest model-call
        # count: the count is a running total (each run writes the highest
        # count + 1), always written in the same edit as the cost.
        latest = max(reversed([r.get("body") for r in summaries]), key=calls_in, default=None)
        this_run = run_totals(calls_by_level + ([recheck] if recheck else []))
        cost_so_far = add_cost(usage_in(latest), this_run)
        try:
            comment_posted, already_reviewed, in_body = _post_review(
                client,
                pr_number,
                pull_request,
                findings,
                summary,
                review_comments,
                patches,
                summaries=summaries,
                calls=calls + 1 if reviewed else None,
                over_budget=over_budget is not None,
                knowledge=knowledge,
                prompt_hash=reviewed_hash,
                fixed_ids=fixed_ids,
                cost_so_far=cost_so_far,
                this_run=new_run(calls + 1, this_run, posted=True) if this_run else None,
            )
        except GitHubError as exc:
            print(f"marginal review: {exc}", file=sys.stderr)
            return 1
        if over_budget is not None:
            # The model didn't review this push: the last review's record stands.
            in_body = last_body_findings([r.get("body") for r in summaries])
        if config.permissions.write.labels:
            _update_labels(client, pr_number, pull_request, findings, dropped, reviewed=reviewed)
        verdict = _publish_verdict(
            client,
            config,
            pr_number,
            pull_request,
            in_body,
            output_format,
            unreviewed="over review.max_prompt_tokens" if over_budget is not None else None,
        )

    if output_format == "json":
        result = build_json_result(
            repo,
            pr_number,
            pull_request,
            filenames,
            findings,
            redacted_files,
            comment_posted=comment_posted,
            prompt_over_budget=over_budget is not None,
            dropped=dropped,
            patches=patches,
            knowledge=knowledge,
        )
        # Summed over every model call above: findings, its retry, the re-check.
        model = f"{reviewer_model.provider}:{reviewer_model.model}" if reviewer_model else None
        result["usage"] = {"model": model, **usage()}
        # None when a call has no price: a partial sum would understate it.
        spent, unpriced = total_usd(run_totals(calls_by_level + ([recheck] if recheck else [])))
        result["cost_usd"] = None if unpriced else spent
        # The same calls by model and effort, so a cost can be broken down.
        result["levels"] = [call.as_dict() for call in calls_by_level] + (
            [recheck.as_dict()] if recheck is not None else []
        )
        if verdict is not None:
            result["verdict"] = verdict.as_dict()
        print(json.dumps(result, indent=2))

    return 0


def _load_rules(
    client: GitHubClient,
    pull_request: dict[str, object],
    path: str,
    provider: str | None = None,
    model: str | None = None,
) -> tuple[MarginalConfig, str | None, list[tuple[str, str]], list[tuple[str, str]]]:
    """The config with `provider`/`model` overriding its reviewer, the base
    commit it came from, and its policies and anti-policies, which are only
    read when a reviewer model will use them."""
    config, base_sha = load_base_config(client, pull_request, path)
    config = _override_reviewer(config, provider, model)
    if config.models.get("reviewer") is None:
        return config, base_sha, [], []
    policies = load_base_policies(client, base_sha, path, config.policies)
    anti_policies = load_base_policies(client, base_sha, path, config.anti_policies)
    return config, base_sha, policies, anti_policies


def _override_reviewer(
    config: MarginalConfig, provider: str | None, model: str | None
) -> MarginalConfig:
    """`config` with `models.reviewer`'s provider and/or model replaced, and
    `review.levels` cleared.

    A model ID belongs to its provider, so the configured one carries over to
    a new provider only from `anthropic` to `claude-code`, which runs the same
    Claude models. Raises `ConfigError` when the model can't be filled in.
    """
    if provider is None and model is None:
        return config
    current = config.models.get("reviewer")
    if current is None and provider is None:
        raise ConfigError("--model needs --provider: .marginal/config.yaml sets no models.reviewer")
    same_provider = current is not None and provider in (None, current.provider)
    carries_model = same_provider or (
        current is not None and (current.provider, provider) == ("anthropic", "claude-code")
    )
    if model is None and not carries_model:
        configured = "no models.reviewer" if current is None else f"a {current.provider} model"
        raise ConfigError(
            f"--provider {provider} needs --model: .marginal/config.yaml sets {configured}"
        )
    reviewer = ModelSpec(
        provider=provider or current.provider,
        model=model or current.model,
        # A base URL belongs to the configured provider's server, not a new one.
        base_url=current.base_url if same_provider else None,
    )
    # An override is for trying one model, so every file goes to it.
    review = config.review.model_copy(update={"levels": ReviewLevels()})
    return config.model_copy(
        update={"models": {**config.models, "reviewer": reviewer}, "review": review}
    )


def _why_sources(
    client: GitHubClient | LocalCheckout,
    pull_request: dict[str, object],
    replies: list[ReplyThread],
) -> dict[str, str]:
    """What people wrote about the change, by `Knowledge.why_from` source. A
    source that can't be read is left out: knowledge is a side output."""
    sources = {"reply": "\n\n".join(r for thread in replies for r in thread.replies)}
    base, head = str(pull_request["base"]["sha"]), str(pull_request["head"]["sha"])
    number = pull_request.get("number")
    body = str(pull_request.get("body") or "")
    reads: dict[str, Callable[[], str]]
    if isinstance(client, LocalCheckout):
        local = client
        reads = {"commit": lambda: commit_text(local.commit_messages(base, head))}
    else:
        github = client
        reads = {
            "pr_body": lambda: f"{pull_request.get('title') or ''}\n\n{body}",
            "commit": lambda: commit_text(
                str((c.get("commit") or {}).get("message") or "")
                for c in (
                    github.list_pull_request_commits(int(str(number))) if number is not None else []
                )
            ),
        }
        # One read each, so an issue that's gone doesn't cost the ones that aren't.
        for n in linked_issues(body):
            reads[f"issue #{n}"] = lambda n=n: _issue_text(n, github.get_issue(n))
    issues = []
    for name, read in reads.items():
        try:
            if name.startswith("issue"):
                issues.append(read())
            else:
                sources[name] = read()
        except GitHubError as exc:
            print(
                f"marginal review: warning: couldn't read the {name} for knowledge: {exc}",
                file=sys.stderr,
            )
    sources["issue"] = "\n\n".join(issues)
    return sources


def _issue_text(number: int, issue: dict[str, object]) -> str:
    return f"#{number} {issue.get('title') or ''}\n{issue.get('body') or ''}"


def _review_files(
    client: GitHubClient,
    config: MarginalConfig,
    pull_request: dict[str, object],
    files: list[dict[str, object]],
    review_comments: list[dict[str, object]],
    path: str,
    policies: list[tuple[str, str]],
    anti_policies: list[tuple[str, str]],
    repo: str,
    last_prompt_hash: str | None = None,
) -> tuple[
    list[Finding],
    list[Decision],
    list[str],
    PromptOverBudget | None,
    list[Knowledge],
    str | None,
    list[LevelCall],
    ContextUsed,
]:
    """Have the reviewer model review `files`, routed by `review.levels`,
    then check what it found.

    Returns the findings to post, the dropped ones with their reason, the
    files whose diff had a likely secret redacted, the over-budget error if
    the prompt was too big to send, the business knowledge whose quote
    was found in the diff, the hash of the prompts the models were given,
    the model calls by level, and the summary of extra context included.
    Nothing happens without a reviewer model or when every changed file is
    ignored. Raises `ProviderError`, or `_SamePrompt` when the prompt hashes
    to `last_prompt_hash`.
    """
    reviewer_model = config.models.get("reviewer")
    if reviewer_model is None or not files:
        return [], [], [], None, [], None, [], ContextUsed()
    redacted = redact_patches(files)
    redacted_files = redacted_filenames(redacted)
    graph, graph_context = graph_and_context(
        path,
        files,
        enabled=config.context.code_graph,
        scip_index=config.context.scip_index,
        compare=client.get_compare_files,
    )
    calls = level_calls(redacted, config.review.levels, config.models, graph, graph_context)
    try:
        accepted = load_accepted(
            client,
            str(pull_request["base"]["sha"]),
            repo,
            [str(file["filename"]) for file in files],
        )
    except GitHubError as exc:  # optional context: review without it
        print(
            f"marginal review: warning: couldn't read {KNOWLEDGE_DIR}, reviewing without it: {exc}",
            file=sys.stderr,
        )
        accepted = []
    if accepted:
        print(
            f"marginal review: loaded {len(accepted)} accepted rule(s) and decision(s) "
            f"from {KNOWLEDGE_DIR}",
            file=sys.stderr,
        )
    changes = dependency_changes(redacted, path) if config.dependencies.check else []
    if changes:
        print(
            f"marginal review: checking {len(changes)} added or bumped dependenc(ies)",
            file=sys.stderr,
        )
    dependency_issues = dependency_findings(changes, config.dependencies.internal)
    # Checked against what the model was shown: the (redacted) diff and the
    # caller and callee context, plus the rest of each file from the checkout.
    context = build_graph_context_section(graph_context, path) or ""
    callees = build_callees_section(redacted, graph, graph_context, path) or ""
    bumps = bumps_section(changes, path, config.dependencies.internal)
    # A bump's trigger names the API its release notes changed (`getheaders()`),
    # which the model was shown there, not in the diff.
    view = CodeView(path, redacted, f"{context}\n{callees}\n{bumps}")
    replies = maintainer_replies(review_comments)
    sources = _why_sources(client, pull_request, replies) if config.proposals.enabled else {}
    try:
        found, found_knowledge, reviewed_hash, context_used = asyncio.run(
            _generate_findings(
                calls,
                reviewer_model,
                policies,
                graph_context,
                path,
                replies,
                max_prompt_tokens=config.review.max_prompt_tokens,
                anti_policies=anti_policies,
                ci_conclusion=read_ci_conclusion(
                    client, config.permissions, str(pull_request["head"]["sha"])
                ),
                knowledge=config.proposals.enabled,
                accepted=accepted,
                why=why_section(sources),
                dependency_note=checked_note(changes),
                dependencies=bumps,
                last_prompt_hash=last_prompt_hash,
                # The model and post-processing settings change the result too.
                settings=config.model_dump_json(exclude={"context": {"git_history"}}),
                graph=graph,
                tone=config.review.tone,
            )
        )
    except PromptOverBudget as exc:
        print(
            f"marginal review: skipped generating findings: {exc} -- raise the cap in "
            ".marginal/config.yaml or split the PR to review it",
            file=sys.stderr,
        )
        # The dependency checks need no model, so they still post.
        decisions = decide(dependency_issues, view, max_comments=config.review.max_comments)
        # No model was called, so there are no calls to report.
        return (
            [d.finding for d in decisions if d.posted],
            [],
            redacted_files,
            exc,
            [],
            None,
            [],
            ContextUsed(),
        )
    if context_used.dropped:
        print(
            f"marginal review: left out {', '.join(context_used.dropped)} to stay under "
            "review.max_prompt_tokens",
            file=sys.stderr,
        )

    # A cited id the prompt didn't list would count a citation that never happened.
    listed = {claim.id for claim in accepted}
    for finding in found:
        if finding.cites not in listed:
            finding.cites = ""
    quoted = [
        k
        for k in found_knowledge
        if config.proposals.enabled
        and view.has_quote(k.evidence.file, k.evidence.line, k.evidence.quote)
    ]
    knowledge = [k for k in quoted if has_stated_why(k, sources)]
    if len(knowledge) < len(quoted):
        print(
            f"marginal review: left out {len(quoted) - len(knowledge)} rule(s) or "
            "decision(s) with no reason written down for them",
            file=sys.stderr,
        )
    # decide() sorts by severity; on a tie the code findings, listed first, win a slot.
    findings = [*found, *dependency_issues]
    if not findings:
        return [], [], redacted_files, None, knowledge, reviewed_hash, calls, context_used
    decisions = decide(findings, view, max_comments=config.review.max_comments)
    dropped = [d for d in decisions if not d.posted]
    if dropped:
        reasons = Counter(d.reason for d in dropped)
        print(
            f"marginal review: dropped {len(dropped)} finding(s): "
            + ", ".join(f"{count} {reason}" for reason, count in reasons.most_common()),
            file=sys.stderr,
        )
    return (
        [d.finding for d in decisions if d.posted],
        dropped,
        redacted_files,
        None,
        knowledge,
        reviewed_hash,
        calls,
        context_used,
    )


def _compared_line(pull_request: dict[str, object], filenames: list[str]) -> list[str]:
    """`repo base...head · N files changed`, for a review of two commits."""
    repo = pull_request["base"]["repo"]["full_name"]
    base, head = str(pull_request["base"]["sha"])[:7], str(pull_request["head"]["sha"])[:7]
    noun = "file" if len(filenames) == 1 else "files"
    return ["", f"**{repo} {base}...{head}** · {len(filenames)} {noun} changed"]


@dataclass(frozen=True)
class _Summary:
    """What the posted summary says besides its findings."""

    # Set when nothing was reviewed; otherwise the heading is the verdict.
    heading: str | None
    fail_on: Severity | None
    notes: list[str]
    coverage: list[str]
    # Files the model read, of all the PR changed.
    read: tuple[int, int]
    context: list[str] = field(default_factory=list)


def _post_review(
    client: GitHubClient,
    pr_number: int,
    pull_request: dict[str, object],
    findings: list[Finding],
    summary: _Summary,
    review_comments: list[dict[str, object]],
    patches: dict[str, str | None],
    *,
    summaries: list[dict[str, object]],
    calls: int | None,
    over_budget: bool,
    knowledge: list[Knowledge] | None = None,
    prompt_hash: str | None = None,
    fixed_ids: set[object] | None = None,
    cost_so_far: Totals | None = None,
    this_run: Run | None = None,
) -> tuple[bool, bool, list[OpenFinding]]:
    """Post the review, leaving out findings already posted on this PR.

    Posts nothing when there's nothing new and marginal already reviewed the
    PR, unless the prompt was over budget. Returns whether it posted, whether
    marginal had reviewed this PR before, and the findings that have no
    thread (posted in the summary body, now or earlier), which the summary
    records for the verdict. A finding resolved as fixed (`fixed_ids`, by
    this run's re-check, or by an earlier one) no longer counts as posted; a
    dismissed one still does. `cost_so_far`, the PR's model calls with this
    run's, goes in the summary's cost footer, with `this_run`, this
    run's round, as the summary's own review. Raises `GitHubError`.
    """
    # Read just before posting: the model call can take a while, and a run
    # that overlapped this one may have posted since.
    reviews = client.list_reviews(pr_number)
    # A fixed finding is about code that changed, so it can't hide a new one
    # next to it. A dismissed one (a person's reply, or resolved by hand)
    # still does, or the model's repeat of it would be posted every push.
    fixed = set(fixed_ids or ()) | {
        c.get("in_reply_to_id")
        for c in review_comments
        if RESOLVED_MARKER in str(c.get("body") or "")
        and not DISMISSAL_REPLY.match(str(c.get("body") or ""))
    }
    review_comments = [c for c in review_comments if c.get("id") not in fixed]
    posted = posted_fingerprints(
        [review.get("body") for review in reviews] + [c.get("body") for c in review_comments]
    )
    posted |= current_fingerprints(review_comments, patches)
    new_findings = [f for f in findings if not nearby_fingerprints_of(f, patches) & posted]
    # A finding has a thread if an inline comment already holds it, or it's
    # new and anchorable, so it's posted inline now; where it landed first
    # matters, not whether it could be anchored today.
    inline = posted_fingerprints([c.get("body") for c in review_comments])
    inline |= current_fingerprints(review_comments, patches)
    posted_inline = {id(f) for f in new_findings if anchorable(f, patches)}
    # One with no line in the diff gets a thread on its whole file instead of
    # a summary entry, as long as the file is in the PR.
    on_file = _post_file_comments(
        client,
        pr_number,
        str(pull_request["head"]["sha"]),
        [f for f in new_findings if id(f) not in posted_inline and f.file in patches],
        patches,
    )
    posted_inline |= on_file
    in_body = [
        (f.severity, finding_tag(f))
        for f in findings
        if id(f) not in posted_inline and not nearby_fingerprints_of(f, patches) & inline
    ]
    if len(new_findings) < len(findings):
        print(
            f"marginal review: skipped {len(findings) - len(new_findings)} finding(s) "
            "matching one already posted on this PR (same file and severity, same or "
            "neighbouring line)",
            file=sys.stderr,
        )
    # Only trusted summaries: a pasted heading mustn't pass for marginal's first review.
    already_reviewed = bool(summaries)
    if not (new_findings or not already_reviewed or over_budget):
        print(
            "marginal review: nothing new since marginal's last review on this PR, "
            "so nothing was posted",
            file=sys.stderr,
        )
        if calls:
            _record_calls(
                client,
                pr_number,
                summaries,
                calls,
                prompt_hash,
                in_body,
                cost_so_far or {},
                this_run and this_run | {"posted": False},
            )
        return False, already_reviewed, in_body
    already_posted = len(findings) - len(new_findings)
    # Over everything found: one flagged on an earlier push still blocks.
    heading = summary.heading or verdict_text(
        findings, summary.fail_on, already_posted=already_posted
    )
    # One GitHub took no comment for: its full text goes in the summary.
    unattached = [f for f in new_findings if id(f) not in posted_inline]
    body = "\n".join(
        # Findings first; notes, then what was read, below them.
        [summary_heading(heading)]
        + findings_table(new_findings, pull_request, posted_inline, on_file)
        # A set heading (nothing reviewed, every file skipped) already says what was read.
        + (read_sentence(*summary.read) if not (findings or summary.heading) else [])
        + [
            line
            for f in unattached
            for line in [
                "",
                f"<details><summary>{summary_badge(f)}: full finding</summary>",
                # The summary line is its badge; inside, the message and why.
                "",
                f.message,
                *why_lines(f),
                "",
                fingerprint_marker(fingerprint_of(f, patches)),
                *([by_marker(f.by)] if f.by else []),
                "</details>",
            ]
        ]
        + summary.notes
        + summary.coverage
        + summary.context
        # Hidden: the knowledge proposal a merged PR posts reads it back.
        + ([knowledge_marker(knowledge)] if knowledge else [])
        # Hidden: the next push compares its prompt with this one.
        + ([prompt_marker(prompt_hash)] if prompt_hash else [])
        + ([calls_marker(calls)] if calls else [])
    )
    if calls:
        body = with_body_marker(body, in_body)
    body = "\n".join(
        [
            body,
            *cost_block(cost_so_far or {}, [this_run] if this_run else []),
            *footer_lines(pull_request),
        ]
    )
    client.create_review(
        pr_number,
        body,
        event="COMMENT",
        comments=build_inline_comments(
            [f for f in new_findings if anchorable(f, patches)], patches
        ),
    )
    return True, already_reviewed, in_body


def _post_file_comments(
    client: GitHubClient,
    pr_number: int,
    head_sha: str,
    findings: list[Finding],
    patches: dict[str, str | None],
) -> set[int]:
    """Post each of `findings` as a comment on its whole file; the ids of the
    ones posted. One GitHub refuses stays out, so it goes in the summary."""
    posted = set()
    for finding in findings:
        try:
            # On the whole file, its badge still names its line, if it has one.
            body = comment_body(finding, patches, with_location=finding.line is not None)
            client.create_file_comment(pr_number, body, head_sha, finding.file)
        except GitHubError as error:
            print(
                f"marginal review: couldn't post a finding on {finding.file} ({error}), "
                "so it's in the summary",
                file=sys.stderr,
            )
            continue
        posted.add(id(finding))
    return posted


def _record_calls(
    client: GitHubClient,
    pr_number: int,
    summaries: list[dict[str, object]],
    calls: int,
    digest: str | None,
    in_body: list[OpenFinding],
    cost_so_far: Totals,
    this_run: Run | None = None,
) -> None:
    """Write the model-review count, the reviewed prompt's hash and the PR's
    cost so far into marginal's newest summary this token can edit, for a run
    that posted nothing; one a writer posted with their own token can't be. Best-effort:
    if none can, the limit only counts low and the next same push reviews again."""
    error: GitHubError | None = None
    for review in reversed(summaries):
        if review.get("id") is None:
            continue
        try:
            client.update_review(
                pr_number,
                int(review["id"]),
                with_cost(
                    with_body_marker(
                        with_prompt_marker(
                            with_calls_marker(str(review.get("body") or ""), calls), digest
                        ),
                        in_body,
                    ),
                    cost_so_far,
                    this_run,
                ),
            )
            return
        except GitHubError as exc:
            error = exc
    if error is not None:
        print(f"marginal review: couldn't record the review count: {error}", file=sys.stderr)


def _at_review_limit(
    client: GitHubClient,
    pr_number: int,
    reviews: list[dict[str, object]],
    calls: int,
    max_reviews: int,
    trusted: Callable[[dict[str, object]], bool],
) -> bool:
    """Whether the model already reviewed this PR `max_reviews` times
    (`calls`), counting runs that posted nothing.

    At the limit, posts the limit notice unless an earlier run already did,
    and says so on stderr either way. Raises `GitHubError`.
    """
    if calls < max_reviews:
        return False
    print(
        f"marginal review: skipped, no model called -- marginal already reviewed this PR "
        f"{calls} time(s), at review.max_reviews_per_pr ({max_reviews})",
        file=sys.stderr,
    )
    marker = review_limit_marker(max_reviews)
    if not any(marker in (r.get("body") or "") and trusted(r) for r in reviews):
        client.create_review(pr_number, review_limit_notice(max_reviews), event="COMMENT")
    return True


def _update_labels(
    client: GitHubClient,
    pr_number: int,
    pull_request: dict[str, object],
    findings: list[Finding],
    dropped: list[Decision],
    *,
    reviewed: bool,
) -> None:
    """Add a `marginal:<severity>` label per severity found, and remove the
    ones no finding earns any more. Labels only add triage signal, so failing
    to add or remove one never fails the review."""
    wanted = severity_labels(findings)
    if wanted:
        try:
            client.add_labels(pr_number, wanted)
        except GitHubError as exc:
            print(f"marginal review: couldn't add labels: {exc}", file=sys.stderr)
    # Without a review there are no current findings to judge a label by,
    # and a finding capped by `review.max_comments` is still there.
    if reviewed:
        capped = [d.finding for d in dropped if d.reason == OVER_MAX_COMMENTS]
        kept = severity_labels(findings + capped)
        for name in stale_severity_labels(pull_request, kept):
            try:
                client.remove_label(pr_number, name)
            except GitHubError as exc:
                print(f"marginal review: couldn't remove label {name}: {exc}", file=sys.stderr)


# GitHub's compare API lists at most this many files, without paging.
_COMPARE_FILE_LIMIT = 300


def _changed_since_last_review(
    client: GitHubClient, summaries: list[dict[str, object]], pull_request: dict[str, object]
) -> list[dict[str, object]] | None:
    """The files changed since the last commit before the head that marginal
    reviewed with a model call (its summary has a review count) and in full.
    A re-run on the head compares from there too. A summary from a run that
    never reached the model (over budget), or that saw only part of the diff,
    isn't a baseline: code it didn't see wasn't reviewed before. `None` with no such
    commit, or a comparison that can't be read, is empty or is cut off: then
    nothing is skipped or tagged."""
    head = str(pull_request["head"]["sha"])
    last = next(
        (
            r.get("commit_id")
            for r in reversed(summaries)
            if calls_in(r.get("body"))
            and r.get("commit_id") not in (None, head)
            and not _partial(r.get("body"))
        ),
        None,
    )
    if not last:
        return None
    try:
        changed = client.get_compare_files(str(last), head)
    except GitHubError:
        return None
    return changed if 0 < len(changed) < _COMPARE_FILE_LIMIT else None


def _partial(body: object) -> bool:
    """Whether a summary says its review left part of the diff out."""
    text = str(body or "")
    # The wording is how summaries before 0.7.0 said so.
    # On its own line: a finding's text folded into the summary can quote the marker.
    return PARTIAL_MARKER in text.splitlines() or INCOMPLETE_COVERAGE in text or NO_DIFF in text


def _only_matching(changed: list[dict[str, object]], patterns: list[str]) -> bool:
    """Whether every file in `changed` matches `patterns`. A rename counts by
    both paths: moving code into `docs/` still needs a review."""
    paths = [str(p) for f in changed for p in (f["filename"], f.get("previous_filename")) if p]
    return bool(patterns) and all(is_ignored(p, patterns) for p in paths)


def _publish_verdict(
    client: GitHubClient,
    config: MarginalConfig,
    pr_number: int,
    pull_request: dict[str, object],
    in_body: list[OpenFinding] | None,
    output_format: OutputFormat = "text",
    *,
    unreviewed: str | None = None,
    skipped: bool = False,
) -> Verdict | None:
    """Work out what's still open on the PR -- marginal's unresolved threads
    plus `in_body`, or what the last review recorded when it's `None` -- and
    publish it: a `marginal` check run with
    `permissions.write.checks`, and `$GITHUB_OUTPUT` lines in GitHub Actions.
    Best-effort: a failure only logs a line to stderr. Reads the PR's
    threads again, so only when something uses the verdict."""
    output_path = os.environ.get("GITHUB_OUTPUT")
    if not (config.permissions.write.checks or output_path or output_format == "json"):
        return None
    try:
        found = open_thread_findings(
            client.list_review_comments(pr_number), client.list_review_threads(pr_number)
        )
        if in_body is None:
            trusted = trusted_author(client)
            in_body = last_body_findings(
                [
                    r.get("body")
                    for r in client.list_reviews(pr_number)
                    if is_review_summary(r.get("body")) and trusted(r)
                ]
            )
    except GitHubError as exc:
        print(f"marginal review: couldn't work out the verdict: {exc}", file=sys.stderr)
        return None
    fail_on = Severity(config.review.fail_on) if config.review.fail_on else None
    verdict = build_verdict(found + in_body, fail_on, unreviewed=unreviewed, skipped=skipped)
    if config.permissions.write.checks:
        try:
            client.create_check_run(
                str(pull_request["head"]["sha"]), verdict.conclusion, check_output(verdict)
            )
        except GitHubError as exc:
            print(f"marginal review: couldn't post the check run: {exc}", file=sys.stderr)
    if output_path:
        try:
            with open(output_path, "a") as output:
                output.write(step_outputs(verdict))
        except OSError as exc:
            print(f"marginal review: couldn't write step outputs: {exc}", file=sys.stderr)
    return verdict


def _skip_reason(review: ReviewConfig, pull_request: dict[str, object]) -> str | None:
    """Why `--comment` should post nothing for `pull_request`, or `None`."""
    if not review.enabled:
        return "review.enabled is false"
    if review.skip_drafts and pull_request.get("draft"):
        return "the PR is a draft (review.skip_drafts)"
    # The knowledge PR holds claims for people to triage, not code. Only this
    # repo's own branch: a fork can't dodge review by naming one the same.
    head = pull_request.get("head") or {}
    base_repo = ((pull_request.get("base") or {}).get("repo") or {}).get("full_name")
    if (
        head.get("ref") == KNOWLEDGE_BRANCH
        and base_repo
        and ((head.get("repo") or {}).get("full_name") == base_repo)
    ):
        return "it's marginal's knowledge PR: claims to triage (marginal ui), not code"
    user = pull_request.get("user") or {}
    if review.skip_bots and user.get("type") == "Bot":
        return f"the PR was opened by a bot, {user.get('login')} (review.skip_bots)"
    # GitHub label names are case-insensitive.
    labels = {label["name"].casefold() for label in pull_request.get("labels") or []}
    for label in review.skip_labels:
        if label.casefold() in labels:
            return f"the PR has the `{label}` label (review.skip_labels)"
    return None


def _close_resolved_findings(
    client: GitHubClient,
    model_spec: ModelSpec,
    max_prompt_tokens: int,
    pr_number: int,
    files: list[dict[str, object]],
    review_comments: list[dict[str, object]],
    head_sha: str,
) -> set[object]:
    """Best-effort `marginal compact --comment` for a re-review: logs one line
    to stderr and never fails the review or touches stdout. Returns the ids of
    the findings it resolved as fixed (not dismissed)."""
    try:
        findings, verdicts = close_resolved_findings(
            client,
            model_spec,
            pr_number,
            files,
            review_comments,
            client.list_review_threads(pr_number),
            client.list_issue_comments(pr_number),
            max_prompt_tokens=max_prompt_tokens,
            head_sha=head_sha,
            post=True,
            log_prefix="marginal review",
        )
    except (CompactSkipped, ProviderError, GitHubError) as exc:
        print(f"marginal review: couldn't re-check earlier findings: {exc}", file=sys.stderr)
        return set()
    if findings:
        resolved = sum(1 for v in verdicts.values() if is_closed(v))
        print(
            f"marginal review: re-checked {len(findings)} earlier finding(s): "
            f"{resolved} resolved, {len(findings) - resolved} still open",
            file=sys.stderr,
        )
    return {i for i, v in verdicts.items() if not v.still_applies and v.dismissed_by is None}


async def _generate_findings(
    calls: list[LevelCall],
    reviewer: ModelSpec,
    policies: list[tuple[str, str]],
    graph_context: list[ChangedDefinition],
    repo_root: str,
    replies: list[ReplyThread],
    *,
    max_prompt_tokens: int,
    anti_policies: list[tuple[str, str]] | None = None,
    ci_conclusion: str | None = None,
    knowledge: bool = False,
    accepted: list[AcceptedClaim] | None = None,
    dependencies: str = "",
    dependency_note: str = "",
    last_prompt_hash: str | None = None,
    settings: str = "",
    why: str | None = None,
    graph: SymbolGraph | None = None,
    tone: ReviewTone | str = ReviewTone.CONCISE,
) -> tuple[list[Finding], list[Knowledge], str, ContextUsed]:
    """Generate unvalidated `Finding`s, and any business `Knowledge` the diff
    states, with one model call per level in `calls` (deepest first), each
    over its own files' diffs and their `graph_context`, plus `policies`,
    maintainer `replies`, `anti_policies`, the triggering CI run's
    `ci_conclusion`, the team's `accepted` rules and decisions, and `why`,
    what people wrote about the change, and the definitions from `graph` its
    files' added lines call. When the review is split, each level also gets
    a map of the other levels' files, with calls from `graph`, and a finding
    a level reports in another level's diff is left out.

    Returns them with the hash of every prompt together and the summary of
    extra context included (including `dropped`, the sections left out to fit
    `max_prompt_tokens` in `DROPPABLE_CONTEXT` order). Each call records
    its token usage, and a level whose call fails with a `ProviderError`
    gets its `error` set and its prompt sent to `models.reviewer` in one
    more call, appended to `calls`. Raises `PromptOverBudget` without
    touching a provider if the prompts are still estimated over
    `max_prompt_tokens` with all of it left out, `_SamePrompt` if the prompts hash to
    `last_prompt_hash`, and `ProviderError` if the `standard` call fails.
    The checks run on the final prompt strings, so every section the builder
    adds counts toward them.
    """
    # Release notes go with the deepest call: a bump's callers can be anywhere.
    deepest = calls[0]
    hunks = {
        str(f["filename"]): _hunk_ranges(str(f.get("patch", ""))) for c in calls for f in c.files
    }
    reviewed = len(hunks)
    split = len(calls) > 1

    def build(call: LevelCall, dropped: list[str]) -> tuple[str, set[str], set[str], set[str]]:
        names = {str(f["filename"]) for f in call.files}
        others = [f for c in calls if c is not call for f in c.files]
        notes = dependencies if call is deepest and RELEASE_NOTES not in dropped else ""
        # The note stays when the notes are dropped, so the model never repeats a check.
        section = "\n\n".join(filter(None, [dependency_note, notes]))
        call_graph = (
            [] if CALLERS in dropped else [d for d in graph_context if d.definition.file in names]
        )
        callers_text, callers_shown = graph_context_section(call_graph, repo_root)
        callees_text, callees_shown = (
            (None, set())
            if CALLEES in dropped
            else callees_section(call.files, graph, graph_context, repo_root)
        )
        enclosing_text, enclosing_shown = (
            (None, set())
            if ENCLOSING in dropped
            else enclosing_section(call.files, graph_context, repo_root)
        )
        prompt = build_finding_prompt(
            call.files,
            policies,
            [],
            repo_root,
            replies,
            anti_policies,
            ci_conclusion,
            knowledge,
            accepted,
            section,
            None if WHY in dropped else why,
            build_pr_map_section(
                call.files, [] if PR_MAP in dropped else others, graph, graph_context, repo_root
            ),
            callees=callees_text,
            enclosing=enclosing_text,
            callers=callers_text,
            tone=tone,
        )
        return prompt, callers_shown, callees_shown, enclosing_shown

    # The budget bounds the whole review, so every level's prompt counts toward it.
    # Each level is asked for knowledge about its own files, so each sees what
    # people wrote (capped in `why_section`); release notes go to the deepest.
    left_out: list[str] = []
    built = [build(c, left_out) for c in calls]
    prompts = [p for p, *_ in built]
    estimated_tokens = sum(map(estimate_tokens, prompts))
    for section in DROPPABLE_CONTEXT:
        if estimated_tokens <= max_prompt_tokens:
            break
        trimmed = [build(c, [*left_out, section]) for c in calls]
        trimmed_prompts = [p for p, *_ in trimmed]
        # A section this review doesn't have isn't counted as left out.
        if trimmed_prompts != prompts:
            left_out.append(section)
            built = trimmed
            prompts = trimmed_prompts
            estimated_tokens = sum(map(estimate_tokens, prompts))
    if estimated_tokens > max_prompt_tokens:
        what = "review prompt is" if len(calls) == 1 else f"{len(calls)} review prompts are"
        raise PromptOverBudget(
            f"the {what} an estimated {estimated_tokens:,} tokens, over "
            f"review.max_prompt_tokens ({max_prompt_tokens:,}), so no model was called"
        )
    # One call hashes as it always has, so an unrouted review keeps its hash.
    digest = prompt_hash(
        f"{settings}\n{prompts[0]}"
        if len(calls) == 1
        else settings + "".join(f"\n{c.level}\n{p}" for c, p in zip(calls, prompts, strict=True))
    )
    # The model would see exactly what it saw last time: nothing new to review.
    if digest == last_prompt_hash:
        raise _SamePrompt
    context_used = ContextUsed(
        callers=len({k for _, c, _, _ in built for k in c}),
        callees=len({k for _, _, c, _ in built for k in c}),
        enclosing=len({k for _, _, _, e in built for k in e}),
        accepted=len(accepted or ()),
        dropped=tuple(left_out),
    )

    # Each call runs as its own task, so it keeps its own usage total.
    outcomes = list(
        await asyncio.gather(*(_call_level(c, p) for c, p in zip(calls, prompts, strict=True)))
    )
    for call in calls:
        record_usage(call.usage)
    # A failed standard call fails the review: don't pay for fallbacks first.
    for call, outcome in zip(calls, outcomes, strict=True):
        if call.level == STANDARD and isinstance(outcome, ProviderError):
            raise outcome
    failed = [
        (c, p)
        for c, p, outcome in zip(calls, prompts, outcomes, strict=True)
        if isinstance(outcome, ProviderError)
    ]
    # Each failed level's own prompt, already counted in the budget and
    # carrying its release notes, goes to `models.reviewer` instead.
    fallbacks = [
        LevelCall(STANDARD, reviewer, None, c.files, c.routes, fallback_for=c.level)
        for c, _ in failed
    ]
    outcomes += await asyncio.gather(
        *(_call_level(f, p) for f, (_, p) in zip(fallbacks, failed, strict=True))
    )
    for call in fallbacks:
        record_usage(call.usage)
    calls.extend(fallbacks)
    findings: list[Finding] = []
    found_knowledge: list[Knowledge] = []
    outside = 0
    for call, outcome in zip(calls, outcomes, strict=True):
        if isinstance(outcome, ProviderError):
            if call.level == STANDARD:
                raise outcome
            call.error = str(outcome)
            print(
                f"marginal review: review.levels.{call.level} failed, reviewing its "
                f"{len(call.files)} file(s) with models.reviewer: {outcome}",
                file=sys.stderr,
            )
            continue
        # Another level's diff reaches this one only as the PR map: the level
        # that read those lines judges them. A line outside that diff, shown
        # here as a caller, is one no other level saw, so it stays.
        theirs = hunks.keys() - {str(f["filename"]) for f in call.files}
        for finding in outcome.findings:
            if finding.file in theirs and (
                finding.line is None
                or any(start <= finding.line <= end for start, end in hunks[finding.file])
            ):
                outside += 1
                continue
            finding._by = call.key()
            finding._seen = seen_text(call, reviewed) if split else None
            findings.append(finding)
        found_knowledge += outcome.knowledge
    if outside:
        print(
            f"marginal review: left out {outside} finding(s) a level reported on "
            "lines another level reviewed",
            file=sys.stderr,
        )
    return findings, found_knowledge, digest, context_used


def _usage_since(
    before: dict[str, int | None], after: dict[str, int | None]
) -> dict[str, int | None]:
    """The tokens used between two `usage()` snapshots, None where either doesn't say."""
    return {
        key: None if before[key] is None or after[key] is None else after[key] - before[key]
        for key in after
    }


async def _call_level(call: LevelCall, prompt: str) -> FindingsResponse | ProviderError:
    """Run one level's call, recording its tokens on `call`. Run it as its own
    task: it resets the usage total of the context it runs in. A
    `ProviderError` is returned, not raised, so the other levels finish."""
    reset_usage()
    try:
        provider = get_provider(call.model)
        result = await provider.generate_structured(
            prompt, schema=FindingsResponse, effort=call.effort
        )
        if not isinstance(result, FindingsResponse):
            raise ProviderResponseError(
                f"expected a FindingsResponse from generate_structured, got {type(result).__name__}"
            )
        return result
    except ProviderError as exc:
        return exc
    finally:
        call.usage = usage()
