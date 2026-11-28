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
