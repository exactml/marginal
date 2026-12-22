"""The prompts marginal sends the reviewer model.

Instruction text lives in `prompts/*.md`, shipped as package data; the
builders here fold the diff and its context in around it.
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from importlib import resources
from itertools import groupby
from pathlib import Path, PurePosixPath

from marginal.config.schema import ReviewTone
from marginal.context.knowledge import AcceptedClaim
from marginal.graph import CallSite, ChangedDefinition, Definition, SymbolGraph
from marginal.graph.diff import _changed_ranges, _hunk_ranges
from marginal.review.evidence import _new_lines
from marginal.review.redact import redact_secrets
from marginal.review.replies import ReplyThread
from marginal.review.schema import MAX_FINDINGS_PER_REVIEW, MAX_KNOWLEDGE_PER_REVIEW

# Total out-of-diff caller snippets folded into the prompt across every
# changed definition -- bounds the prompt against a definition with a huge
# fan-out, independent of repo size.
MAX_GRAPH_CONTEXT_CALLERS = 10

# Definitions the diff's added lines call, shown with their signature and
# the first `_CALLEE_BODY_LINES` lines of their body.
MAX_GRAPH_CONTEXT_CALLEES = 10
_CALLEE_BODY_LINES = 5

# Lines of source shown above and below a caller's own line.
_GRAPH_CONTEXT_SNIPPET_RADIUS = 2

# Source lines shown per definition around a change, and across all of them:
# a longer definition is cut to a window around its changed lines.
MAX_ENCLOSING_LINES = 80
MAX_ENCLOSING_TOTAL_LINES = 400

# Characters of the PR map each level gets: enough for a few dozen lines, so
# a PR with hundreds of files can't crowd the level's own diff out.
_PR_MAP_CHARS = 4000
# Characters and lines kept from a definition's signature in the PR map.
_PR_MAP_LINE_CHARS = 300
_PR_MAP_SIGNATURE_LINES = 6
# Call sites listed per definition in the PR map; the rest are counted.
_PR_MAP_SITES = 3

# Most-recent maintainer-answered threads folded into the prompt, and the
# characters kept from each thread's comment and from its replies -- bounds
# the prompt on a PR with a long back-and-forth.
MAX_REPLY_THREADS = 10
_REPLY_COMMENT_CHARS = 600
_REPLY_TEXT_CHARS = 1500

# Characters kept from each accepted claim's statement: people write them by
# hand, and one long one would cost tokens on every review that loads it.
_ACCEPTED_STATEMENT_CHARS = 300

# The context `review.max_prompt_tokens` may leave out, in the order it goes:
# each source keeps its own cap, and this only decides what is dropped first.
# The diff, instructions, policies, anti-policies, accepted knowledge and
# maintainer replies are never dropped: without the replies, marginal raises
# again what a maintainer already answered, reworded past the fingerprint.
# The definitions around the changes go after the callers: the model needs
# them to read the diff itself. The PR map goes last, since without it a
# level can report a file the PR adds as missing.
RELEASE_NOTES = "the release notes"
WHY = "what people wrote"
CALLEES = "the called definitions"
CALLERS = "the callers"
ENCLOSING = "the definitions around the changes"
PR_MAP = "the other levels' files"
DROPPABLE_CONTEXT = (RELEASE_NOTES, WHY, CALLEES, CALLERS, ENCLOSING, PR_MAP)

# Rough characters-per-token ratio for estimating a prompt's size without a
# provider-specific tokenizer. Code and diffs tokenize denser than English
# prose (~4 chars/token), so 3 errs toward over-counting: the cap stays a
# real ceiling rather than one a prompt can quietly overshoot.
_CHARS_PER_TOKEN = 3

# Distinguishes `callers` omitted from an explicit `callers=None` (no callers).
_UNSET = object()


def load_prompt(name: str) -> str:
    """The text of `prompts/<name>.md`, read from the installed package."""
    text = (resources.files("marginal.review") / "prompts" / f"{name}.md").read_text("utf-8")
    return text.removesuffix("\n")


FINDING_PROMPT_INSTRUCTIONS = load_prompt("finding").format(max_findings=MAX_FINDINGS_PER_REVIEW)

# Wording-only guidance for each `review.tone` value, appended next to the
# finding instructions. Never changes what is flagged, severity, or evidence.
TONE_INSTRUCTIONS: dict[ReviewTone, str] = {
    ReviewTone.CONCISE: "Write each finding in one or two short sentences.",
    ReviewTone.DETAILED: "Explain why it goes wrong and how to fix it, in a short paragraph.",
    ReviewTone.FORMAL: "Use neutral, formal wording.",
    ReviewTone.FRIENDLY: "Use a warm, collegial voice, without softening the problem.",
    ReviewTone.STRICT: "Be direct and blunt about the problem and its effect.",
    ReviewTone.EDUCATIONAL: (
        "Briefly explain why the problem happens so the reader learns from it."
    ),
}


def tone_instructions(tone: ReviewTone | str = ReviewTone.CONCISE) -> str:
    """One prompt line setting the wording of each finding's message."""
    key = ReviewTone(tone)
    return (
        f"{TONE_INSTRUCTIONS[key]} "
        "Apply this to each finding's message only -- never its title, which findings you "
        "report, their severity, their trigger, or their quoted evidence."
    )


# Added only with `proposals.enabled`: asking for business knowledge costs output tokens.
KNOWLEDGE_INSTRUCTIONS = load_prompt("knowledge").format(max_knowledge=MAX_KNOWLEDGE_PER_REVIEW)

RECHECK_INSTRUCTIONS = load_prompt("recheck")

# Only when redaction changed the diff: a `[REDACTED]` the author wrote stays theirs.
REDACTION_NOTE = (
    "Some values in the diff below were replaced with `[REDACTED]` by marginal before "
    "you saw it, because they looked like secrets: the author's file has a real-looking "
    "value there. Don't flag the placeholder, an example that now reads as a no-op, or a "
    "line that looks unchanged because of it, and never quote `[REDACTED]` as the code's "
    "content."
)


class PromptOverBudget(Exception):
    """The built prompt's estimated size exceeds `review.max_prompt_tokens`."""


@dataclass(frozen=True)
class ContextUsed:
    """Counts of the extra context the final review prompts included, and
    the sections `review.max_prompt_tokens` left out."""

    callers: int = 0
    callees: int = 0
    enclosing: int = 0
    accepted: int = 0
    dropped: tuple[str, ...] = ()


def estimate_tokens(text: str) -> int:
    """Rough token count for `text`. Exact counts are provider- and
    model-specific; this only needs to catch prompts far beyond normal size."""
    return math.ceil(len(text) / _CHARS_PER_TOKEN)


def build_finding_prompt(
    files: list[dict[str, object]],
    policies: list[tuple[str, str]],
    graph_context: list[ChangedDefinition],
    repo_root: str,
    replies: list[ReplyThread] | None = None,
    anti_policies: list[tuple[str, str]] | None = None,
    ci_conclusion: str | None = None,
    knowledge: bool = False,
    accepted: list[AcceptedClaim] | None = None,
    dependencies: str = "",
    why: str | None = None,
    pr_map: str | None = None,
    callees: str | None = None,
    enclosing: str | None = None,
    callers: str | None | object = _UNSET,
    tone: ReviewTone | str = ReviewTone.CONCISE,
) -> str:
    """The reviewer prompt. `files` must already be `redact_patches` output.
    With `knowledge`, it also asks for the business rules and decisions the
    diff states; `accepted` are the ones the team already accepted.
    `dependencies` is the section on bumped packages, if any, and `why` the
    section with what people wrote about the change (`why_section`),
    `pr_map` the other levels' files (`build_pr_map_section`), `callees`
    the definitions the diff's added lines call (`build_callees_section`),
    `enclosing` the definitions around the changes (`build_enclosing_section`),
    `callers` a pre-built caller section (`graph_context_section`); when
    `callers` is omitted, it is built from `graph_context`, and `tone` sets
    the wording of each finding's message."""
    diff = "\n\n".join(f"--- {file['filename']} ---\n{file['patch']}" for file in files)
    sections = [FINDING_PROMPT_INSTRUCTIONS, tone_instructions(tone)]
    if knowledge:
        sections.append(KNOWLEDGE_INSTRUCTIONS)
    if policies:
        policy_text = "\n\n".join(f"--- {path} ---\n{content}" for path, content in policies)
        sections.append(
            "Also weigh the diff against this repository's own engineering policies "
            "below -- a violation of one of these is at least as important as a "
            f"general code-quality issue:\n\n{policy_text}"
        )
    if anti_policies:
        anti_policy_text = "\n\n".join(
            f"--- {path} ---\n{content}" for path, content in anti_policies
        )
        sections.append(
            "Never flag anything that this repository's anti-policies below describe "
            "-- each is a deliberate, accepted decision the maintainers don't want "
            "raised in review. Leave such issues out of your findings entirely, even "
            f"if they would otherwise look like a problem:\n\n{anti_policy_text}"
        )
    if accepted:
        sections.append(build_accepted_section(accepted))
    if ci_conclusion:
        sections.append(
            f"CI status: {ci_conclusion} (the GitHub Actions run that triggered this "
            "review). Weigh it as context only: a failing run is not itself a finding, "
            "and a passing one doesn't clear the diff -- flag only what the diff shows."
        )
    if callees:
        sections.append(callees)
    graph_section = (
        build_graph_context_section(graph_context, repo_root) if callers is _UNSET else callers
    )
    if graph_section:
        sections.append(graph_section)
    if replies:
        sections.append(build_replies_section(replies))
    if dependencies:
        sections.append(dependencies)
    if knowledge and why:
        sections.append(why)
    if any(file.get("redacted") for file in files):
        sections.append(REDACTION_NOTE)
    if pr_map:
        sections.append(pr_map)
    if enclosing:
        sections.append(enclosing)
    sections.append(diff)
    return "\n\n".join(sections)


def build_accepted_section(accepted: list[AcceptedClaim]) -> str:
    """A prompt section listing the rules and decisions the team accepted,
    repo-wide or about the files this diff touches."""
    rows = []
    for claim in accepted:
        source = f"PR #{claim.pr}, " if claim.pr else ""
        # Redacted like the replies and caller snippets, before the cut, which
        # could split a key so it no longer looks like one.
        text = f"{claim.statement} Why: {claim.why}" if claim.why else claim.statement
        statement = redact_secrets(" ".join(text.split()))[:_ACCEPTED_STATEMENT_CHARS]
        rows.append(
            f"- {claim.kind} {claim.id} ({source}{claim.about or 'repo-wide'}): {statement}"
        )
    return (
        "The team accepted these rules and decisions in earlier pull requests, for "
        "the whole repository or the files this diff touches. A change that breaks "
        "one of these rules, or reverses one of these decisions without saying why, "
        "is worth a finding that names the pull request it came from, with its id in "
        "cites. Behavior a "
        "decision says is intended is not a bug. They're already known: don't report "
        "them again as new knowledge:\n\n" + "\n".join(rows)
    )


def build_graph_context_section(
    graph_context: list[ChangedDefinition], repo_root: str
) -> str | None:
    """A prompt section naming out-of-diff callers of what this diff changes.

    `None` if there's nothing to show -- `graph_context` is empty, every
    changed definition's callers are all inside the diff already, or none of
    the caller files could be read for a snippet. Bounded to
    `MAX_GRAPH_CONTEXT_CALLERS` caller snippets total, across every changed
    definition, so a definition with a huge fan-out can't blow up the prompt.
    """
    return graph_context_section(graph_context, repo_root)[0]


def graph_context_section(
    graph_context: list[ChangedDefinition], repo_root: str
) -> tuple[str | None, set[str]]:
    """Build the caller section and return the caller site keys included."""
    # Share the budget round-robin, one caller per definition per pass, so each
    # changed definition gets callers before any gets many: library code before
    # tests, then a changed method before the class around it, whose many
    # callers would otherwise fill the budget.
    ordered = sorted(
        graph_context,
        key=lambda c: (
            is_test_path(c.definition.file),
            c.definition.line_end - c.definition.line_start,
        ),
    )
    # Within a definition, callers to doubt come last: a guess, then a stale line.
    pending: list[Iterator[CallSite] | None] = [
        iter(sorted(c.callers, key=lambda s: (s.stale, s.resolution == "name_only")))
        for c in ordered
    ]
    picked: list[list[str]] = [[] for _ in ordered]
    shown: set[str] = set()
    remaining = MAX_GRAPH_CONTEXT_CALLERS
    while remaining > 0 and any(sites is not None for sites in pending):
        for i, sites in enumerate(pending):
            if sites is None or remaining <= 0:
                continue
            for site in sites:
                snippet = _read_snippet(repo_root, site.file, site.line)
                if snippet is not None:
                    location = f"{site.file}:{site.line}"
                    note = caller_note(site, ordered[i].definition.qualified_name)
                    label = f"{location}  ({note})" if note else location
                    picked[i].append(f"{label}\n{snippet}")
                    shown.add(location)
                    remaining -= 1
                    break
            else:
                pending[i] = None
    blocks = [
        f"`{changed.definition.qualified_name}` (defined in "
        f"{changed.definition.file}) is called from:\n\n" + "\n\n".join(picked[i])
        for i, changed in enumerate(ordered)
        if picked[i]
    ]
    if not blocks:
        return None, set()
    return (
        "This diff changes definitions that other, unchanged files in the repo call -- "
        "check whether the change is compatible with how they're used there:\n\n"
        + "\n\n".join(blocks),
        shown,
    )


def caller_note(site: CallSite, qualified_name: str) -> str | None:
    """A plain-language note on a caller the model should doubt, else None.

    No engine names: the model only needs to know why a line may not fit.
    """
    if site.stale:
        return "from an index built before this change: the line may have moved"
    if site.resolution == "name_only":
        # The last identifier: `total` in `pkg.order.total`, `a.ts:Cart.total`, `Cart#total(+1).`
        name = re.findall(r"(?:[^\W\d]|\$)[\w$]*", qualified_name)[-1]
        return f"matched by name only: may be a different `{name}`"
    return None


def build_callees_section(
    files: list[dict[str, object]],
    graph: SymbolGraph | None,
    graph_context: list[ChangedDefinition],
    repo_root: str,
) -> str | None:
    """A prompt section showing the definitions that `files`' added lines
    call, each once with its signature and the start of its body, so the
    model can check a new call against what it takes and returns.

    Leaves out a callee the PR changes (in `graph_context`): the diff or the
    PR map shows it. `None` without a graph or with nothing to show. Bounded
    to `MAX_GRAPH_CONTEXT_CALLEES`, in the order the diff calls them.
    """
    return callees_section(files, graph, graph_context, repo_root)[0]


def callees_section(
    files: list[dict[str, object]],
    graph: SymbolGraph | None,
    graph_context: list[ChangedDefinition],
    repo_root: str,
) -> tuple[str | None, set[str]]:
    """Build the callee section and return the qualified names included."""
    if graph is None:
        return None, set()
    added = {str(f["filename"]): _new_lines(str(f.get("patch") or ""))[1] for f in files}
    order = {name: i for i, name in enumerate(added)}
    changed = {c.definition.qualified_name for c in graph_context}
    calls = sorted(
        (order[site.file], site.line, name)
        for name, sites in graph.callers.items()
        if name not in changed
        for site in sites
        if site.line in added.get(site.file, ())
    )
    blocks: list[str] = []
    seen: set[str] = set()
    shown: set[str] = set()
    for _, _, name in calls:
        if len(blocks) == MAX_GRAPH_CONTEXT_CALLEES:
            break
        definition = graph.definitions.get(name)
        if name in seen or definition is None:
            continue
        seen.add(name)
        found = _signature_and_body(repo_root, definition, _CALLEE_BODY_LINES)
        if found is not None:
            signature, body = found
            shown.add(name)
            blocks.append(
                "\n".join(
                    filter(None, [f"{definition.file}:{definition.line_start}  {signature}", body])
                )
            )
    if not blocks:
        return None, set()
    return (
        "The diff's added lines call these definitions, which the pull request doesn't "
        "change -- check each new call against what it takes and returns:\n\n"
        + "\n\n".join(blocks),
        shown,
    )


def build_enclosing_section(
    files: list[dict[str, object]], graph_context: list[ChangedDefinition], repo_root: str
) -> str | None:
    """A prompt section with the source of the innermost definition around
    each change in `files`, read from `repo_root`, so the model sees the
    whole function a hunk sits in. `None` when there is none: no graph, only
    module-level changes, or definitions the diff already shows in full.

    Lines the diff shows are folded into one marker line each. A definition
    over `MAX_ENCLOSING_LINES` is cut to the lines nearest its changes, and
    one that would take the section past `MAX_ENCLOSING_TOTAL_LINES`
    lines is left out.
    """
    return enclosing_section(files, graph_context, repo_root)[0]


def enclosing_section(
    files: list[dict[str, object]], graph_context: list[ChangedDefinition], repo_root: str
) -> tuple[str | None, set[str]]:
    """Build the enclosing-definition section and return the keys included."""
    definitions_by_file: dict[str, list[Definition]] = defaultdict(list)
    for changed in graph_context:
        definitions_by_file[changed.definition.file].append(changed.definition)
    blocks: list[str] = []
    shown_keys: set[str] = set()
    used = 0
    for file in files:
        name = str(file["filename"])
        patch = str(file.get("patch", ""))
        candidates = definitions_by_file.get(name, [])
        changed_lines: dict[str, tuple[Definition, list[int]]] = {}
        for start, end in _changed_ranges(patch):
            covering = [d for d in candidates if d.line_start <= end and start <= d.line_end]
            if not covering:
                continue
            innermost = min(covering, key=lambda d: d.line_end - d.line_start)
            entry = changed_lines.setdefault(innermost.qualified_name, (innermost, []))
            entry[1].extend(
                range(max(start, innermost.line_start), min(end, innermost.line_end) + 1)
            )
        if not changed_lines:
            continue
        try:
            # Not `splitlines()`: it also splits on form feeds and the like,
            # which git and the graph don't count, so the numbers would drift.
            lines = Path(repo_root, name).read_text().split("\n")
        except (OSError, UnicodeDecodeError):
            continue
        hunks = _hunk_ranges(patch)
        for definition, changed in changed_lines.values():
            shown = _enclosing_lines(definition, changed, hunks, lines)
            if shown is None or used + len(shown) > MAX_ENCLOSING_TOTAL_LINES:
                continue
            used += len(shown)
            shown_keys.add(f"{name}:{definition.qualified_name}")
            blocks.append(
                f"--- {definition.qualified_name} ({name}:{definition.line_start}-"
                f"{definition.line_end}) ---\n" + "\n".join(shown)
            )
    if not blocks:
        return None, set()
    source = "\n\n".join(blocks)
    redacted = redact_secrets(source)
    # The diff's own redaction note only covers the diff.
    note = (
        " Values that looked like secrets were replaced with `[REDACTED]` by marginal: "
        "don't flag the placeholder."
        if redacted != source
        else ""
    )
    return (
        "Full definitions around the changes in this diff, from the pull request's head. "
        f"Read each change in the diff below together with the code around it here.{note}"
        "\n\n" + redacted,
        shown_keys,
    )


def _enclosing_lines(
    definition: Definition,
    changed: list[int],
    hunks: list[tuple[int, int]],
    lines: list[str],
) -> list[str] | None:
    """`definition`'s numbered source lines, each run the `hunks` show folded
    into one marker, cut to the `MAX_ENCLOSING_LINES` lines nearest its
    `changed` lines. `None` if none of it is outside the diff."""
    span = range(definition.line_start, min(definition.line_end, len(lines)) + 1)
    # Nearest first, so hunks far apart each keep the code around them.
    kept = set(sorted(span, key=lambda n: min(abs(n - c) for c in changed))[:MAX_ENCLOSING_LINES])

    def kind(n: int) -> str:
        if n not in kept:
            return "not shown"
        return "in the diff below" if any(a <= n <= b for a, b in hunks) else ""

    shown: list[str] = []
    source = False
    for what, run in groupby(span, key=kind):
        numbers = list(run)
        if what:
            shown.append(f"… lines {numbers[0]}–{numbers[-1]}: {what}")
        else:
            shown += [f"{n}: {lines[n - 1]}" for n in numbers]
            source = True
    return shown if source else None


def build_pr_map_section(
    files: list[dict[str, object]],
    others: list[dict[str, object]],
    graph: SymbolGraph | None,
    graph_context: list[ChangedDefinition],
    repo_root: str,
) -> str | None:
    """A prompt section showing the shape of the PR's `others` files, the
    ones another review level reads, so a level reviewing only `files` still
    knows what the rest of the PR adds. `None` when there are no others.

    Shows the calls between the two sides (one line per definition), the
    first line of each definition the others change, and their names. Cut to
    `_PR_MAP_CHARS` keeping the names first, then the definitions: a name is
    what stops a level reporting a file the PR adds as missing.
    """
    if not others:
        return None
    mine = {str(f["filename"]) for f in files}
    theirs = {str(f["filename"]) for f in others}
    changed = [c.definition for c in graph_context]
    callers = graph.callers if graph is not None else {}
    calls = []
    for d in changed:
        # Both ways: a caller inside another level's hunk counts as in the
        # diff, so the caller context leaves it out and only this map shows it.
        side = mine if d.file in theirs else theirs if d.file in mine else set()
        sites = [s for s in callers.get(d.qualified_name, []) if s.file in side]
        if sites:
            calls.append(
                f"  `{d.qualified_name}` ({d.file}:{d.line_start}) is called from {_sites(sites)}"
            )
    definitions = [
        f"  {d.file}:{d.line_start}  {line}"
        for d in changed
        if d.file in theirs and (line := _signature(repo_root, d)) is not None
    ]
    names = [f"  {f['filename']} ({f.get('status', 'modified')})" for f in others]
    head = "Other files in this pull request, reviewed separately. Only their shape is shown:"
    groups = [
        ("Calls between this part and those files:", calls),
        ("Definitions changed in those files:", definitions),
        ("Files:", names),
    ]
    used = len(head)
    kept: dict[str, list[str]] = {}
    for title, group in reversed(groups):
        kept[title] = []
        for line in group:
            if used + len(title) + len(line) > _PR_MAP_CHARS:
                break
            kept[title].append(line)
            used += len(line)
        if kept[title]:
            used += len(title)
    lines = [head]
    for title, _ in groups:
        if kept[title]:
            lines += ["", title, *kept[title]]
    left_out = sum(len(group) for _, group in groups) - sum(map(len, kept.values()))
    if left_out:
        lines += ["", f"({left_out} more not shown)"]
    return "\n".join(lines)


def _sites(sites: list[CallSite]) -> str:
    """Call sites as `a.py:3, 9, b.py:4`, the first `_PR_MAP_SITES` of them."""
    parts, last = [], None
    for site in sites[:_PR_MAP_SITES]:
        parts.append(str(site.line) if site.file == last else f"{site.file}:{site.line}")
        last = site.file
    more = len(sites) - _PR_MAP_SITES
    return ", ".join(parts) + (f" (+{more} more)" if more > 0 else "")


def _signature(repo_root: str, definition: Definition) -> str | None:
    """A definition's signature on one line, secrets redacted, or `None` if
    unreadable: from its first line to the one ending in `:`, `{` or `=>`,
    so a level can check a call against a signature split over lines."""
    found = _signature_and_body(repo_root, definition, 0)
    return None if found is None else found[0]


def _signature_and_body(
    repo_root: str, definition: Definition, body_lines: int
) -> tuple[str, str] | None:
    """A definition's `_signature` and the `body_lines` numbered lines after
    it, secrets redacted, or `None` if unreadable."""
    try:
        lines = Path(repo_root, definition.file).read_text().splitlines()
    except (OSError, UnicodeDecodeError):
        return None
    if not 0 < definition.line_start <= len(lines):
        return None
    start = end = definition.line_start - 1
    for end in range(start, min(start + _PR_MAP_SIGNATURE_LINES, len(lines))):
        if lines[end].rstrip().endswith((":", "{", "=>")):
            break
    signature = redact_secrets(" ".join(" ".join(lines[start : end + 1]).split()))
    last = min(end + 1 + body_lines, definition.line_end, len(lines))
    # Redacted before the cut, which could split a key so it no longer looks like one.
    body = redact_secrets("\n".join(f"{n}: {lines[n - 1]}" for n in range(end + 2, last + 1)))
    return signature[:_PR_MAP_LINE_CHARS], "\n".join(
        line[:_PR_MAP_LINE_CHARS] for line in body.splitlines()
    )


def is_test_path(path: str) -> bool:
    parts = PurePosixPath(path).parts
    name = parts[-1] if parts else ""
    return (
        bool({"tests", "test"} & set(parts))
        or name.startswith("test_")
        or name.endswith("_test.py")
    )


def build_replies_section(replies: list[ReplyThread]) -> str:
    """A prompt section quoting maintainer answers to marginal's earlier comments.

    Keeps the `MAX_REPLY_THREADS` most recent threads, clips each comment and
    its replies, and runs the result through `redact_secrets` -- the text is
    human-written, but may still quote code from the diff.
    """
    blocks = []
    for thread in replies[-MAX_REPLY_THREADS:]:
        location = thread.path if thread.line is None else f"{thread.path}:{thread.line}"
        reply_text = "\n\n".join(thread.replies)
        blocks.append(
            f"--- {location} ---\n"
            f"marginal's earlier comment:\n{_clip(thread.comment, _REPLY_COMMENT_CHARS)}\n\n"
            f"Maintainer reply:\n{_clip(reply_text, _REPLY_TEXT_CHARS)}"
        )
    return redact_secrets(
        "A maintainer already answered some of marginal's earlier comments on this pull "
        "request. Don't raise any of these points again -- reworded, or on a nearby line -- "
        "unless the code it's about has changed in a way the reply doesn't cover:\n\n"
        + "\n\n".join(blocks)
    )


def _clip(text: str, limit: int) -> str:
    """`text`, cut to `limit` characters with a ` [...]` mark if it was longer."""
    return text if len(text) <= limit else text[:limit].rstrip() + " [...]"


def _read_snippet(repo_root: str, file: str, line: int) -> str | None:
    """A few lines of `file` around `line` (1-indexed), secrets redacted, or
    `None` if unreadable. The file is outside the diff, so nothing else
    redacts it before it reaches the model."""
    try:
        lines = Path(repo_root, file).read_text().splitlines()
    except OSError:
        return None
    start = max(line - _GRAPH_CONTEXT_SNIPPET_RADIUS, 1)
    end = min(line + _GRAPH_CONTEXT_SNIPPET_RADIUS, len(lines))
    return redact_secrets("\n".join(f"{n}: {lines[n - 1]}" for n in range(start, end + 1)))
