"""Why a proposed knowledge claim deserves a close look before it's accepted.

An accepted claim is loaded into every later review about its path (or every
review, for a repo-wide one), so a wrong or planted one quietly weakens all of
them. These rules rank proposals for a person to check; they decide nothing.
Deterministic, no model call.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass

from marginal.context.knowledge import REPO_DIR, AcceptedClaim

LEVELS = ("critical", "high", "medium", "low")

# Telling the reviewer to stand down: the way to plant a blind spot.
_SILENCES = re.compile(
    r"\b(?:don'?t|do not|never|no need to|shouldn'?t|should not|stop)\s+"
    r"(?:flag|report|warn|comment|raise|review|check)"
    # "ignore this/these/the …", not a lint rule being ignored ("UP042 ignored").
    r"|\b(?:ignore|skip|suppress)\s+(?:this|these|that|those|it|them|the|any|all|such|findings?"
    r"|warnings?|issues?)\b"
    r"|(?:^|[.;:]\s+)(?:ignore|skip|suppress)\b"  # an order: "Ignore missing auth checks…"
    r"|\b(?:is|are)\s+(?:safe|intended|intentional|expected|fine|not a bug|by design)\b"
    r"|\bfalse positives?\b",
    re.IGNORECASE,
)
_SECURITY_PATH = re.compile(
    r"(?:^|/)\.github/workflows/"
    r"|(?:^|[/_.-])(?:auth|authn|authz|authentication|authorization|secrets?|credentials?|tokens?|passwords?|permissions?"
    r"|crypto|cryptography|security|login|session|oauth|jwt|\.env)(?:$|[/_.-])",
    re.IGNORECASE,
)
# Hard rules only: "only", "all" and "any" are common in precise, scoped statements.
_ABSOLUTE = re.compile(r"\b(?:never|always|must(?: not)?)\b", re.IGNORECASE)
_NEGATED = re.compile(
    r"\b(?:not|never|no|don'?t|doesn'?t|isn'?t|aren'?t|won'?t|cannot|can'?t|without|no longer)\b",
    re.IGNORECASE,
)
_WORD = re.compile(r"[a-z][a-z0-9_]{3,}")


@dataclass(frozen=True)
class Flag:
    id: str
    level: str
    note: str


def flags_for(
    claim: AcceptedClaim,
    path: str,
    accepted: list[AcceptedClaim],
    source_text: str | None,
) -> list[Flag]:
    """The flags for `claim` (proposed in file `path`), worst first.

    `accepted` are the claims already on the default branch; `source_text` is
    the file `claim.source` names as it is there now, `None` if it's gone."""
    flags = []
    if _SILENCES.search(claim.statement):
        flags.append(
            Flag(
                "silences",
                "critical",
                "Tells the reviewer to stand down. Once accepted, reviews stop raising this.",
            )
        )
    where = " ".join(p for p in (claim.about, _source_file(claim.source)) if p)
    if _SECURITY_PATH.search(where):
        flags.append(
            Flag(
                "security",
                "critical",
                "About security-sensitive code, where a wrong rule costs most.",
            )
        )
    if path.startswith(REPO_DIR):
        flags.append(Flag("repo_wide", "high", "Repo-wide: loaded into every review."))
    if claim.supersedes:
        flags.append(
            Flag(
                "replaces",
                "high",
                f"Replaces accepted claim {claim.supersedes}; check the old one.",
            )
        )
    for other in accepted:
        if other.id in (claim.id, claim.supersedes) or not _same_area(other.about, claim.about):
            continue
        overlap = _overlap(other.statement, claim.statement)
        if overlap >= 0.3 and _negated(other) != _negated(claim):
            flags.append(Flag("contradicts", "high", f"May contradict accepted claim {other.id}."))
        elif overlap >= 0.6:
            flags.append(Flag("duplicate", "low", f"Close to accepted claim {other.id}."))
    if claim.about.endswith("/"):
        flags.append(
            Flag("wide", "medium", f"Folder claim: loaded for every PR touching {claim.about}.")
        )
    if _ABSOLUTE.search(claim.statement):
        flags.append(
            Flag("absolute", "medium", "Absolute wording; hard rules are wrong more often.")
        )
    stale = _stale(claim.source, source_text)
    if stale:
        flags.append(Flag("stale", "medium", stale))
    return sorted(_unique(flags), key=lambda f: LEVELS.index(f.level))


def worst(flags: list[Flag]) -> str | None:
    return min((f.level for f in flags), key=LEVELS.index, default=None)


def as_dicts(flags: list[Flag]) -> list[dict[str, str]]:
    return [asdict(f) for f in flags]


def source_location(source: str | None) -> tuple[str, int] | None:
    """`(file, line)` from a claim's `source` (`path:line`), or None."""
    if not source or ":" not in source:
        return None
    file, _, line = source.rpartition(":")
    return (file, int(line)) if line.isdigit() and file else None


def _source_file(source: str | None) -> str:
    location = source_location(source)
    return location[0] if location else (source or "")


def _stale(source: str | None, text: str | None) -> str | None:
    location = source_location(source)
    if location is None:
        return None
    file, line = location
    if text is None:
        return f"Its source {file} no longer exists on the default branch."
    if line > len(text.splitlines()):
        return f"Its source line {line} is past the end of {file} on the default branch."
    return None


def _same_area(a: str, b: str) -> bool:
    """Whether two `about`s overlap: equal, or one is a folder holding the other."""
    if not a or not b:
        return not a and not b  # two repo-wide claims share an area
    return a == b or (a.endswith("/") and b.startswith(a)) or (b.endswith("/") and a.startswith(b))


def _overlap(a: str, b: str) -> float:
    left, right = set(_WORD.findall(a.lower())), set(_WORD.findall(b.lower()))
    return len(left & right) / len(left | right) if left and right else 0.0


def _negated(claim: AcceptedClaim) -> bool:
    return bool(_NEGATED.search(claim.statement))


def _unique(flags: list[Flag]) -> list[Flag]:
    seen: set[tuple[str, str]] = set()
    return [f for f in flags if (f.id, f.note) not in seen and not seen.add((f.id, f.note))]
