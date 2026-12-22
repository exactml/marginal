from unittest.mock import MagicMock, patch

import pytest
import requests

from marginal.cli import main
from marginal.cli.doctor import run_doctor
from marginal.github.errors import GitHubAPIError, GitHubAuthenticationError, GitHubNotFoundError


@pytest.fixture(autouse=True)
def no_local_server():
    """Tests never reach a real Ollama server; a test's own patch overrides this one."""
    with patch(
        "marginal.cli.doctor.requests.get", side_effect=requests.ConnectionError("no server")
    ):
        yield


REVIEWER = "models:\n  reviewer:\n    provider: anthropic\n    model: claude-sonnet-5\n"


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A repo where every check passes; tests break one thing each."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".marginal").mkdir()
    (tmp_path / ".marginal" / "config.yaml").write_text(f"version: 1\n{REVIEWER}")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_test")
    with patch("marginal.cli.doctor.GitHubClient") as cls:
        yield cls


def _write_config(tmp_path, text):
    (tmp_path / ".marginal" / "config.yaml").write_text(text)


def test_all_checks_pass(repo, capsys):
    exit_code = main(["doctor", "--repo", "acme/widgets"])

    assert exit_code == 0
    assert capsys.readouterr().out == (
        "✓ .marginal/config.yaml is valid\n"
        "✓ models.reviewer: anthropic / claude-sonnet-5 is ready\n"
        "- review.levels is not set, so every file goes to models.reviewer\n"
        "    → a light level on a cheaper model cuts the cost of docs and small test changes\n"
        "✓ permissions allow `marginal review --comment`\n"
        "- GitHub API: https://api.github.com\n"
        "✓ GITHUB_TOKEN is set\n"
        "✓ GitHub accepted GITHUB_TOKEN and acme/widgets is reachable\n"
        "\n"
        "All checks passed.\n"
    )
    repo.assert_called_once()
    assert repo.call_args.args[0] == "acme/widgets"
    repo.return_value.get_repository.assert_called_once_with()


def test_prints_the_api_url_in_use_even_without_a_token(repo, monkeypatch, capsys):
    monkeypatch.setenv("GITHUB_API_URL", "https://ghe.example.com/api/v3")
    monkeypatch.delenv("GITHUB_TOKEN")

    main(["doctor"])

    assert "- GitHub API: https://ghe.example.com/api/v3\n" in capsys.readouterr().out


def test_without_repo_skips_the_github_call_and_still_passes(repo, capsys):
    exit_code = main(["doctor"])

    assert exit_code == 0
    out = capsys.readouterr().out
    assert "- Skipped GitHub access (pass --repo owner/name to check it)\n" in out
    repo.assert_not_called()


def test_missing_config_points_at_init(repo, tmp_path, capsys):
    (tmp_path / ".marginal" / "config.yaml").unlink()

    exit_code = main(["doctor"])

    assert exit_code == 1
    out = capsys.readouterr().out
    assert "✗ .marginal/config.yaml not found\n    → run `marginal init` to scaffold it\n" in out
    assert "models." not in out
    assert "1 check(s) failed." in out


def test_invalid_config_names_the_field_without_a_traceback(repo, tmp_path, capsys):
    _write_config(tmp_path, f"version: 1\n{REVIEWER}review:\n  max_comments: 0\n")

    exit_code = main(["doctor"])

    assert exit_code == 1
    out = capsys.readouterr().out
    assert "✗ " in out and "review.max_comments" in out
    assert "Traceback" not in out


def test_invalid_yaml_is_reported(repo, tmp_path, capsys):
    _write_config(tmp_path, "version: [1\n")

    assert main(["doctor"]) == 1
    assert "invalid YAML" in capsys.readouterr().out


def test_missing_reviewer_is_reported(repo, tmp_path, capsys):
    _write_config(tmp_path, "version: 1\n")

    exit_code = main(["doctor"])

    assert exit_code == 1
    assert "✗ models.reviewer is not set\n" in capsys.readouterr().out


@pytest.mark.parametrize("value", [None, ""])
def test_missing_or_empty_provider_key_is_reported_by_name(repo, monkeypatch, capsys, value):
    if value is None:
        monkeypatch.delenv("ANTHROPIC_API_KEY")
    else:
        monkeypatch.setenv("ANTHROPIC_API_KEY", value)

    exit_code = main(["doctor"])

    assert exit_code == 1
    out = capsys.readouterr().out
    assert "✗ models.reviewer: " in out and "ANTHROPIC_API_KEY" in out
    assert "repository secret" in out


def test_every_configured_model_is_checked(repo, tmp_path, capsys):
    _write_config(
        tmp_path,
        f"version: 1\n{REVIEWER}  planner:\n    provider: openai\n    model: gpt-5\n",
    )

    exit_code = main(["doctor"])

    assert exit_code == 1
    out = capsys.readouterr().out
    assert "✓ models.reviewer:" in out
    assert "✗ models.planner: " in out and "OPENAI_API_KEY" in out


def test_unknown_provider_is_reported(repo, tmp_path, capsys):
    _write_config(tmp_path, "version: 1\nmodels:\n  reviewer:\n    provider: acme\n    model: x\n")

    assert main(["doctor"]) == 1
    assert "✗ models.reviewer: unsupported model provider 'acme'" in capsys.readouterr().out


def test_read_pull_requests_off_is_a_failure(repo, tmp_path, capsys):
    _write_config(
        tmp_path, f"version: 1\n{REVIEWER}permissions:\n  read:\n    pull_requests: false\n"
    )

    exit_code = main(["doctor"])

    assert exit_code == 1
    assert (
        "✗ permissions.read.pull_requests is off, so `marginal review` can't read the PR\n"
        in capsys.readouterr().out
    )


def test_write_comments_off_is_informational_not_a_failure(repo, tmp_path, capsys):
    _write_config(tmp_path, f"version: 1\n{REVIEWER}permissions:\n  write:\n    comments: false\n")

    exit_code = main(["doctor"])

    assert exit_code == 0
    out = capsys.readouterr().out
    assert (
        "- permissions.write.comments is off, so `marginal review --comment` can't post "
        "(fine if you only review locally)\n" in out
    )
    assert "All checks passed." in out


def test_missing_github_token_skips_the_github_call(repo, monkeypatch, capsys):
    monkeypatch.delenv("GITHUB_TOKEN")

    exit_code = main(["doctor", "--repo", "acme/widgets"])

    assert exit_code == 1
    out = capsys.readouterr().out
    assert "✗ GITHUB_TOKEN is not set\n" in out
    assert "reachable" not in out
    repo.assert_not_called()


@pytest.mark.parametrize(
    "error, line",
    [
        (GitHubAuthenticationError("rejected"), "✗ GitHub rejected GITHUB_TOKEN\n"),
        (GitHubNotFoundError(404, "Not Found"), "✗ acme/widgets not found, or GITHUB_TOKEN"),
        (GitHubAPIError(500, "boom"), "✗ GitHub check for acme/widgets failed: GitHub API error"),
        (requests.ConnectionError("no route"), "✗ couldn't reach GitHub: no route\n"),
    ],
)
def test_github_failures_are_reported(repo, capsys, error, line):
    repo.return_value.get_repository.side_effect = error

    exit_code = main(["doctor", "--repo", "acme/widgets"])

    assert exit_code == 1
    assert line in capsys.readouterr().out


def test_help_doctor_prints_its_usage(capsys):
    assert main(["help", "doctor"]) == 0
    assert "usage: marginal doctor" in capsys.readouterr().out


def _levels(light="haiku", deep="reviewer", light_effort="low", deep_effort="high", extra=""):
    return (
        "version: 1\nmodels:\n"
        "  reviewer: {provider: anthropic, model: claude-opus-5-5}\n"
        "  haiku: {provider: anthropic, model: claude-haiku-5-5}\n"
        "  fable: {provider: anthropic, model: claude-fable-5-1}\n"
        f"{extra}"
        "review:\n  levels:\n"
        f"    light: {{model: {light}, effort: {light_effort}, rules: [{{paths: ['docs/*']}}]}}\n"
        f"    deep: {{model: {deep}, effort: {deep_effort}, rules: [{{outside_callers: true}}]}}\n"
    )


def test_each_level_is_listed_with_its_price(repo, tmp_path, capsys):
    _write_config(tmp_path, _levels())

    assert main(["doctor"]) == 0

    out = capsys.readouterr().out
    assert (
        "- review.levels.standard: anthropic / claude-opus-5-5 "
        "($4 in / $20 out per million tokens)\n"
    ) in out
    assert (
        "- review.levels.light: anthropic / claude-haiku-5-5, low effort "
        "($0.1 in / $0.5 out per million tokens)\n"
    ) in out
    assert "costs more" not in out and "costs less" not in out


def test_levels_the_wrong_way_round_are_noted_not_failed(repo, tmp_path, capsys):
    _write_config(
        tmp_path, _levels(light="fable", deep="haiku", light_effort="high", deep_effort="low")
    )

    assert main(["doctor"]) == 0

    out = capsys.readouterr().out
    assert (
        "- review.levels.light uses claude-fable-5-1, which costs more than models.reviewer" in out
    )
    assert (
        "- review.levels.deep uses claude-haiku-5-5, which costs less than models.reviewer" in out
    )
    assert "- review.levels.light thinks harder (high) than deep (low)" in out


def test_a_model_marginal_doesnt_know_is_noted(repo, tmp_path, capsys):
    _write_config(
        tmp_path, "version: 1\nmodels:\n  reviewer: {provider: anthropic, model: claude-opsu-5-5}\n"
    )

    assert main(["doctor"]) == 0

    out = capsys.readouterr().out
    assert (
        "- models.reviewer: 'claude-opsu-5-5' isn't a anthropic model marginal has a price for"
        in out
    )
    assert "→ check the spelling" in out


def test_a_local_model_is_not_flagged_or_compared(repo, tmp_path, capsys):
    _write_config(
        tmp_path,
        _levels(light="mac", extra="  mac: {provider: ollama, model: qwen2.5-coder:7b}\n"),
    )

    main(["doctor"])

    out = capsys.readouterr().out
    assert "ollama / qwen2.5-coder:7b, low effort ($0 in / $0 out per million tokens)" in out
    assert "isn't a ollama model" not in out and "costs more" not in out
    assert "- review.levels.light.effort is set, but the ollama provider ignores it" in out


def test_a_priced_local_model_is_compared(repo, tmp_path, capsys):
    _write_config(
        tmp_path,
        _levels(
            light="mac",
            extra="  mac: {provider: ollama, model: qwen3, price: {input: 50, output: 50}}\n",
        ),
    )

    main(["doctor"])

    assert "costs more" in capsys.readouterr().out


def _ollama_config(tmp_path, model="qwen3", base_url=None):
    config = tmp_path / ".marginal" / "config.yaml"
    config.parent.mkdir(parents=True, exist_ok=True)
    base = f"\n    base_url: {base_url}" if base_url else ""
    config.write_text(
        f"version: 1\nmodels:\n  reviewer:\n    provider: ollama\n    model: {model}{base}\n"
    )
    return tmp_path


def _served(*ids):
    response = MagicMock()
    response.json.return_value = {"data": [{"id": i} for i in ids]}
    return response


def test_doctor_finds_a_pulled_ollama_model_tagged_latest(tmp_path, capsys):
    path = _ollama_config(tmp_path)
    with patch("marginal.cli.doctor.requests.get", return_value=_served("qwen3:latest")) as get:
        run_doctor(path=path)
    get.assert_called_once_with("http://localhost:11434/v1/models", timeout=3)
    assert "ollama / qwen3 is pulled" in capsys.readouterr().out


def test_doctor_fails_on_an_ollama_model_that_isnt_pulled(tmp_path, capsys):
    path = _ollama_config(tmp_path, model="qwen3:8b")
    with patch("marginal.cli.doctor.requests.get", return_value=_served("llama3:latest")):
        assert run_doctor(path=path) == 1
    out = capsys.readouterr().out
    assert "has no model 'qwen3:8b'" in out and "ollama pull qwen3:8b" in out


def test_doctor_fails_when_no_ollama_server_answers(tmp_path, capsys):
    path = _ollama_config(tmp_path, base_url="http://gpu-box:11434/v1")
    with patch("marginal.cli.doctor.requests.get", side_effect=requests.ConnectionError("refused")):
        assert run_doctor(path=path) == 1
    assert "no Ollama server answers at http://gpu-box:11434/v1" in capsys.readouterr().out


@pytest.mark.parametrize(
    "response",
    [
        MagicMock(**{"raise_for_status.side_effect": requests.HTTPError("404 Not Found")}),
        MagicMock(**{"json.return_value": {"data": None}}),
    ],
    ids=["http-error", "no-model-list"],
)
def test_doctor_says_when_an_ollama_server_answers_without_a_model_list(tmp_path, capsys, response):
    path = _ollama_config(tmp_path)
    with patch("marginal.cli.doctor.requests.get", return_value=response):
        assert run_doctor(path=path) == 1
    out = capsys.readouterr().out
    assert "answers at http://localhost:11434/v1 but gives no model list" in out
    assert "ollama serve" not in out


def test_doctor_reports_deprecated_git_history_as_a_note(repo, tmp_path, capsys):
    _write_config(tmp_path, f"version: 1\n{REVIEWER}context:\n  git_history: true\n")

    exit_code = main(["doctor"])

    assert exit_code == 0
    captured = capsys.readouterr()
    assert "- context.git_history has no effect and will be removed\n" in captured.out
    assert "→ delete context.git_history from .marginal/config.yaml\n" in captured.out
    assert "git_history" not in captured.err
