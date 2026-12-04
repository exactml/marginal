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
    repos: list[str], *, port: int = DEFAULT_PORT, days: int = 30, open_browser: bool = True
) -> int:
    """Serve the UI on `127.0.0.1:port` until interrupted. It acts with the
    user's GITHUB_TOKEN, so it never listens beyond this machine."""
    try:
        import uvicorn

        from marginal.ui.outcomes import OutcomesSync, Throttle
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
    writable = PermissionsConfig(write=PermissionsWrite(comments=False, push=True))
    clients = {repo: GitHubClient(repo, writable) for repo in dict.fromkeys(repos)}
    url = f"http://127.0.0.1:{port}"
    print(f"marginal ui: {', '.join(clients)} at {url} (Ctrl+C to stop)", file=sys.stderr)
    if open_browser:
        webbrowser.open(url)
    # Outcomes only read; each sync worker gets its own read-only client.
    throttle = Throttle()  # one token, one lookup budget, however many repos
    outcomes = {
        repo: OutcomesSync(
            repo,
            lambda repo=repo: GitHubClient(repo, PermissionsConfig()),
            days=days,
            throttle=throttle,
        )
        for repo in clients
    }
    app = create_app(clients, outcomes=outcomes)
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
    return 0
