from pathlib import Path

import pytest


def working_tree_file(path: str, ref: str) -> str | None:
    """Stand-in for `GitHubClient.get_file`: the test's working directory plays
    the PR's base commit, so `.marginal/` files a test writes are what a
    review loads."""
    file = Path(path)
    return file.read_text() if file.is_file() else None


@pytest.fixture(autouse=True)
def _no_github_output(monkeypatch):
    """CI sets `GITHUB_OUTPUT`: unset, so a review under test neither reads
    the PR's threads again for a verdict nor writes to the runner's file."""
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)


@pytest.fixture(autouse=True)
def _github_com(monkeypatch):
    """Actions sets these, to a GHES host on a GHES runner: unset, so tests
    see the github.com defaults."""
    monkeypatch.delenv("GITHUB_API_URL", raising=False)
    monkeypatch.delenv("GITHUB_SERVER_URL", raising=False)
    monkeypatch.delenv("GITHUB_GRAPHQL_URL", raising=False)


@pytest.fixture(autouse=True)
def _reset_deprecation_warnings():
    """Clear the per-run config deprecation guard before every test."""
    from marginal.config.loader import reset_deprecation_warnings

    reset_deprecation_warnings()
