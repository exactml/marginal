"""Check what a finding claims, and decide whether it's posted -- no model call.

The model gives each finding a trigger and quotes the lines it rests on.
marginal verifies those quotes against the code and posts a finding only if
the evidence holds: at least one quote found at its line, and a trigger that
names real code. Every finding gets a plain reason for the decision.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from marginal.graph.diff import _hunk_ranges
from marginal.review import Checks, Finding, Severity

# A model often gets a quoted line's number slightly wrong; text that isn't
# there at all still fails.
QUOTE_LINE_TOLERANCE = 2
# Only the first quotes count; the prompt asks for 1-3.
MAX_QUOTES = 3
# A partial quote must be at least this long, without spaces, to match a line
# it's part of -- shorter ones (`return x`) match too many lines to prove anything.
_MIN_PARTIAL_QUOTE = 8

_HUNK_HEADER = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)")
_WORD = re.compile(r"[A-Za-z_]\w*")
_BACKTICKED = re.compile(r"`([^`]+)`")
_CODE_LIKE = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*\(?")
# Too common to show that a trigger names this code rather than any code.
_NOT_A_NAME = {"self", "cls", "None", "True", "False", "return", "def", "class", "and", "not"}
_SEVERITY_RANK = {severity: rank for rank, severity in enumerate(Severity)}


# A finding that passed every check but didn't fit under `review.max_comments`.
OVER_MAX_COMMENTS = "over review.max_comments"


@dataclass(frozen=True)
class Decision:
    """Whether a checked finding is posted, and why, in one phrase."""

    finding: Finding
    posted: bool
    reason: str


class CodeView:
    """The code marginal checks a finding against: the lines the diff shows
    (with the diff's own numbering), the rest of each file from the checkout,
    and the names in the diff and the caller context the model was given."""

    def __init__(self, repo_root: str, files: list[dict[str, object]], context: str = "") -> None:
        self._root = Path(repo_root).resolve()
        self._diff_lines: dict[str, dict[int, str]] = {}
        self._hunks: dict[str, list[tuple[int, int]]] = {}
        self._added: dict[str, set[int]] = {}
        self._file_lines: dict[str, list[str] | None] = {}
        texts = [context]
        for file in files:
            name, patch = str(file["filename"]), str(file.get("patch") or "")
            self._diff_lines[name], self._added[name] = _new_lines(patch)
            self._hunks[name] = _hunk_ranges(patch)
            texts.append(patch)
        self._names = set(_WORD.findall("\n".join(texts)))

    def has_quote(self, file: str, line: int, quote: str) -> bool:
        """Whether `quote` is the line at `file:line`, give or take
        `QUOTE_LINE_TOLERANCE` lines, ignoring surrounding whitespace."""
        return self.locate(file, line, quote) is not None

    def locate(self, file: str, line: int, quote: str) -> int | None:
        """Where `quote` really is, within `QUOTE_LINE_TOLERANCE` lines of
        `file:line`, the nearest first; None if it isn't there."""
        wanted = _normalize(_first_line(quote))
        if not wanted:
            return None
        for offset in sorted(range(-QUOTE_LINE_TOLERANCE, QUOTE_LINE_TOLERANCE + 1), key=abs):
            text = self._line(file, line + offset)
            if text is not None and _quote_matches(wanted, _normalize(text)):
                return line + offset
        return None

    def in_diff(self, file: str, line: int) -> bool:
        return any(start <= line <= end for start, end in self._hunks.get(file, []))

    def is_added(self, file: str, line: int) -> bool:
        """Whether the diff adds or changes `file:line`."""
        return line in self._added.get(file, set())

    def names_code(self, trigger: str, quoted: list[str]) -> bool:
        """Whether `trigger` names at least one identifier -- a function,
        method, attribute or variable -- from the diff, the caller context,
        or the `quoted` lines already verified to be in the code."""
        known = self._names.union(*(_WORD.findall(q) for q in quoted))
        return bool(_code_names(trigger) & known)

    def _line(self, file: str, number: int) -> str | None:
        if number < 1:
            return None
        diff_line = self._diff_lines.get(file, {}).get(number)
        if diff_line is not None:
            return diff_line
        lines = self._read(file)
        return lines[number - 1] if lines is not None and number <= len(lines) else None

    def _read(self, file: str) -> list[str] | None:
        if file not in self._file_lines:
            path = (self._root / file).resolve()
            # The path comes from the model: never read outside the checkout.
            if not path.is_relative_to(self._root) or not path.is_file():
                self._file_lines[file] = None
            else:
                try:
                    self._file_lines[file] = path.read_text(errors="replace").splitlines()
                except OSError:
                    self._file_lines[file] = None
        return self._file_lines[file]


def check(finding: Finding, view: CodeView) -> Checks:
    """Verify `finding`'s quotes and trigger against `view`."""
    evidence = finding.evidence[:MAX_QUOTES]
    quotes = tuple(view.has_quote(e.file, e.line, e.quote) for e in evidence)
    verified = [e for e, ok in zip(evidence, quotes, strict=True) if ok]
    return Checks(
        quotes=quotes,
        trigger_concrete=view.names_code(finding.trigger, [e.quote for e in verified]),
        caller_shown=any(not view.in_diff(e.file, e.line) for e in verified),
    )


def decide(findings: list[Finding], view: CodeView, *, max_comments: int) -> list[Decision]:
    """Check every finding and apply the rule: post a finding that has at
    least one verified quote and a concrete trigger.

    Posted findings come first, most severe first, then the one with more
    verified quotes; past `max_comments` the rest are dropped too. Each
    finding's checks are attached to it (`Finding.checks`).
    """
    passing, decisions = [], []
    for finding in findings:
        _anchor(finding, view)
        finding._checks = check(finding, view)
        if finding.pre_existing and _quotes_added_line(finding, view):
            finding.pre_existing = False
        failure = _failure(finding._checks)
        if failure is None:
            passing.append(finding)
        else:
            decisions.append(Decision(finding, posted=False, reason=failure))
    # The PR's own findings first, so pre-existing ones are cut first.
    passing.sort(
        key=lambda f: (f.pre_existing, -_SEVERITY_RANK[f.severity], -f._checks.quotes_verified)
    )
    posted = [Decision(f, posted=True, reason=_posted_reason(f._checks)) for f in passing]
    for decision in posted[max_comments:]:
        decisions.append(Decision(decision.finding, posted=False, reason=OVER_MAX_COMMENTS))
    return posted[:max_comments] + decisions


def on_reviewed_code(
    findings: list[Finding], changed: list[dict[str, object]], min_severity: Severity
) -> list[Finding]:
    """A later push's `findings` below `min_severity` with no verified quote
    inside a hunk of `changed` (the files changed since the last review):
    minor, and in code the last review already saw. A whole hunk counts, not
    just its added lines, so a finding about a deleted guard, which can only
    quote the lines around it, isn't taken for old code. A changed file GitHub
    gives no patch for (large or binary) counts as changed throughout."""
    hunks: dict[str, list[tuple[int, int]] | None] = {
        str(f["filename"]): _hunk_ranges(str(f["patch"])) if f.get("patch") else None
        for f in changed
    }

    def on_change(file: str, line: int) -> bool:
        ranges = hunks.get(file, [])
        return ranges is None or any(start <= line <= end for start, end in ranges)

    found = []
    for finding in findings:
        if _SEVERITY_RANK[finding.severity] >= _SEVERITY_RANK[min_severity]:
            continue
        checks = finding.checks
        quotes = zip(finding.evidence[:MAX_QUOTES], checks.quotes if checks else (), strict=False)
        # Its own line counts too: only a finding wholly on old code is tagged.
        on_its_line = finding.line is not None and on_change(finding.file, finding.line)
        if not on_its_line and not any(ok and on_change(e.file, e.line) for e, ok in quotes):
            found.append(finding)
    return found


def _anchor(finding: Finding, view: CodeView) -> None:
    """Move each quote a model numbered a line or two off to where it really
    is, and the finding with it when it pointed at that quote, so a posted
    comment lands on the quoted line (`urllib3==2.6.0` at 59, not 58).

    The finding stays put when a quote really is on its line, and when moving
    would take it from a diff line to one outside the diff (an inline comment
    there becomes a summary entry)."""
    quotes = finding.evidence[:MAX_QUOTES]
    found = [view.locate(e.file, e.line, e.quote) for e in quotes]
    on_its_line = any(
        (e.file, actual) == (finding.file, finding.line)
        for e, actual in zip(quotes, found, strict=True)
    )
    for evidence, actual in zip(quotes, found, strict=True):
        if actual is None or actual == evidence.line:
            continue
        # Not out of the diff: that would make a numbering slip look like a
        # caller the model was shown (`caller_shown`).
        if view.in_diff(evidence.file, evidence.line) and not view.in_diff(evidence.file, actual):
            continue
        claimed = (finding.file, finding.line) == (evidence.file, evidence.line)
        keeps_inline = view.in_diff(finding.file, actual) or not view.in_diff(
            finding.file, finding.line or 0
        )
        if claimed and not on_its_line and keeps_inline:
            finding.line, on_its_line = actual, True
        evidence.line = actual
    if finding.line is None:
        # A model can leave a finding's line out: its first quote found in the
        # diff anchors it, so it posts inline instead of in the summary.
        finding.line = next(
            (
                actual
                for e, actual in zip(quotes, found, strict=True)
                if actual is not None and e.file == finding.file and view.in_diff(e.file, actual)
            ),
            None,
        )


def _quotes_added_line(finding: Finding, view: CodeView) -> bool:
    """Whether a verified quote is on a line the diff adds: the PR wrote
    that code, so the issue can't have been there before it."""
    evidence = finding.evidence[:MAX_QUOTES]
    return any(
        ok and view.is_added(e.file, e.line)
        for e, ok in zip(evidence, finding._checks.quotes, strict=True)
    )


def _failure(checks: Checks) -> str | None:
    if not checks.quotes:
        return "no quoted evidence"
    if not checks.quotes_verified:
        return "quoted line not found"
    if not checks.trigger_concrete:
        return "no concrete trigger"
    return None


def _posted_reason(checks: Checks) -> str:
    n = checks.quotes_verified
    reason = f"{n} verified quote{'s' * (n != 1)}, concrete trigger"
    return reason + (", caller shown" if checks.caller_shown else "")


def _new_lines(patch: str) -> tuple[dict[int, str], set[int]]:
    """Each line of the new file the patch shows, by its new line number,
    and the numbers of the ones it adds (`+`)."""
    lines, added, number = {}, set(), None
    for row in patch.splitlines():
        header = _HUNK_HEADER.match(row)
        if header:
            number = int(header.group(1))
        elif number is not None and row[:1] in (" ", "+"):
            lines[number] = row[1:]
            if row[:1] == "+":
                added.add(number)
            number += 1
    return lines, added


def _first_line(quote: str) -> str:
    return next((line for line in quote.splitlines() if line.strip()), "")


def _normalize(text: str) -> str:
    return " ".join(text.split())


def _quote_matches(quote: str, line: str) -> bool:
    if quote == line:
        return True
    return len(quote.replace(" ", "")) >= _MIN_PARTIAL_QUOTE and quote in line


def _code_names(text: str) -> set[str]:
    """Names in `text` that look like code: anything in backticks, and words
    with an underscore, a dot, a call's `(`, or an inner capital."""
    names: set[str] = set()
    for span in _BACKTICKED.findall(text):
        names.update(_WORD.findall(span))
    for match in _CODE_LIKE.finditer(text):
        word = match.group()
        bare = word.rstrip("(")
        if word.endswith("(") or "_" in bare or "." in bare or re.search(r"[a-z][A-Z]", bare):
            names.update(_WORD.findall(bare))
    return {name for name in names if len(name) >= 3 and name not in _NOT_A_NAME}
