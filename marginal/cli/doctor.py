"""`marginal doctor`: check the config, credentials, and GitHub access up front."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import requests

from marginal.config.errors import ConfigError
from marginal.config.loader import CONFIG_RELATIVE_PATH, load_config
from marginal.config.schema import MarginalConfig, PermissionsConfig
from marginal.github.client import GitHubClient, github_api_url
from marginal.github.credentials import require_github_token
from marginal.github.errors import GitHubAuthenticationError, GitHubError, GitHubNotFoundError
from marginal.providers.base import DEFAULT_OLLAMA_BASE_URL
from marginal.providers.errors import MissingCredentialsError, ProviderError
from marginal.providers.factory import get_provider
from marginal.providers.pricing import LISTED_PROVIDERS, PRICES_VERSION, ModelPrice, price_for

# A local server answers fast or not at all.
_LOCAL_TIMEOUT = 3

_EFFORTS = ["low", "medium", "high", "xhigh", "max"]
# The providers that send `effort` to their API.
_EFFORT_PROVIDERS = {"anthropic", "openai"}

# (passed, message, fix): passed is None for a check that was skipped.
Check = tuple[bool | None, str, str | None]


def run_doctor(repo: str | None = None, path: str | Path = ".") -> int:
    """Print one line per setup check, with a fix under each failure.

    Checks that `.marginal/config.yaml` exists and is valid, that
    `models.reviewer` is set, that every configured model's provider is
    usable (SDK installed, API key env var set -- no model is called), what
    each review level costs (with notes on an unknown model ID or levels the
    wrong way round), that
    the permissions let `marginal review` read the PR (with only a note when
    `write.comments` is off), that `GITHUB_TOKEN` is set, and, with `repo`,
    that GitHub accepts the token and the repository is reachable (one
    read-only request). Nothing is posted.

    Returns 0 if every check passes (a skipped or noted one doesn't count), else 1.
    """
    failed = 0
    for passed, message, fix in _checks(repo, Path(path)):
        if passed is None:
            print(f"- {message}")
            if fix:
                print(f"    → {fix}")
        elif passed:
            print(f"✓ {message}")
        else:
            failed += 1
            print(f"✗ {message}")
            if fix:
                print(f"    → {fix}")
    print()
    print("All checks passed." if not failed else f"{failed} check(s) failed.")
    return 1 if failed else 0


def _checks(repo: str | None, path: Path) -> Iterator[Check]:
    config = yield from _config_check(path)
    if config is not None:
        yield from _model_checks(config)
        yield from _local_model_checks(config)
        yield from _level_checks(config)
        yield _permissions_check(config.permissions)
    yield from _github_checks(repo, config.permissions if config else PermissionsConfig())


def _config_check(path: Path) -> Iterator[Check]:
    if not (path / CONFIG_RELATIVE_PATH).is_file():
        yield False, ".marginal/config.yaml not found", "run `marginal init` to scaffold it"
        return None
    try:
        config = load_config(path, warn=False)
    except ConfigError as exc:
        yield False, str(exc), "fix the fields above in .marginal/config.yaml"
        return None
    yield True, ".marginal/config.yaml is valid", None
    if "git_history" in config.context.model_fields_set:
        yield (
            None,
            "context.git_history has no effect and will be removed",
            "delete context.git_history from .marginal/config.yaml",
        )
    return config


def _model_checks(config: MarginalConfig) -> Iterator[Check]:
    if "reviewer" not in config.models:
        yield (
            False,
            "models.reviewer is not set",
            "set models.reviewer's provider and model in .marginal/config.yaml",
        )
    for role, spec in config.models.items():
        # Building a provider reads its API key from the environment but calls nothing,
        # so a new provider is covered here without doctor knowing its key's name.
        try:
            get_provider(spec)
        except MissingCredentialsError as exc:
            yield (
                False,
                f"models.{role}: {exc}",
                "export it in your shell, and add it as a repository secret for CI",
            )
        except ProviderError as exc:
            yield False, f"models.{role}: {exc}", None
        else:
            yield True, f"models.{role}: {spec.provider} / {spec.model} is ready", None


def _local_model_checks(config: MarginalConfig) -> Iterator[Check]:
    """For each model served by Ollama, that its server answers and has the
    model pulled: one read-only request to the server's model list. A review
    would fail on either, so both are failures."""
    for role, spec in config.models.items():
        if spec.provider != "ollama":
            continue
        base = (spec.base_url or DEFAULT_OLLAMA_BASE_URL).rstrip("/")
        try:
            response = requests.get(f"{base}/models", timeout=_LOCAL_TIMEOUT)
        except requests.RequestException:
            yield (
                False,
                f"models.{role}: no Ollama server answers at {base}",
                f"start it with `ollama serve`, or set models.{role}.base_url to where it runs",
            )
            continue
        try:
            response.raise_for_status()
            served = {str(m.get("id")) for m in response.json().get("data", [])}
        except (requests.RequestException, ValueError, AttributeError, TypeError) as exc:
            yield (
                False,
                f"models.{role}: a server answers at {base} but gives no model list ({exc})",
                f"check models.{role}.base_url: Ollama serves its API under /v1",
            )
            continue
        # Ollama names a model without a tag as `:latest`.
        if spec.model in served or f"{spec.model}:latest" in served:
            yield True, f"models.{role}: ollama / {spec.model} is pulled at {base}", None
        else:
            yield (
                False,
                f"models.{role}: the Ollama server at {base} has no model {spec.model!r}",
                f"`ollama pull {spec.model}`, or check the spelling",
            )


def _level_checks(config: MarginalConfig) -> Iterator[Check]:
    """Notes that guide picking a model per review level: what each costs, a
    model ID marginal doesn't know, and levels the wrong way round. A note,
    never a failure: a team can have its reasons."""
    for role, spec in config.models.items():
        if spec.provider in LISTED_PROVIDERS and price_for(spec) is None:
            yield (
                None,
                f"models.{role}: {spec.model!r} isn't a {spec.provider} model marginal has a "
                f"price for (genai-prices {PRICES_VERSION}), so its cost can't be shown",
                "check the spelling; for a model newer than the price data, set "
                f"models.{role}.price",
            )
    reviewer = config.models.get("reviewer")
    levels = config.review.levels
    if reviewer is None:
        return
    if levels.light is None and levels.deep is None:
        yield (
            None,
            "review.levels is not set, so every file goes to models.reviewer",
            "a light level on a cheaper model cuts the cost of docs and small test changes",
        )
        return
    standard = price_for(reviewer)
    yield (
        None,
        f"review.levels.standard: {_describe(reviewer.provider, reviewer.model, None, standard)}",
        None,
    )
    for name, level in (("light", levels.light), ("deep", levels.deep)):
        if level is None:
            continue
        spec = config.models[level.model]
        price = price_for(spec)
        yield (
            None,
            f"review.levels.{name}: {_describe(spec.provider, spec.model, level.effort, price)}",
            None,
        )
        if level.effort is not None and spec.provider not in _EFFORT_PROVIDERS:
            yield (
                None,
                f"review.levels.{name}.effort is set, but the {spec.provider} provider ignores it",
                None,
            )
        local = any(m.provider == "ollama" and m.price is None for m in (spec, reviewer))
        if price is None or standard is None or local:
            continue  # an unpriced local model, or one marginal doesn't know: nothing to compare
        if name == "light" and _cost(price) > _cost(standard):
            yield (
                None,
                f"review.levels.light uses {spec.model}, which costs more than "
                f"models.reviewer ({reviewer.model})",
                "light is for docs and small test changes: give it a cheaper model",
            )
        if name == "deep" and _cost(price) < _cost(standard):
            yield (
                None,
                f"review.levels.deep uses {spec.model}, which costs less than "
                f"models.reviewer ({reviewer.model}), so risky files get a weaker review",
                "give deep a model at least as strong as models.reviewer",
            )
    light, deep = levels.light, levels.deep
    if (
        light
        and deep
        and light.effort
        and deep.effort
        and (_EFFORTS.index(light.effort) > _EFFORTS.index(deep.effort))
    ):
        yield (
            None,
            f"review.levels.light thinks harder ({light.effort}) than deep ({deep.effort})",
            "swap the two efforts",
        )


def _describe(provider: str, model: str, effort: str | None, price: ModelPrice | None) -> str:
    cost = (
        f"${price.input:g} in / ${price.output:g} out per million tokens"
        if price
        else "price unknown"
    )
    return f"{provider} / {model}" + (f", {effort} effort" if effort else "") + f" ({cost})"


def _cost(price: ModelPrice) -> float:
    """One number to rank models by price."""
    return price.input + price.output


def _permissions_check(permissions: PermissionsConfig) -> Check:
    if not permissions.read.pull_requests:
        return (
            False,
            "permissions.read.pull_requests is off, so `marginal review` can't read the PR",
            "set it to true in .marginal/config.yaml",
        )
    if not permissions.write.comments:
        # Not a failure: reviewing locally without --comment never posts.
        return (
            None,
            "permissions.write.comments is off, so `marginal review --comment` can't post "
            "(fine if you only review locally)",
            None,
        )
    return True, "permissions allow `marginal review --comment`", None


def _github_checks(repo: str | None, permissions: PermissionsConfig) -> Iterator[Check]:
    yield None, f"GitHub API: {github_api_url()}", None
    try:
        require_github_token()
    except GitHubAuthenticationError:
        yield (
            False,
            "GITHUB_TOKEN is not set",
            "export GITHUB_TOKEN=<token> (in Actions, pass secrets.GITHUB_TOKEN)",
        )
        return
    yield True, "GITHUB_TOKEN is set", None

    if repo is None:
        yield None, "Skipped GitHub access (pass --repo owner/name to check it)", None
        return
    try:
        GitHubClient(repo, permissions).get_repository()
    except GitHubAuthenticationError:
        yield (
            False,
            "GitHub rejected GITHUB_TOKEN",
            "the token is invalid or expired; create a new one",
        )
    except GitHubNotFoundError:
        yield (
            False,
            f"{repo} not found, or GITHUB_TOKEN can't see it",
            "check --repo, and that the token has access to the repository",
        )
    except GitHubError as exc:
        yield False, f"GitHub check for {repo} failed: {exc}", None
    except requests.RequestException as exc:
        yield False, f"couldn't reach GitHub: {exc}", "check your network connection"
    else:
        yield True, f"GitHub accepted GITHUB_TOKEN and {repo} is reachable", None
