"""`marginal ui`: serve the local web UI for one repository."""

from __future__ import annotations

import sys
import webbrowser

from marginal.config.schema import PermissionsConfig, PermissionsWrite
from marginal.github.client import GitHubClient
from marginal.github.credentials import require_github_token
from marginal.github.errors import GitHubAuthenticationError

DEFAULT_PORT = 5100


def run_ui(
    repo: str, *, port: int = DEFAULT_PORT, days: int = 30, open_browser: bool = True
) -> int:
    """Serve the UI on `127.0.0.1:port` until interrupted. It acts with the
    user's GITHUB_TOKEN, so it never listens beyond this machine."""
    try:
        import uvicorn

        from marginal.ui.outcomes import OutcomesSync
        from marginal.ui.server import create_app
    except ImportError:
        print(
            "marginal ui: the UI isn't installed. Install it with:\n\n"
            '  pip install "marginal-review[ui]"',
            file=sys.stderr,
        )
        return 2
    try:
        require_github_token()
    except GitHubAuthenticationError as exc:
        print(
            f"marginal ui: {exc} (for example: export GITHUB_TOKEN=$(gh auth token))",
            file=sys.stderr,
        )
        return 1
    # Reject and edit commit to the knowledge PR's branch, as the token's user.
    client = GitHubClient(
        repo, PermissionsConfig(write=PermissionsWrite(comments=False, push=True))
    )
    url = f"http://127.0.0.1:{port}"
    print(f"marginal ui: {repo} at {url} (Ctrl+C to stop)", file=sys.stderr)
    if open_browser:
        webbrowser.open(url)
    # Outcomes only read; each sync worker gets its own read-only client.
    outcomes = OutcomesSync(repo, lambda: GitHubClient(repo, PermissionsConfig()), days=days)
    app = create_app(client, repo, outcomes=outcomes)
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
    return 0
