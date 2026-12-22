"""Load and validate `.marginal/config.yaml` from a repository."""

from __future__ import annotations

import sys
from pathlib import Path

import yaml
from pydantic import ValidationError

from marginal.config.errors import ConfigParseError, ConfigValidationError
from marginal.config.schema import GIT_HISTORY_DEPRECATION, MarginalConfig

CONFIG_RELATIVE_PATH = Path(".marginal") / "config.yaml"

_warned_deprecated: set[str] = set()


def reset_deprecation_warnings() -> None:
    """Clear the per-run guard so a new CLI invocation warns again."""
    _warned_deprecated.clear()


def load_config(repo_root: str | Path = ".", *, warn: bool = True) -> MarginalConfig:
    """Load, parse, and validate `<repo_root>/.marginal/config.yaml`.

    Returns a fully-defaulted `MarginalConfig` if the file does not exist —
    a repository-local config is optional. Raises `ConfigParseError` if the
    file exists but is not valid YAML or is not a mapping at the top level,
    or `ConfigValidationError` if it parses but fails schema validation.
    Both are `ConfigError` subclasses.
    """
    config_path = Path(repo_root) / CONFIG_RELATIVE_PATH
    if not config_path.is_file():
        return MarginalConfig()
    return parse_config(config_path.read_text(), str(config_path), warn=warn)


def parse_config(text: str, source: str, *, warn: bool = True) -> MarginalConfig:
    """Parse and validate config `text`; `source` names it in error messages.

    Raises `ConfigParseError` or `ConfigValidationError`, as `load_config` does.
    """
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigParseError(f"{source}: invalid YAML\n{exc}") from exc

    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ConfigParseError(
            f"{source}: expected a YAML mapping at the top level, got {type(raw).__name__}"
        )

    try:
        config = MarginalConfig.model_validate(raw)
    except ValidationError as exc:
        raise ConfigValidationError(_format_validation_error(source, exc)) from exc

    if (
        warn
        and "git_history" in config.context.model_fields_set
        and "git_history" not in _warned_deprecated
    ):
        _warned_deprecated.add("git_history")
        print(f"marginal: note: {GIT_HISTORY_DEPRECATION}", file=sys.stderr)
    return config


def _format_validation_error(source: str, exc: ValidationError) -> str:
    lines = [f"{source}: invalid configuration"]
    for error in exc.errors():
        field = ".".join(str(part) for part in error["loc"]) or "<root>"
        lines.append(f"  - {field}: {error['msg']}")
    return "\n".join(lines)
