"""Command entry points."""

from __future__ import annotations

import argparse
import sys
from importlib.metadata import PackageNotFoundError, version
from typing import get_args

from marginal.cli.compact import run_compact
from marginal.cli.doctor import run_doctor
from marginal.cli.findings import run_findings
from marginal.cli.help import run_help
from marginal.cli.init import run_init
from marginal.cli.propose import run_propose
from marginal.cli.review import OutputFormat, run_review
from marginal.cli.stats import run_stats
from marginal.cli.ui import DEFAULT_PORT, run_ui
from marginal.config.loader import reset_deprecation_warnings


def _positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError(f"must be at least 1, got {value}")
    return number


def main(argv: list[str] | None = None) -> int:
    reset_deprecation_warnings()
    parser = argparse.ArgumentParser(prog="marginal")
    try:
        installed = version("marginal-review")
    except PackageNotFoundError:
        # Running from a checkout that isn't pip-installed; don't break every command.
        installed = "unknown"
    parser.add_argument("--version", action="version", version=f"marginal {installed}")
    subparsers = parser.add_subparsers(dest="command", required=True)

    init_parser = subparsers.add_parser("init", help="Scaffold a repository for marginal")
    init_parser.add_argument(
        "path", nargs="?", default=".", help="Target directory (default: current directory)"
    )
    init_parser.add_argument(
        "--force", action="store_true", help="Overwrite existing scaffolded files"
    )
    init_parser.add_argument(
        "--factory",
        action="store_true",
        help="Also add marginal's Claude Code skills (e.g. /marginal-pair); "
        "each runs only when typed",
    )

    review_parser = subparsers.add_parser(
        "review", help="Fetch and summarize a pull request, or the diff between two commits"
    )
    review_parser.add_argument(
        "--repo", help="GitHub repository as owner/name (not needed with --local)"
    )
    review_target = review_parser.add_mutually_exclusive_group(required=True)
    review_target.add_argument("--pr", type=int, dest="pr_number", help="Pull request number")
    review_target.add_argument(
        "--base", help="Base commit SHA; with --head, review base...head instead of a PR"
    )
    review_target.add_argument(
        "--local",
        metavar="REF",
        help="Review the local working tree against where HEAD forked from REF "
        "(e.g. origin/master), using git only: nothing needs to be pushed",
    )
    review_parser.add_argument("--head", help="Head commit SHA, used with --base")
    review_parser.add_argument(
        "--comment", action="store_true", help="Post the summary as a PR comment"
    )
    review_parser.add_argument(
        "--provider",
        help="Review with this provider instead of models.reviewer's, for this run only "
        "(e.g. claude-code, to use your local Claude Code subscription)",
    )
    review_parser.add_argument(
        "--model", help="Review with this model instead of models.reviewer's, for this run only"
    )
    review_parser.add_argument(
        "--format",
        choices=get_args(OutputFormat),
        default="text",
        dest="output_format",
        help="Output format for stdout (default: text)",
    )

    compact_parser = subparsers.add_parser(
        "compact", help="Re-check marginal's open findings and close the stale ones"
    )
    compact_parser.add_argument("--repo", required=True, help="GitHub repository as owner/name")
    compact_parser.add_argument(
        "--pr", type=int, required=True, dest="pr_number", help="Pull request number"
    )
    compact_parser.add_argument(
        "--comment", action="store_true", help="Reply in each resolved finding's thread"
    )

    findings_parser = subparsers.add_parser(
        "findings", help="List marginal's open findings on a PR, for a person or an agent"
    )
    findings_parser.add_argument("--repo", required=True, help="GitHub repository as owner/name")
    findings_parser.add_argument(
        "--pr", type=int, required=True, dest="pr_number", help="Pull request number"
    )
    findings_parser.add_argument(
        "--format",
        choices=["text", "json"],
        default="text",
        dest="output_format",
        help="Output format for stdout (default: text)",
    )

    propose_parser = subparsers.add_parser(
        "propose", help="Show the knowledge a pull request proposes, as one PR comment"
    )
    propose_parser.add_argument("--repo", required=True, help="GitHub repository as owner/name")
    propose_parser.add_argument(
        "--pr", type=int, required=True, dest="pr_number", help="Pull request number"
    )
    propose_parser.add_argument(
        "--comment", action="store_true", help="Post or update the proposal comment on the PR"
    )

    stats_parser = subparsers.add_parser(
        "stats", help="Sum up what happened to marginal's findings across recent PRs"
    )
    stats_parser.add_argument("--repo", required=True, help="GitHub repository as owner/name")
    stats_parser.add_argument(
        "--days",
        type=_positive_int,
        default=30,
        help="PRs updated in this many days (default: 30)",
    )
    stats_parser.add_argument(
        "--pr",
        type=_positive_int,
        dest="pr_number",
        help="Only this PR, with what each of its reviews cost (ignores --days)",
    )
    stats_parser.add_argument(
        "--format",
        choices=["text", "json"],
        default="text",
        dest="output_format",
        help="Output format for stdout (default: text)",
    )

    ui_parser = subparsers.add_parser(
        "ui", help="Open a local web UI to triage the knowledge marginal proposes"
    )
    ui_parser.add_argument(
        "--repo",
        required=True,
        action="append",
        dest="repos",
        help="GitHub repository as owner/name; repeat it to show several",
    )
    ui_parser.add_argument(
        "--port",
        type=_positive_int,
        default=DEFAULT_PORT,
        help=f"Port on 127.0.0.1 (default: {DEFAULT_PORT})",
    )
    ui_parser.add_argument(
        "--days",
        type=_positive_int,
        default=30,
        help="Outcomes cover PRs updated in this many days (default: 30)",
    )
    ui_parser.add_argument(
        "--no-browser", action="store_true", help="Don't open the UI in a browser"
    )

    doctor_parser = subparsers.add_parser(
        "doctor", help="Check config, credentials, and GitHub access before a review"
    )
    doctor_parser.add_argument(
        "--repo", help="GitHub repository as owner/name, to check GITHUB_TOKEN can reach it"
    )

    help_parser = subparsers.add_parser("help", help="Show help for a command")
    help_parser.add_argument(
        "topic", nargs="?", help="Command to show help for (default: top-level usage)"
    )

    args = parser.parse_args(argv)

    if args.command == "help":
        return run_help(parser, subparsers, args.topic)
    if args.command == "compact":
        return run_compact(args.repo, args.pr_number, comment=args.comment)
    if args.command == "findings":
        return run_findings(args.repo, args.pr_number, output_format=args.output_format)
    if args.command == "propose":
        return run_propose(args.repo, args.pr_number, comment=args.comment)
    if args.command == "stats":
        return run_stats(
            args.repo, days=args.days, output_format=args.output_format, pr_number=args.pr_number
        )
    if args.command == "ui":
        return run_ui(args.repos, port=args.port, days=args.days, open_browser=not args.no_browser)
    if args.command == "doctor":
        return run_doctor(args.repo)
    if args.command == "init":
        return run_init(args.path, force=args.force, factory=args.factory)
    if args.command == "review":
        if args.local is None and args.repo is None:
            review_parser.error("--repo is required, except with --local")
        if args.local is None and (args.base is None) != (args.head is None):
            review_parser.error("--base and --head must be given together")
        if args.local is not None and args.head is not None:
            review_parser.error("--head is for --base; --local reviews the working tree")
        if args.pr_number is None and args.comment:
            review_parser.error("--comment needs --pr: there's no pull request to post to")
        return run_review(
            args.repo,
            args.pr_number,
            base=args.base,
            head=args.head,
            comment=args.comment,
            output_format=args.output_format,
            provider=args.provider,
            model=args.model,
            local=args.local,
        )

    parser.error(f"unknown command: {args.command}")
    return 2


if __name__ == "__main__":
    sys.exit(main())
