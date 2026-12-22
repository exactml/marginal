"""Typed schema for `.marginal/config.yaml`.

These models define structure and defaults only. They intentionally do not
validate the *semantics* of a setting (e.g. whether a `models.*.provider` is
a provider marginal actually supports) — that belongs to the component that
consumes it.
"""

from __future__ import annotations

from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SUPPORTED_CONFIG_VERSION = 1


class ReviewTone(str, Enum):
    """Review communication style."""

    CONCISE = "concise"
    DETAILED = "detailed"
    FORMAL = "formal"
    FRIENDLY = "friendly"
    STRICT = "strict"
    EDUCATIONAL = "educational"


# Settings a config may still carry from an older release, and why each went.
_REMOVED_REVIEW_SETTINGS = {
    "confidence_threshold": (
        "findings no longer carry a self-rated confidence; each one quotes its "
        "evidence, and a finding is posted only if marginal finds a quote at its "
        "line and the trigger names real code"
    ),
    "self_reflect": "it was a second model call that only lowered confidence",
}


class ReviewConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="before")
    @classmethod
    def _reject_removed_settings(cls, data: object) -> object:
        if isinstance(data, dict):
            for key, why in _REMOVED_REVIEW_SETTINGS.items():
                if key in data:
                    raise ValueError(
                        f"review.{key} was removed: {why}. Delete it from .marginal/config.yaml"
                    )
        return data

    enabled: bool = True
    inline_comments: bool = True
    max_comments: int = Field(default=8, gt=0)
    # Ceiling on the built review prompt's estimated size, checked before any
    # model call -- marginal bills the user's own API key, so an unexpectedly
    # huge prompt is skipped rather than paid for. Strict so a stray `true` or
    # `"100k"` is a config error instead of being coerced into a number.
    max_prompt_tokens: int = Field(default=100_000, gt=0, strict=True)
    # Every push to a PR is a paid review, so an agent pushing dozens of times
    # would otherwise have no ceiling. Past this many, `--comment` stops.
    max_reviews_per_pr: int = Field(default=20, gt=0, strict=True)
    # The verdict fails when a finding the PR introduced, at or above this
    # severity, is still open; off, the verdict only informs.
    fail_on: Literal["critical", "high", "medium", "low"] | None = None
    # Changed files never sent to the model: machine-written, so a finding on
    # them is noise, and often huge, so they'd eat `max_prompt_tokens`. A
    # pattern with no `/` matches the file name in any directory; one with a
    # `/` matches the whole path. Setting this replaces the defaults.
    ignore_paths: list[str] = Field(
        default_factory=lambda: [
            "*.lock",
            "package-lock.json",
            "pnpm-lock.yaml",
            "go.sum",
            "*.min.js",
            "*.min.css",
            "*_pb2.py",
            "*_pb2_grpc.py",
            "*.pb.go",
            "*.snap",
            # `*` crosses `/`, so these catch a snapshot directory at any depth.
            "__snapshots__/*",
            "*/__snapshots__/*",
        ]
    )
    # After the first review, a push that changes only files matching these
    # (same rules as `ignore_paths`) gets no model call; `[]` turns it off.
    skip_rereview_paths: list[str] = Field(default_factory=lambda: ["*.md", "*.rst"])
    # After the first review, a new finding below this severity whose evidence
    # is all on code the push didn't change is posted tagged "on code reviewed
    # before" and never fails the verdict, so fix loops converge without
    # hiding anything; `null` lets every finding block.
    later_push_min_severity: Literal["critical", "high", "medium", "low"] | None = "high"
    tone: ReviewTone = ReviewTone.CONCISE
    # With `--comment`, these PRs get no review posted and no model call:
    # unfinished (drafts), machine-written (bot authors), or opted out by
    # label. Each one would otherwise spend the team's API key.
    skip_drafts: bool = True
    skip_bots: bool = True
    skip_labels: list[str] = Field(default_factory=lambda: ["skip-review"])
    # Route each changed file to a cheaper or deeper model; unset, every file
    # goes to `models.reviewer` (the `standard` level).
    levels: ReviewLevels = Field(default_factory=lambda: ReviewLevels())


Effort = Literal["low", "medium", "high", "xhigh", "max"]


class LevelRule(BaseModel):
    """One rule: a file matches when every condition set here holds."""

    model_config = ConfigDict(extra="forbid")

    # Matched like `ignore_paths`.
    paths: list[str] | None = Field(default=None, min_length=1)
    # Lines the diff adds or removes in the file, not the file's length.
    max_changed_lines: int | None = Field(default=None, gt=0, strict=True)
    # A definition the file changes is called outside the diff (code graph).
    outside_callers: Literal[True] | None = None

    @model_validator(mode="after")
    def _needs_a_condition(self) -> LevelRule:
        if self.paths is None and self.max_changed_lines is None and self.outside_callers is None:
            raise ValueError(
                "a rule needs at least one condition: paths, max_changed_lines or outside_callers"
            )
        return self


class Level(BaseModel):
    """A model role, how hard it thinks, and the rules that send a file to it."""

    model_config = ConfigDict(extra="forbid")

    # A role in `models`, never a model ID: the team names every model.
    model: str = Field(min_length=1)
    effort: Effort | None = None
    # A file gets this level when any rule matches.
    rules: list[LevelRule] = Field(min_length=1)


class ReviewLevels(BaseModel):
    """`deep` rules are checked first, then `light`; anything else is `standard`."""

    model_config = ConfigDict(extra="forbid")

    light: Level | None = None
    deep: Level | None = None


GIT_HISTORY_DEPRECATION = (
    "context.git_history has no effect and will be removed; delete it from .marginal/config.yaml"
)


class ContextConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Deprecated: accepted for compatibility, ignored, and slated for removal.
    git_history: bool = True
    code_graph: bool = True
    # A SCIP index your workflow builds, relative to the repo root; read
    # when the file exists, for the files it covers. Other files, or all of
    # them without a readable index, use the built-in graph.
    scip_index: str = "index.scip"
    # Secure default: cross-repository access is permission-controlled and
    # must be turned on explicitly.
    cross_repository: bool = False


class OwnershipConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    codeowners: bool = True
    # Secure default: marginal must not notify anyone unless explicitly
    # configured to.
    notify_responsible: bool = False


class ProposalsConfig(BaseModel):
    """Knowledge proposals (ADR 0011): a merged PR's rules, decisions and
    dependencies, posted as one comment for the team to review."""

    model_config = ConfigDict(extra="forbid")

    # Off by default: when on, every review also asks the model for business
    # rules and decisions, which costs output tokens.
    enabled: bool = False
    # Changed files whose claims are never proposed: release-note fragments
    # and marginal's own files make noisy or stale knowledge. Matched like
    # `review.ignore_paths`; setting this replaces the defaults.
    ignore_paths: list[str] = Field(
        default_factory=lambda: [
            "changelog.d/*",
            ".changeset/*",
            "CHANGELOG*",
            ".marginal/*",
        ]
    )


class DependenciesConfig(BaseModel):
    """Checks on the packages a PR adds or bumps in `pyproject.toml`,
    `requirements*.txt` or `package.json`, against their public registry."""

    model_config = ConfigDict(extra="forbid")

    # Off by default: when on, the names of added and bumped packages go to
    # PyPI, npm and GitHub, which a team should choose, not find out about.
    check: bool = False
    # Your own packages, from a private index: glob patterns (`acme-*`) that
    # are never flagged as missing from the public registry, and are flagged
    # when a public package has the same name.
    internal: list[str] = Field(default_factory=list)


class ModelPriceOverride(BaseModel):
    """USD per million tokens, for a model whose list price doesn't apply: a
    negotiated rate, a model newer than marginal's price data, or one the
    team hosts. A cache price left out is charged at `input`."""

    model_config = ConfigDict(extra="forbid")

    input: float = Field(ge=0)
    output: float = Field(ge=0)
    cache_read: float | None = Field(default=None, ge=0)
    cache_write: float | None = Field(default=None, ge=0)


class ModelSpec(BaseModel):
    """A single model role assignment, parsed structurally only."""

    model_config = ConfigDict(extra="forbid")

    provider: str = Field(min_length=1)
    model: str = Field(min_length=1)
    base_url: str | None = None
    price: ModelPriceOverride | None = None


class PermissionsRead(BaseModel):
    model_config = ConfigDict(extra="forbid")

    repository: bool = True
    issues: bool = True
    pull_requests: bool = True


class PermissionsWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # The one write default that's on — it's the core feature.
    comments: bool = True
    labels: bool = False
    # Post the verdict as a `marginal` check run on the head commit.
    checks: bool = False
    approve: bool = False
    push: bool = False
    merge: bool = False


class PermissionsConfig(BaseModel):
    """Agent permissions. Defaults follow least privilege."""

    model_config = ConfigDict(extra="forbid")

    read: PermissionsRead = Field(default_factory=PermissionsRead)
    write: PermissionsWrite = Field(default_factory=PermissionsWrite)


class MarginalConfig(BaseModel):
    """Root of `.marginal/config.yaml`."""

    model_config = ConfigDict(extra="forbid")

    version: int = SUPPORTED_CONFIG_VERSION
    review: ReviewConfig = Field(default_factory=ReviewConfig)
    context: ContextConfig = Field(default_factory=ContextConfig)
    ownership: OwnershipConfig = Field(default_factory=OwnershipConfig)
    proposals: ProposalsConfig = Field(default_factory=ProposalsConfig)
    dependencies: DependenciesConfig = Field(default_factory=DependenciesConfig)
    models: dict[str, ModelSpec] = Field(default_factory=dict)
    policies: list[str] = Field(default_factory=list)
    anti_policies: list[str] = Field(default_factory=list)
    permissions: PermissionsConfig = Field(default_factory=PermissionsConfig)

    @field_validator("version")
    @classmethod
    def _check_supported_version(cls, version: int) -> int:
        if version != SUPPORTED_CONFIG_VERSION:
            raise ValueError(
                f"unsupported config version {version!r} "
                f"(marginal currently supports version {SUPPORTED_CONFIG_VERSION})"
            )
        return version

    @model_validator(mode="after")
    def _check_level_models(self) -> MarginalConfig:
        levels = self.review.levels
        for name, level in (("light", levels.light), ("deep", levels.deep)):
            if level is not None and level.model not in self.models:
                raise ValueError(
                    f"review.levels.{name}.model is {level.model!r}, which isn't a role "
                    f"in models (set: {', '.join(sorted(self.models)) or 'none'})"
                )
        if (levels.light or levels.deep) and "reviewer" not in self.models:
            raise ValueError("review.levels needs models.reviewer for the standard level")
        return self
