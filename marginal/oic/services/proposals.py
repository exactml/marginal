"""Knowledge proposals: the rules and decisions a pull request's review found,
each with a reason a person wrote down (ADR 0015).

A merged pull request proposes candidate claims. None of them is knowledge yet:
the team decides which go into the graph in a separate review step.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Literal

from marginal.oic.domain.schema import Relation

PROPOSAL_MARKER = "<!-- marginal:proposal -->"
PROPOSAL_HEADING = "### 📚 marginal knowledge proposal"

PullRequestState = Literal["open", "merged", "closed"]

_HUNK_HEADER = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)")


@dataclass(frozen=True)
class ProposedClaim:
    subject: str
    relation: Relation
    object: str
    source: str = ""
    # Why, as a person wrote it; not part of the id.
    reason: str = ""
    # Who wrote the reason, when it's a reply to marginal; not part of the id.
    author: str = ""
    # The id of the accepted rule or decision it replaces, if any; not part of the id.
    replaces: str = ""

    @property
    def id(self) -> str:
        """Same subject, relation and object give the same id, so the review
        step can refer to a claim and spot one proposed again."""
        key = f"{self.subject}|{self.relation.value}|{self.object}"
        return hashlib.sha256(key.encode()).hexdigest()[:6]


def render_proposal(claims: list[ProposedClaim], state: PullRequestState) -> str:
    """The proposal comment for a PR in `state`."""
    lines = [PROPOSAL_MARKER, PROPOSAL_HEADING, ""]
    if state == "closed":
        lines.append("Closed without merging, so nothing is proposed.")
        return "\n".join(lines)
    if not claims:
        lines.append("No knowledge found in this PR.")
        return "\n".join(lines)
    intro = (
        "Merged. Proposed for the knowledge graph:"
        if state == "merged"
        else "When merged, this PR will propose:"
    )
    lines += [
        intro,
        "",
        "| id | subject | relation | object | why | source |",
        "|---|---|---|---|---|---|",
    ]
    for claim in claims:
        cells = [_code(claim.id), _code(claim.subject), claim.relation.value, _code(claim.object)]
        # A code span, like the other cells: `@team` in a comment mustn't ping anyone.
        cells.append(_code(claim.reason) if claim.reason else "")
        cells.append(_code(claim.source) if claim.source else "")
        lines.append(f"| {' | '.join(cells)} |")
    lines += [
        "",
        "These are candidates, not knowledge yet: the team reviews them before "
        "any goes into the graph.",
    ]
    return "\n".join(lines)


def _anchor(about: str, file: str, shown: dict[str, list[str]]) -> str:
    """`about` when it names a file of the PR, or a folder (ending in `/`) that
    holds one; else the evidence `file`."""
    if about in shown or (about.endswith("/") and any(f.startswith(about) for f in shown)):
        return about
    return file


def knowledge_claims(
    knowledge: Iterable[tuple[str, str, str, str, int, str, str, str]],
    files: Iterable[dict[str, object]],
) -> list[ProposedClaim]:
    """A claim for each `(kind, statement, about, file, line, quote, replaces, why)`
    a review reported whose quote is still on a line of `file` in the merged
    diff (a later push may have removed what the rule or decision rested on),
    and that has a `why` quoted from the PR's text: one without is the code restated (ADR 0015),
    as in a marker posted before reviews checked for one.

    The claim is about a path in the PR, so a reviewer can look it up by the
    files a later PR changes: `about` when it names one or a folder holding one,
    else `file`."""
    shown = {
        str(file["filename"]): [
            " ".join(text.split()) for _, text, _ in _patch_lines(str(file.get("patch") or ""))
        ]
        for file in files
    }
    relation = {"rule": Relation.CONSTRAINS, "decision": Relation.DECISION_ABOUT}
    claims = []
    for kind, statement, about, file, line, quote, replaces, why in knowledge:
        quote = " ".join(quote.split())
        still_there = bool(quote) and any(quote in text for text in shown.get(file, []))
        if kind in relation and still_there and why.strip():
            path = _anchor(about, file, shown)
            claims.append(
                ProposedClaim(
                    f"{kind}: {statement}",
                    relation[kind],
                    path,
                    f"{file}:{line}",
                    reason=why.strip(),
                    replaces=replaces,
                )
            )
    return list({claim.id: claim for claim in claims}.values())


def _code(value: str) -> str:
    """`value` as a code span that can't end early or split a table cell."""
    return "`" + value.replace("`", "'").replace("|", "\\|") + "`"


def _patch_lines(patch: str) -> Iterator[tuple[int, str, bool]]:
    """`(new line number, text, added)` for each line of the new file the patch shows."""
    number = None
    for row in patch.splitlines():
        header = _HUNK_HEADER.match(row)
        if header:
            number = int(header.group(1))
        elif number is not None and row[:1] in (" ", "+"):
            yield number, row[1:], row[:1] == "+"
            number += 1
