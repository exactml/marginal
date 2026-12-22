"""Scaffold a new repository for marginal: `marginal init`."""

from __future__ import annotations

from importlib.resources import files
from pathlib import Path
from typing import Literal

import yaml

from marginal.config.schema import MarginalConfig

CONFIG_FILE = Path(".marginal") / "config.yaml"
POLICIES_DIR = Path(".marginal") / "policies"
POLICIES_README = POLICIES_DIR / "README.md"
WORKFLOW_FILE = Path(".github") / "workflows" / "marginal.yml"
# `--factory` copies every skill the Claude Code plugin ships here, for a team
# that commits them instead of installing the plugin.
SKILLS_DIR = Path(".claude") / "skills"

InitStatus = Literal["created", "skipped", "overwritten"]

POLICIES_README_TEMPLATE = """\
# Review policies

Add repository-specific review guidance as Markdown files in this directory.
List the files you want `marginal review` to load in `.marginal/config.yaml`
under `policies`.

Suggested files include:

- `security.md` for security and privacy requirements
- `testing.md` for test and coverage expectations
- `architecture.md` for boundaries and design constraints

Keep each policy focused on a rule, its rationale, and the code it applies to.
"""

WORKFLOW_TEMPLATE = """\
name: marginal

on:
  pull_request:
    # ready_for_review: a draft is skipped (review.skip_drafts), so review it
    # once it's marked ready rather than waiting for the next push.
    # closed: a merged PR posts its knowledge proposal (proposals.enabled).
    types: [opened, synchronize, reopened, ready_for_review, closed]

# One review per PR at a time: two runs started by quick successive pushes
# would each miss the other's review and post the same header twice.
concurrency:
  group: marginal-${{ github.event.pull_request.number }}
  cancel-in-progress: false

jobs:
  review:
    # A PR closed without merging has nothing to review or propose, and
    # marginal's own knowledge PR holds claims to triage, not code.
    if: >-
      (github.event.action != 'closed' || github.event.pull_request.merged)
      && !(github.head_ref == 'marginal/knowledge'
        && github.event.pull_request.head.repo.full_name == github.repository)
    runs-on: ubuntu-latest
    # Fail fast if a run stalls (~2m median) instead of waiting GitHub's 6h default.
    timeout-minutes: 10
    permissions:
      pull-requests: write
      # Resolving a review thread (marginal closes ones a later push fixed)
      # needs contents: write; marginal never pushes.
      contents: write
    steps:
      - uses: exactml/marginal-action@v1
        with:
          github-token: ${{ secrets.GITHUB_TOKEN }}
          # Only the key for the provider in .marginal/config.yaml is used;
          # the other secret can stay unset.
          anthropic-api-key: ${{ secrets.ANTHROPIC_API_KEY }}
          openai-api-key: ${{ secrets.OPENAI_API_KEY }}
"""

NEXT_STEPS = """\
Next steps -- pick one provider:

  1. In .marginal/config.yaml, set the reviewer model:

       models:
         reviewer:
           provider: anthropic    # or: openai
           model: <model id>

  2. Add that provider's API key as a repository secret:

       gh secret set ANTHROPIC_API_KEY    # provider: anthropic
       gh secret set OPENAI_API_KEY       # provider: openai

The workflow already passes both secrets, so nothing else needs editing.
Open a pull request to get your first review.

Optional: `marginal init --factory` adds marginal's Claude Code skills, such as
`/marginal-pair` (review local changes before pushing). Each runs only when typed.
"""


def run_init(path: str | Path = ".", force: bool = False, factory: bool = False) -> int:
    """Scaffold marginal's config, policy guide, and GitHub workflow under
    `path`, and with `factory` every Claude Code skill marginal ships.

    Each artifact is skipped if it already exists, unless `force` is set. A
    forced write is reported as an overwrite so reruns are distinguishable
    from a fresh scaffold. Always returns 0.
    """
    root = Path(path)
    config_yaml = _commented(
        yaml.safe_dump(
            MarginalConfig().model_dump(mode="json", exclude={"context": {"git_history"}}),
            sort_keys=False,
        )
    )

    _report(".marginal/config.yaml", _write_file(root / CONFIG_FILE, config_yaml, force))
    _report(".marginal/policies/", _make_dir(root / POLICIES_DIR, force))
    _report(
        ".marginal/policies/README.md",
        _write_file(root / POLICIES_README, POLICIES_README_TEMPLATE, force),
    )
    _report(
        ".github/workflows/marginal.yml",
        _write_file(root / WORKFLOW_FILE, WORKFLOW_TEMPLATE, force),
    )
    if factory:
        for name, text in _skills():
            label = (SKILLS_DIR / name / "SKILL.md").as_posix()
            _report(label, _write_file(root / SKILLS_DIR / name / "SKILL.md", text, force))

    print()
    print("marginal is ready.")
    print()
    print(NEXT_STEPS, end="")
    return 0


LEVELS_HELP = """\
  # Review levels, off while both are null: send each changed file to a
  # cheaper or a deeper model by rules, with no extra model call. A file no
  # rule matches stays on models.reviewer (the "standard" level).
  # To turn one on, add its model under `models` and replace null, e.g.:
  #   light:
  #     model: scout              # a role under models
  #     effort: low               # low|medium|high|xhigh|max; Anthropic and OpenAI
  #     rules:                    # ANY rule matches -> light
  #       - paths: ["docs/*", "*.md", "*.rst"]
  #       - paths: ["tests/*", "*_test.*", "test_*.*"]
  #         max_changed_lines: 50 # ALL conditions in one rule must hold
  #   deep:                       # checked before light
  #     model: reviewer           # a level can reuse a model at a higher effort
  #     effort: high
  #     rules:
  #       - paths: ["*/auth/*"]
  #       - outside_callers: true # changes code called outside the diff
  # `marginal doctor` prices each level and flags levels the wrong way round.
"""

MODELS_HELP = """\
# The models marginal calls, by role. marginal never picks one for you.
#   reviewer  required: reviews every file no level rule takes
#   scout     optional: a cheaper model for review.levels.light
#   auditor   optional: a stronger model for review.levels.deep
# Any role name other than reviewer is yours to choose.
# e.g.:
#   reviewer: {provider: anthropic, model: <model id>}  # or: openai, ollama, claude-code
#   scout: {provider: anthropic, model: <a cheaper model id>}
# A model's cost uses its list price; to override it (USD per million tokens):
#   reviewer: {provider: openai, model: <model id>, price: {input: 1.25, output: 10}}
"""


def _commented(config_yaml: str) -> str:
    """The schema's defaults, with how to pick models and levels written above them."""
    levels = "  levels:\n    light: null\n    deep: null\n"
    for anchor, help_text in ((levels, LEVELS_HELP), ("models: {}\n", MODELS_HELP)):
        if anchor not in config_yaml:  # the schema changed: move the help text
            raise RuntimeError(f"init template lost its anchor: {anchor!r}")
        config_yaml = config_yaml.replace(anchor, help_text + anchor)
    return config_yaml


def _skills() -> list[tuple[str, str]]:
    """`(name, SKILL.md text)` for every skill in the package, by name."""
    shipped = files("marginal") / "skills"
    return sorted(
        (skill.name, (skill / "SKILL.md").read_text("utf-8"))
        for skill in shipped.iterdir()
        if (skill / "SKILL.md").is_file()
    )


def _write_file(target: Path, content: str, force: bool) -> InitStatus:
    if target.exists():
        if not force:
            return "skipped"
        status: InitStatus = "overwritten"
    else:
        status = "created"
    target.parent.mkdir(parents=True, exist_ok=True)
    # newline="": keep "\n" on Windows too, so a written file matches its source.
    target.write_text(content, encoding="utf-8", newline="")
    return status


def _make_dir(target: Path, force: bool) -> InitStatus:
    if target.exists():
        if not force:
            return "skipped"
        target.mkdir(parents=True, exist_ok=True)
        return "overwritten"
    target.mkdir(parents=True, exist_ok=True)
    return "created"


def _report(label: str, status: InitStatus) -> None:
    if status == "created":
        print(f"✓ Created {label}")
    elif status == "overwritten":
        print(f"↻ Overwrote {label}")
    else:
        print(f"- Skipped {label} (already exists)")
