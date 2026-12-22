from pathlib import Path

import pytest

from marginal.config import (
    ConfigParseError,
    ConfigValidationError,
    MarginalConfig,
    ReviewTone,
    load_config,
)
from marginal.config.loader import parse_config

FULL_CONFIG = """
version: 1

review:
  enabled: true
  inline_comments: true
  max_comments: 8
  tone: concise

context:
  git_history: true
  code_graph: true
  cross_repository: false

ownership:
  codeowners: true
  notify_responsible: false

models:
  planner:
    provider: anthropic
    model: claude-sonnet
  reviewer:
    provider: openai
    model: codex

policies:
  - .marginal/policies/coding.md
  - .marginal/policies/architecture.md
  - .marginal/policies/review.md

anti_policies:
  - .marginal/anti-policies/accepted-tradeoffs.md

permissions:
  read:
    repository: true
    issues: true
    pull_requests: true
  write:
    comments: true
    labels: false
    approve: false
    push: false
    merge: false
"""


def write_config(repo_root: Path, contents: str) -> None:
    marginal_dir = repo_root / ".marginal"
    marginal_dir.mkdir(parents=True, exist_ok=True)
    (marginal_dir / "config.yaml").write_text(contents)


def test_missing_config_returns_defaults(tmp_path):
    config = load_config(tmp_path)

    assert config == MarginalConfig()
    assert config.review.enabled is True
    assert config.review.max_comments == 8
    assert config.review.max_prompt_tokens == 100_000
    assert config.review.max_reviews_per_pr == 20
    assert config.review.skip_rereview_paths == ["*.md", "*.rst"]
    assert config.review.later_push_min_severity == "high"
    assert config.review.tone == ReviewTone.CONCISE
    assert config.context.cross_repository is False
    assert config.ownership.notify_responsible is False
    assert config.models == {}
    assert config.policies == []
    assert config.anti_policies == []
    assert config.permissions.read.repository is True
    assert config.permissions.write.comments is True
    assert config.permissions.write.labels is False
    assert config.permissions.write.checks is False
    assert config.review.fail_on is None
    assert config.permissions.write.approve is False
    assert config.permissions.write.push is False
    assert config.permissions.write.merge is False


def test_empty_config_file_returns_defaults(tmp_path):
    write_config(tmp_path, "")

    assert load_config(tmp_path) == MarginalConfig()


def test_full_example_from_spec_parses(tmp_path):
    write_config(tmp_path, FULL_CONFIG)

    config = load_config(tmp_path)

    assert config.version == 1
    assert config.review.tone == ReviewTone.CONCISE
    assert config.models["planner"].provider == "anthropic"
    assert config.models["planner"].model == "claude-sonnet"
    assert config.models["reviewer"].provider == "openai"
    assert config.policies == [
        ".marginal/policies/coding.md",
        ".marginal/policies/architecture.md",
        ".marginal/policies/review.md",
    ]
    assert config.anti_policies == [".marginal/anti-policies/accepted-tradeoffs.md"]


def test_partial_config_merges_with_defaults(tmp_path):
    write_config(tmp_path, "review:\n  tone: strict\n")

    config = load_config(tmp_path)

    assert config.review.tone == ReviewTone.STRICT
    assert config.review.enabled is True
    assert config.review.max_comments == 8
    assert config.context == MarginalConfig().context


def test_unsupported_version_is_rejected(tmp_path):
    write_config(tmp_path, "version: 2\n")

    with pytest.raises(ConfigValidationError, match="unsupported config version"):
        load_config(tmp_path)


@pytest.mark.parametrize(
    ("setting", "replaced_by"),
    [
        ("confidence_threshold: 0.6", "quotes its evidence"),
        ("self_reflect: true", "second model call"),
    ],
)
def test_a_removed_review_setting_fails_with_what_replaced_it(tmp_path, setting, replaced_by):
    write_config(tmp_path, f"review:\n  {setting}\n")

    with pytest.raises(ConfigValidationError) as error:
        load_config(tmp_path)

    message = str(error.value)
    assert f"review.{setting.split(':')[0]} was removed" in message
    assert replaced_by in message
    assert "Delete it from .marginal/config.yaml" in message


@pytest.mark.parametrize("max_comments", [0, -1])
def test_non_positive_max_comments_is_rejected(tmp_path, max_comments):
    write_config(tmp_path, f"review:\n  max_comments: {max_comments}\n")

    with pytest.raises(ConfigValidationError):
        load_config(tmp_path)


def test_invalid_tone_is_rejected(tmp_path):
    write_config(tmp_path, "review:\n  tone: sarcastic\n")

    with pytest.raises(ConfigValidationError):
        load_config(tmp_path)


def test_anti_policies_that_are_not_a_list_of_paths_are_rejected(tmp_path):
    write_config(tmp_path, "anti_policies:\n  path: .marginal/anti-policies/tradeoffs.md\n")

    with pytest.raises(ConfigValidationError):
        load_config(tmp_path)


def test_unknown_top_level_key_is_rejected(tmp_path):
    write_config(tmp_path, "reviw:\n  enabled: false\n")

    with pytest.raises(ConfigValidationError):
        load_config(tmp_path)


def test_unknown_nested_key_is_rejected(tmp_path):
    write_config(tmp_path, "review:\n  enable: false\n")

    with pytest.raises(ConfigValidationError):
        load_config(tmp_path)


def test_incomplete_model_spec_is_rejected(tmp_path):
    write_config(tmp_path, "models:\n  planner:\n    provider: anthropic\n")

    with pytest.raises(ConfigValidationError):
        load_config(tmp_path)


def test_malformed_yaml_is_rejected(tmp_path):
    write_config(tmp_path, "review:\n  enabled: [true\n")

    with pytest.raises(ConfigParseError, match="invalid YAML"):
        load_config(tmp_path)


def test_non_mapping_top_level_is_rejected(tmp_path):
    write_config(tmp_path, "- just\n- a\n- list\n")

    with pytest.raises(ConfigParseError, match="expected a YAML mapping"):
        load_config(tmp_path)


def test_default_permissions_follow_least_privilege():
    permissions = MarginalConfig().permissions

    assert permissions.read.repository is True
    assert permissions.read.issues is True
    assert permissions.read.pull_requests is True
    assert permissions.write.comments is True
    assert permissions.write.labels is False
    assert permissions.write.approve is False
    assert permissions.write.push is False
    assert permissions.write.merge is False


def test_max_prompt_tokens_can_be_overridden(tmp_path):
    write_config(tmp_path, "review:\n  max_prompt_tokens: 50000\n")

    assert load_config(tmp_path).review.max_prompt_tokens == 50_000


@pytest.mark.parametrize(
    "max_prompt_tokens", ["0", "-1", "1.5", "100.0", "true", "'100000'", "high"]
)
def test_invalid_max_prompt_tokens_is_rejected(tmp_path, max_prompt_tokens):
    write_config(tmp_path, f"review:\n  max_prompt_tokens: {max_prompt_tokens}\n")

    with pytest.raises(ConfigValidationError, match="review.max_prompt_tokens"):
        load_config(tmp_path)


def test_max_reviews_per_pr_can_be_overridden(tmp_path):
    write_config(tmp_path, "review:\n  max_reviews_per_pr: 5\n")

    assert load_config(tmp_path).review.max_reviews_per_pr == 5


@pytest.mark.parametrize("max_reviews", ["0", "-1", "1.5", "true", "'20'", "many"])
def test_invalid_max_reviews_per_pr_is_rejected(tmp_path, max_reviews):
    write_config(tmp_path, f"review:\n  max_reviews_per_pr: {max_reviews}\n")

    with pytest.raises(ConfigValidationError, match="review.max_reviews_per_pr"):
        load_config(tmp_path)


def test_fail_on_takes_a_severity(tmp_path):
    write_config(tmp_path, "review:\n  fail_on: high\n")

    assert load_config(tmp_path).review.fail_on == "high"


def test_fail_on_rejects_anything_but_a_severity(tmp_path):
    write_config(tmp_path, "review:\n  fail_on: blocker\n")

    with pytest.raises(ConfigValidationError, match="review.fail_on"):
        load_config(tmp_path)


def test_proposals_are_off_unless_enabled():
    assert MarginalConfig().proposals.enabled is False
    assert parse_config("version: 1\nproposals:\n  enabled: true\n", "x").proposals.enabled is True


def test_proposals_ignore_paths_defaults_and_rejects_unknown_keys():
    assert MarginalConfig().proposals.ignore_paths == [
        "changelog.d/*",
        ".changeset/*",
        "CHANGELOG*",
        ".marginal/*",
    ]
    custom = parse_config("version: 1\nproposals:\n  ignore_paths: [docs/releases/*]\n", "x")
    assert custom.proposals.ignore_paths == ["docs/releases/*"]
    with pytest.raises(ConfigValidationError):
        parse_config("version: 1\nproposals:\n  unknown_key: true\n", "x")


def test_dependency_checks_are_off_with_no_internal_packages():
    assert MarginalConfig().dependencies.check is False
    assert MarginalConfig().dependencies.internal == []
    config = parse_config("version: 1\ndependencies:\n  internal: ['acme-*']\n", "x")
    assert config.dependencies.internal == ["acme-*"]


LEVEL_MODELS = """
models:
  reviewer: {provider: anthropic, model: claude-opus-5-5}
  light_reviewer: {provider: anthropic, model: claude-haiku-5-5}
"""


def test_review_levels_are_unset_by_default():
    levels = MarginalConfig().review.levels

    assert levels.light is None and levels.deep is None


def test_review_levels_take_a_model_role_an_effort_and_rules(tmp_path):
    write_config(
        tmp_path,
        LEVEL_MODELS
        + "review:\n  levels:\n"
        + "    light:\n      model: light_reviewer\n      effort: low\n      rules:\n"
        + "        - paths: ['docs/*']\n"
        + "        - max_changed_lines: 50\n"
        + "    deep:\n      model: reviewer\n      rules:\n"
        + "        - {paths: ['*/auth/*'], max_changed_lines: 10}\n"
        + "        - outside_callers: true\n",
    )

    levels = load_config(tmp_path).review.levels

    assert (levels.light.model, levels.light.effort) == ("light_reviewer", "low")
    assert [(r.paths, r.max_changed_lines) for r in levels.light.rules] == [
        (["docs/*"], None),
        (None, 50),
    ]
    assert levels.deep.effort is None
    assert [(r.paths, r.max_changed_lines, r.outside_callers) for r in levels.deep.rules] == [
        (["*/auth/*"], 10, None),
        (None, None, True),
    ]


def test_a_level_naming_a_missing_model_role_is_rejected(tmp_path):
    write_config(
        tmp_path,
        LEVEL_MODELS
        + "review:\n  levels:\n"
        + "    deep: {model: claude-opus-5-5, rules: [{outside_callers: true}]}\n",
    )

    with pytest.raises(ConfigValidationError, match="isn't a role in models"):
        load_config(tmp_path)


def test_levels_need_a_reviewer_for_the_standard_level(tmp_path):
    write_config(
        tmp_path,
        "models:\n  light_reviewer: {provider: anthropic, model: claude-haiku-5-5}\n"
        "review:\n  levels:\n    light: {model: light_reviewer, rules: [{paths: ['docs/*']}]}\n",
    )

    with pytest.raises(ConfigValidationError, match="needs models.reviewer"):
        load_config(tmp_path)


@pytest.mark.parametrize(
    ("level", "error"),
    [
        ("{model: light_reviewer}", "rules"),  # a level with no rules would never apply
        ("{model: light_reviewer, rules: []}", "rules"),
        ("{model: light_reviewer, rules: [{}]}", "at least one condition"),
        ("{model: light_reviewer, rules: [{paths: []}]}", "paths"),
        ("{model: light_reviewer, rules: [{max_changed_lines: 0}]}", "max_changed_lines"),
        ("{model: light_reviewer, rules: [{max_changed_lines: '50'}]}", "max_changed_lines"),
        ("{model: light_reviewer, rules: [{outside_callers: false}]}", "outside_callers"),
        ("{model: light_reviewer, rules: [{max_lines: 50}]}", "max_lines"),  # the old name
        ("{model: light_reviewer, effort: tiny, rules: [{paths: ['docs/*']}]}", "effort"),
        ("{model: light_reviewer, paths: ['docs/*'], rules: [{paths: ['a']}]}", "paths"),
    ],
)
def test_an_invalid_level_is_rejected(tmp_path, level, error):
    write_config(tmp_path, LEVEL_MODELS + f"review:\n  levels:\n    light: {level}\n")

    with pytest.raises(ConfigValidationError, match=error):
        load_config(tmp_path)


@pytest.mark.parametrize("value", [True, False])
def test_git_history_is_accepted_and_prints_deprecation_note_once(tmp_path, capsys, value):
    write_config(tmp_path, f"version: 1\ncontext:\n  git_history: {str(value).lower()}\n")

    first = load_config(tmp_path)
    second = load_config(tmp_path)

    assert first.context.git_history is value
    assert second.context.git_history is value
    err = capsys.readouterr().err
    note = (
        "marginal: note: context.git_history has no effect and will be removed; "
        "delete it from .marginal/config.yaml"
    )
    assert err.count(note) == 1


def test_omitting_git_history_prints_no_deprecation_note(tmp_path, capsys):
    write_config(tmp_path, "version: 1\ncontext:\n  code_graph: true\n")

    load_config(tmp_path)

    assert "git_history" not in capsys.readouterr().err
