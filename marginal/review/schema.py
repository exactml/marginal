"""The finding a model reports, and the checks marginal runs on it."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, field_validator

__all__ = [
    "MAX_FINDINGS_PER_REVIEW",
    "Checks",
    "Evidence",
    "Finding",
    "FindingsResponse",
    "Knowledge",
    "MAX_KNOWLEDGE_PER_REVIEW",
    "Recheck",
    "RecheckResponse",
    "Severity",
]


class Severity(str, Enum):
    """How serious a finding is."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


def _every_field_required(schema: dict) -> None:
    """Make every field required on the wire, without a default.

    The model must fill each one (a finding with no trigger or evidence should
    be the model's explicit answer, not an omission), and strict structured
    output doesn't take `default`. Python callers can still leave them out.
    """
    for prop in schema.get("properties", {}).values():
        prop.pop("default", None)
    schema["required"] = list(schema.get("properties", {}))


class Evidence(BaseModel):
    """One line of code a finding rests on, quoted exactly."""

    model_config = ConfigDict(extra="forbid", json_schema_extra=_every_field_required)

    file: str
    line: int
    quote: str


@dataclass(frozen=True)
class Checks:
    """What marginal verified about one finding, with no model call."""

    # One entry per evidence item: whether its quote was found at its line.
    quotes: tuple[bool, ...]
    trigger_concrete: bool
    # A verified quote lies outside the diff's hunks: a caller or nearby code.
    caller_shown: bool

    @property
    def quotes_verified(self) -> int:
        return sum(self.quotes)

    @property
    def quotes_not_found(self) -> int:
        return len(self.quotes) - self.quotes_verified


class Finding(BaseModel):
    """One finding as the model reports it -- what goes wrong, what triggers
    it, the code it rests on, and what it had to assume -- before marginal
    checks it (`marginal.review.evidence`)."""

    model_config = ConfigDict(extra="forbid", json_schema_extra=_every_field_required)

    file: str
    line: int | None = None
    severity: Severity
    # A few words naming the problem, for the summary's findings table.
    title: str = ""
    message: str
    # The concrete input, state or call path that makes it go wrong.
    trigger: str = ""
    # The lines it rests on, quoted exactly; the prompt asks for 1-3.
    evidence: list[Evidence] = Field(default_factory=list)
    # What must be true that the model couldn't see.
    assumptions: list[str] = Field(default_factory=list)
    # The issue was on the base branch already and this PR doesn't cause it.
    # `decide` clears it when a verified quote is on a line the PR added.
    pre_existing: bool = False
    # The id of the accepted rule or decision it rests on; marginal clears one
    # that wasn't in the prompt, so `marginal stats` counts real citations only.
    cites: str = ""

    # Set by `marginal.review.evidence.decide`; never part of the model's output.
    _checks: Checks | None = PrivateAttr(default=None)
    # Set by marginal on a later push: minor, and in code unchanged since the
    # last review, so it's posted but never fails the verdict.
    _reviewed_before: bool = PrivateAttr(default=False)
    # Set by marginal to the `LevelCall.key()` of the call that found it.
    _by: str | None = PrivateAttr(default=None)
    # Set by marginal on a split review: what that call read (`seen_text`).
    _seen: str | None = PrivateAttr(default=None)
    # Set on one a registry lookup found, not the model.
    _dependency: bool = PrivateAttr(default=False)

    @property
    def checks(self) -> Checks | None:
        return self._checks

    @property
    def reviewed_before(self) -> bool:
        return self._reviewed_before

    @property
    def by(self) -> str | None:
        return self._by

    @property
    def seen(self) -> str | None:
        return self._seen

    @property
    def dependency(self) -> bool:
        return self._dependency

    @field_validator("message")
    @classmethod
    def _strip_leaked_structure(cls, message: str) -> str:
        """Drop a trailing fragment of the tool call itself, which a model can
        write into the string (seen: `...fractional cents.', 'file'] ,`)."""
        return _LEAKED_STRUCTURE.sub("", message) or message


# A closing quote, comma, a quoted field name, then only punctuation that
# closes a list/object to the end. shortcut: matches the shapes seen so far;
# widen it if a leak with a letter after the field name (`'severity': 'high'}`) shows up.
_LEAKED_STRUCTURE = re.compile(
    r"""\s*['"]\s*,\s*['"](?:file|line|severity|message|trigger|evidence|assumptions)['"]?"""
    r"""[^A-Za-z]*[\]}][^A-Za-z]*$"""
)


# A model can return at most this many findings from one review -- well above
# `config.review.max_comments`'s default, so that setting has real findings
# left to cap rather than just passing everything through.
MAX_FINDINGS_PER_REVIEW = 20


# Business knowledge a review may report alongside its findings: few, so the
# model reports what the diff states plainly rather than everything it can infer.
MAX_KNOWLEDGE_PER_REVIEW = 5


class Knowledge(BaseModel):
    """A business rule or decision the diff states, as the model reads it.

    A candidate for the knowledge proposal a merged PR posts, never a finding;
    it is kept only if its evidence quote is found in the diff."""

    model_config = ConfigDict(extra="forbid", json_schema_extra=_every_field_required)

    kind: Literal["rule", "decision"]
    statement: str
    # The file the rule or decision is about.
    about: str
    evidence: Evidence
    # The id of an accepted rule or decision this one replaces, or "" for none.
    replaces: str = ""
    # The business reason, copied from what was written about the change, and
    # where: without one, it's the code restated, not knowledge (ADR 0015).
    why_quote: str = ""
    why_from: Literal["pr_body", "issue", "commit", "reply", ""] = ""


class FindingsResponse(BaseModel):
    """Structured-output wrapper: the bounded list of findings for one review,
    plus any business knowledge the diff states."""

    model_config = ConfigDict(extra="forbid", json_schema_extra=_every_field_required)

    findings: list[Finding] = Field(max_length=MAX_FINDINGS_PER_REVIEW)
    # `maxItems` tells the model the cap; the validator enforces it without rejecting.
    knowledge: list[Knowledge] = Field(
        default_factory=list, json_schema_extra={"maxItems": MAX_KNOWLEDGE_PER_REVIEW}
    )

    @field_validator("knowledge", mode="before")
    @classmethod
    def _keep_the_first_valid_knowledge(cls, knowledge: object) -> list[Knowledge]:
        # Cut and skip, never reject: knowledge is a side output, and a long list or
        # a malformed item must not cost the review its findings.
        kept: list[Knowledge] = []
        for item in knowledge if isinstance(knowledge, list) else []:
            if len(kept) == MAX_KNOWLEDGE_PER_REVIEW:
                break
            try:
                kept.append(Knowledge.model_validate(item))
            except ValueError:
                continue
        return kept


class Recheck(BaseModel):
    """`marginal compact`'s verdict on one still-open finding."""

    model_config = ConfigDict(extra="forbid")

    id: int
    still_applies: bool
    reason: str
    # A person's comment id that disputes this finding, if any.
    dismissed_by: int | None = None


class RecheckResponse(BaseModel):
    """Structured-output wrapper: one verdict per re-checked finding."""

    model_config = ConfigDict(extra="forbid")

    results: list[Recheck]
