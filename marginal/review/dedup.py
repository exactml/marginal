"""Fingerprint posted findings so a re-run doesn't post the same one twice.

GitHub's own comment bodies are the store: each posted finding carries a
hidden `<!-- marginal:finding:<hash> -->` marker, and a re-run skips any
finding whose hash is already present on the PR.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable

from marginal.review.redact import redact_secrets
from marginal.review.schema import Finding

_MARKER = re.compile(r"<!-- marginal:finding:([0-9a-f]{16}) -->")
_HUNK_HEADER = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
_SEVERITY = re.compile(r"^\S+ \*\*(Critical|High|Medium|Low)\*\*")
_PROMPT_MARKER = re.compile(r"<!-- marginal:prompt:([0-9a-f]{16}) -->")
_BY_MARKER = re.compile(r"<!-- marginal:by:(.+?) -->")
_CITES_MARKER = re.compile(r"<!-- marginal:cites:([\w.-]+) -->")


def finding_fingerprint(
    file: str, line: int | None, severity: str, message: str, patch: str | None
) -> str:
    """A stable 16-hex-char identity for a finding, for dedup across runs.

    The model rewords the same issue on every run, so a line-anchored
    finding is identified by its file, severity and the *text* of the line it
    points at (read from `patch`) -- not by its message, and not by its line
    number either, so a push that only shifts lines above it still matches.
    If the line isn't in `patch`, its number stands in for its text. A
    finding with no line falls back to its whitespace/case-normalized
    message, which rarely matches across runs -- the cost of that is a
    repeat, never a dropped finding.
    """
    if line is None:
        anchor = "message:" + " ".join(message.lower().split())
    else:
        text = _new_line_text(patch, line)
        anchor = f"text:{text}" if text is not None else f"line:{line}"
    return hashlib.sha256(f"{file}\0{severity}\0{anchor}".encode()).hexdigest()[:16]


def nearby_fingerprints(
    file: str, line: int | None, severity: str, message: str, patch: str | None
) -> set[str]:
    """The fingerprints a finding counts as a repeat of, if already posted.

    The model's line anchor drifts by one between runs (the same issue
    pinned to the line above on one run, its own line on the next), so a
    line-anchored finding also matches a same-severity one posted on either
    neighbouring line. A genuinely new issue right next to an old one of the
    same severity is therefore treated as a repeat.
    """
    if line is None:
        return {finding_fingerprint(file, None, severity, message, patch)}
    return {
        finding_fingerprint(file, nearby, severity, message, patch)
        for nearby in (line - 1, line, line + 1)
    }


def fingerprint_marker(fingerprint: str) -> str:
    """The hidden HTML comment embedded in a posted finding's body."""
    return f"<!-- marginal:finding:{fingerprint} -->"


def by_marker(key: str) -> str:
    """The hidden HTML comment naming the level, provider, model and effort
    (`LevelCall.key()`) that produced a posted finding. `>` is escaped so a
    model name can't close the comment."""
    return f"<!-- marginal:by:{key.replace('>', chr(92) + 'u003e')} -->"


def by_in(body: str | None) -> str | None:
    """The `level:provider:model:effort` key `by_marker` left in `body`, or
    None on a finding posted before marginal recorded it. marginal writes it
    right after the fingerprint marker, which follows the model's message, so
    only a marker after the last fingerprint counts: one the message quotes
    can't set the level, even on a finding posted before marginal wrote one."""
    body = body or ""
    fingerprints = list(_MARKER.finditer(body))
    if fingerprints:
        body = body[fingerprints[-1].end() :]
    matches = _BY_MARKER.findall(body)
    return matches[-1].replace(chr(92) + "u003e", ">") if matches else None


def cites_marker(claim_id: str) -> str:
    """The hidden HTML comment naming the accepted claim a posted finding rests on."""
    return f"<!-- marginal:cites:{claim_id} -->"


def cites_in(body: str | None) -> str | None:
    """The claim id `cites_marker` left in `body`, or None. Like `by_in`, only
    a marker after the last fingerprint counts, so a quoted one can't add a
    citation."""
    body = body or ""
    fingerprints = list(_MARKER.finditer(body))
    if fingerprints:
        body = body[fingerprints[-1].end() :]
    matches = _CITES_MARKER.findall(body)
    return matches[-1] if matches else None


def posted_fingerprints(bodies: Iterable[str | None]) -> set[str]:
    """Every fingerprint marker found in `bodies` (comment/review texts)."""
    return {match for body in bodies if body for match in _MARKER.findall(body)}


def prompt_hash(prompt: str) -> str:
    """A 16-hex-char identity for a whole review prompt."""
    return hashlib.sha256(prompt.encode()).hexdigest()[:16]


def prompt_marker(digest: str) -> str:
    """The hidden HTML comment carrying the reviewed prompt's hash."""
    return f"<!-- marginal:prompt:{digest} -->"


def with_prompt_marker(body: str, digest: str | None) -> str:
    """`body` with its prompt hash replaced by `digest`, or unchanged without one."""
    if digest is None:
        return body
    return f"{_PROMPT_MARKER.sub('', body).rstrip()}\n{prompt_marker(digest)}"


def last_prompt_hash(bodies: Iterable[str | None]) -> str | None:
    """The prompt hash in the newest of `bodies` (oldest first) that has one."""
    found = [match for body in bodies if body for match in _PROMPT_MARKER.findall(body)]
    return found[-1] if found else None


def current_fingerprints(
    comments: Iterable[dict[str, object]], patches: dict[str, str | None]
) -> set[str]:
    """Fingerprints of marginal's own inline `comments`, recomputed where
    GitHub shows them now.

    A stored marker hashes the path the finding was posted on, so after a
    rename it no longer matches; GitHub moves the comment to the new `path`,
    so hashing that path, the comment's current `line` (and `start_line`,
    for a multi-line one) and its badge's severity against `patches`
    recognises the same finding. An outdated comment (no `line`) or one on a
    file not in `patches` is skipped.
    """
    fingerprints = set()
    for comment in comments:
        body, path, line = comment.get("body"), comment.get("path"), comment.get("line")
        if not isinstance(body, str) or not _MARKER.search(body):
            continue
        severity = _SEVERITY.match(body)
        if severity is None or not isinstance(line, int) or path not in patches:
            continue
        # A multi-line comment's `line` is its last, and the finding's own line
        # is almost always one of its two ends. Hashing the lines between too
        # would drop a new finding posted there; missing one only repeats it.
        start = comment.get("start_line")
        ends = {line, start} if isinstance(start, int) else {line}
        fingerprints |= {
            finding_fingerprint(str(path), n, severity.group(1).lower(), "", patches[path])
            for n in ends
        }
    return fingerprints


def _new_line_text(patch: str | None, line: int) -> str | None:
    """The whitespace-normalized text of new-file `line` in `patch`, if shown.

    Run through `redact_secrets` first, so the hash never derives from a
    secret value.
    """
    if not patch:
        return None
    current = None
    for raw in redact_secrets(patch).splitlines():
        header = _HUNK_HEADER.match(raw)
        if header:
            current = int(header.group(1))
            continue
        if current is None or raw.startswith("-") or raw.startswith("\\"):
            continue
        if current == line:
            return " ".join(raw[1:].split())
        current += 1
    return None


def fingerprint_of(finding: Finding, patches: dict[str, str | None]) -> str:
    return finding_fingerprint(*_identity(finding, patches))


def nearby_fingerprints_of(finding: Finding, patches: dict[str, str | None]) -> set[str]:
    """What `finding` counts as a repeat of: a same-severity finding near its
    own line, or near a line its verified evidence quotes in the diff. The
    model can pin the same issue to a different file on the next run (the
    test a change breaks, then the change itself), and the evidence still
    cites the first spot."""
    fingerprints = nearby_fingerprints(*_identity(finding, patches))
    checks = finding.checks
    for i, quote in enumerate(finding.evidence):
        verified = checks is None or (i < len(checks.quotes) and checks.quotes[i])
        if verified and quote.file in patches:
            fingerprints |= nearby_fingerprints(
                quote.file, quote.line, finding.severity.value, "", patches[quote.file]
            )
    return fingerprints


def _identity(
    finding: Finding, patches: dict[str, str | None]
) -> tuple[str, int | None, str, str, str | None]:
    return (
        finding.file,
        finding.line,
        finding.severity.value,
        finding.message,
        patches.get(finding.file),
    )
