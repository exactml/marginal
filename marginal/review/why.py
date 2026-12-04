"""The reasons people wrote for a change, and the check that a piece of
knowledge quotes one instead of restating the code (ADR 0015).

A rule read off the code ("x must be over 20" from `if x > 20`) tells a
reviewer nothing the code doesn't. Knowledge is kept only when its `why` is
quoted from what a person wrote and adds words the code doesn't have.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from marginal.review.redact import redact_secrets
from marginal.review.schema import Knowledge

# Characters kept from each source, so a long PR body or commit log can't
# crowd the diff out of the prompt.
_SOURCE_CHARS = 4000
# Issues read from "Closes #N" in a PR body: one API call each.
MAX_LINKED_ISSUES = 3
# Words the quoted reason must add beyond the statement and the code line it rests on.
MIN_NEW_WORDS = 3
# Shorter quotes ("the", "because") match almost any text.
_MIN_QUOTE_CHARS = 12

# The text of a comment: after `#`, `//`, `/*`, `*` or `--` on a diff line.
_COMMENT = re.compile(r"(?:#|//|/\*|\*|--)\s?(.*)$")
_LINKED_ISSUE = re.compile(
    r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s*:?\s+#(\d+)\b", re.IGNORECASE
)
_WORD = re.compile(r"[a-z0-9]+")
# Function words and the words every reason uses: they add no reason of their own.
_STOPWORDS = frozenset(
    """a an and are as at be been but by can could did do does for from had has
    have if in into is it its may must need needs not of on or our should so
    such than that the their them then there these they this those to too
    was we were what when where which while who why will with would you your
    because since ensure ensures make makes keep keeps want wants always never
    only also more less over under""".split()
)

SOURCE_LABELS = {
    "pr_body": "PR title and description",
    "issue": "linked issue",
    "commit": "commit messages",
    "reply": "replies to marginal's comments",
}


def linked_issues(body: str) -> list[int]:
    """The issues `body` closes ("Closes #12", "fixes #7"), first ones first."""
    numbers = dict.fromkeys(int(n) for n in _LINKED_ISSUE.findall(body or ""))
    return list(numbers)[:MAX_LINKED_ISSUES]


def why_section(sources: dict[str, str]) -> str | None:
    """The prompt section with what people wrote about the change, or None."""
    parts = [
        f"--- {SOURCE_LABELS[name]} ({name}) ---\n{redact_secrets(text)[:_SOURCE_CHARS]}"
        for name, text in sources.items()
        if name in SOURCE_LABELS and text.strip()
    ]
    if not parts:
        return None
    return (
        "What people wrote about this change. A business rule or decision's why_quote "
        "must be copied from here (or from a comment in the diff): name the source "
        "in why_from.\n\n" + "\n\n".join(parts)
    )


def has_stated_why(knowledge: Knowledge, sources: dict[str, str], diff: str) -> bool:
    """Whether `knowledge` quotes its reason from the source it names, and the
    quote says more than the statement and the code line already do. The
    quote itself is what's kept as the reason, so the model can't reword it."""
    text = (
        _comments(diff)
        if knowledge.why_from == "code_comment"
        else sources.get(knowledge.why_from, "")
    )
    quote = _normalize(knowledge.why_quote)
    if len(quote) < _MIN_QUOTE_CHARS or quote not in _normalize(redact_secrets(text)):
        return False
    known = _words(knowledge.statement, knowledge.evidence.quote)
    return len(_words(knowledge.why_quote) - known) >= MIN_NEW_WORDS


def _comments(diff: str) -> str:
    """The comments on the diff's lines, without the code around them."""
    found = (_COMMENT.search(line[1:]) for line in diff.splitlines() if line[:1] in "+- ")
    return "\n".join(m.group(1) for m in found if m)


def _words(*texts: str) -> set[str]:
    """Content words, with code names split at `_` and case: `maxRetries` → max, retries."""
    split = (re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", t) for t in texts)
    return {w for t in split for w in _WORD.findall(t.lower()) if w not in _STOPWORDS}


def _normalize(text: str) -> str:
    return " ".join(text.split()).lower()


def commit_text(messages: Iterable[str]) -> str:
    """Commit messages as one source, newest last."""
    return "\n\n".join(m.strip() for m in messages if m and m.strip())
