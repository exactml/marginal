from unittest.mock import MagicMock, patch

import pytest
from starlette.testclient import TestClient

from marginal.github.errors import GitHubAPIError, GitHubNotFoundError
from marginal.ui.server import create_app

PATH = ".marginal/knowledge/paths/shop/p1.yaml"
ACCEPTED = ".marginal/knowledge/paths/shop/a1.yaml"
PROPOSALS = {
    "default_branch": "main",
    "pull_request": {"number": 7},
    "claims": [{"path": PATH}],
    "accepted": [{"path": ACCEPTED}],
}
VALID = "repo: shop\nkind: rule\nstatement: Discounts stack additively.\nabout: shop/discounts.py\n"
WRITE = {"x-marginal-ui": "1"}


@pytest.fixture
def github():
    return MagicMock()


@pytest.fixture
def ui(github, tmp_path):
    (tmp_path / "index.html").write_text("<!doctype html><title>marginal</title>")
    with patch("marginal.ui.server.load_proposals", return_value=PROPOSALS) as load:
        yield (
            TestClient(create_app({"acme/shop": github}, tmp_path), base_url="http://127.0.0.1"),
            load,
        )


def test_proposals_are_read_once_and_refreshed_on_request(ui):
    client, load = ui
    assert client.get("/api/proposals").json()["repo"] == "acme/shop"
    client.get("/api/proposals")
    assert load.call_count == 1
    client.get("/api/proposals?refresh=1")
    assert load.call_count == 2


@pytest.mark.parametrize(
    ("env", "server_url"),
    [(None, "https://github.com"), ("https://ghe.example.com/", "https://ghe.example.com")],
)
def test_proposals_name_the_server_the_pages_links_go_to(ui, monkeypatch, env, server_url):
    client, _ = ui
    if env:
        monkeypatch.setenv("GITHUB_SERVER_URL", env)
    assert client.get("/api/proposals").json()["server_url"] == server_url


def test_reject_deletes_the_claim_file_on_the_knowledge_branch(ui, github):
    client, load = ui
    response = client.post("/api/claims/reject", json={"path": PATH}, headers=WRITE)

    assert response.json() == {"ok": True}
    github.delete_file.assert_called_once_with(
        PATH, "marginal/knowledge", "Reject claim p1 (marginal ui)"
    )
    client.get("/api/proposals")
    assert load.call_count == 2  # a write drops the cache


def test_edit_commits_valid_yaml_and_refuses_an_invalid_claim(ui, github):
    client, _ = ui
    ok = client.post("/api/claims/edit", json={"path": PATH, "text": VALID}, headers=WRITE)
    bad = client.post("/api/claims/edit", json={"path": PATH, "text": "kind: maybe"}, headers=WRITE)

    assert ok.json() == {"ok": True}
    github.update_file.assert_called_once_with(
        PATH, VALID, "marginal/knowledge", "Edit claim p1 (marginal ui)"
    )
    assert bad.status_code == 400


def test_writes_need_the_header_and_a_path_in_the_open_proposal(ui, github):
    client, _ = ui
    no_header = client.post("/api/claims/reject", json={"path": PATH})
    other_file = client.post("/api/claims/reject", json={"path": "README.md"}, headers=WRITE)

    assert no_header.status_code == 403
    assert other_file.status_code == 404
    github.delete_file.assert_not_called()


def test_a_request_for_another_host_is_refused(github, tmp_path):
    with patch("marginal.ui.server.load_proposals", return_value=PROPOSALS):
        client = TestClient(
            create_app({"acme/shop": github}, tmp_path), base_url="http://evil.test"
        )
        assert client.get("/api/proposals").status_code == 400


def test_a_github_error_is_reported_not_raised(github, tmp_path):
    github.delete_file.side_effect = GitHubAPIError(409, "conflict")
    with patch("marginal.ui.server.load_proposals", return_value=PROPOSALS):
        client = TestClient(
            create_app({"acme/shop": github}, tmp_path), base_url="http://localhost"
        )
        response = client.post("/api/claims/reject", json={"path": PATH}, headers=WRITE)
    assert response.status_code == 502 and "conflict" in response.json()["error"]


def test_the_frontend_is_served_or_a_build_hint_shown(github, tmp_path):
    with patch("marginal.ui.server.load_proposals", return_value=PROPOSALS):
        empty = TestClient(create_app({"acme/shop": github}, tmp_path), base_url="http://localhost")
        assert empty.get("/").status_code == 503
        (tmp_path / "index.html").write_text("<title>marginal</title>")
        built = TestClient(create_app({"acme/shop": github}, tmp_path), base_url="http://localhost")
        assert "marginal" in built.get("/").text


def test_marginal_ui_needs_a_token(monkeypatch, capsys):
    from marginal.cli import main

    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    assert main(["ui", "--repo", "acme/shop", "--no-browser"]) == 1
    assert "GITHUB_TOKEN" in capsys.readouterr().err


def test_marginal_ui_serves_on_localhost_only(monkeypatch):
    from marginal.cli import main

    monkeypatch.setenv("GITHUB_TOKEN", "ghp_x")
    with patch("uvicorn.run") as run:
        assert main(["ui", "--repo", "acme/shop", "--port", "5200", "--no-browser"]) == 0
    assert run.call_args.kwargs["host"] == "127.0.0.1" and run.call_args.kwargs["port"] == 5200


def test_an_accepted_claim_is_removed_or_edited_through_the_knowledge_pr(ui, github):
    client, _ = ui
    github.update_file.side_effect = GitHubNotFoundError(404, "Not Found")

    client.post("/api/claims/reject", json={"path": ACCEPTED, "intent": "remove"}, headers=WRITE)
    client.post("/api/claims/edit", json={"path": ACCEPTED, "text": VALID}, headers=WRITE)

    github.delete_file.assert_called_once_with(
        ACCEPTED, "marginal/knowledge", "Remove accepted claim a1 (marginal ui)"
    )
    # Not on the knowledge branch yet: the edit adds it there.
    github.create_file.assert_called_once_with(
        ACCEPTED, VALID, "marginal/knowledge", "Edit claim a1 (marginal ui)"
    )


def test_with_no_open_knowledge_pr_a_change_opens_one(github, tmp_path):
    data = {**PROPOSALS, "pull_request": None, "claims": []}
    with (
        patch("marginal.ui.server.load_proposals", return_value=data),
        patch("marginal.ui.server.prepare_knowledge_branch", return_value=(None, True)) as prep,
        patch("marginal.ui.server.open_knowledge_pr") as open_pr,
    ):
        client = TestClient(
            create_app({"acme/shop": github}, tmp_path), base_url="http://localhost"
        )
        response = client.post(
            "/api/claims/reject", json={"path": ACCEPTED, "intent": "remove"}, headers=WRITE
        )

    assert response.json() == {"ok": True}
    prep.assert_called_once_with(github, "main")
    github.delete_file.assert_called_once()
    open_pr.assert_called_once_with(github, "main")


def test_rejecting_a_proposed_edit_puts_the_accepted_text_back(github, tmp_path):
    # The proposal edits accepted claim a1: both share its file.
    data = {
        **PROPOSALS,
        "claims": [{"path": ACCEPTED, "change": "edit", "text": "edited"}],
        "accepted": [{"path": ACCEPTED, "text": VALID}],
    }
    with patch("marginal.ui.server.load_proposals", return_value=data):
        client = TestClient(
            create_app({"acme/shop": github}, tmp_path), base_url="http://localhost"
        )
        rejected = client.post("/api/claims/reject", json={"path": ACCEPTED}, headers=WRITE)
        removed = client.post(
            "/api/claims/reject", json={"path": ACCEPTED, "intent": "remove"}, headers=WRITE
        )

    assert rejected.json() == removed.json() == {"ok": True}
    github.update_file.assert_called_once_with(
        ACCEPTED, VALID, "marginal/knowledge", "Reject the edit to claim a1 (marginal ui)"
    )
    github.delete_file.assert_called_once_with(
        ACCEPTED, "marginal/knowledge", "Remove accepted claim a1 (marginal ui)"
    )


def test_removing_a_claim_that_is_only_proposed_is_refused(ui, github):
    client, _ = ui
    response = client.post(
        "/api/claims/reject", json={"path": PATH, "intent": "remove"}, headers=WRITE
    )
    assert response.status_code == 400
    github.delete_file.assert_not_called()


def test_outcomes_start_the_first_sync_and_refresh_on_request(github, tmp_path):
    outcomes = MagicMock(never_synced=True)
    outcomes.start.return_value = True
    outcomes.snapshot.return_value = {
        "repo": "acme/shop",
        "days": 30,
        "synced_at": None,
        "syncing": {"done": 0, "total": 3},
        "error": None,
        "prs": [],
    }
    with patch("marginal.ui.server.load_proposals", return_value=PROPOSALS):
        client = TestClient(
            create_app({"acme/shop": github}, tmp_path, outcomes={"acme/shop": outcomes}),
            base_url="http://localhost",
        )
        assert client.get("/api/outcomes").json()["syncing"]["total"] == 3
        client.get("/api/outcomes")  # still never synced: not started again
        assert outcomes.start.call_count == 1
        assert client.post("/api/outcomes/sync").status_code == 403
        client.post("/api/outcomes/sync", headers=WRITE)
    assert outcomes.start.call_count == 2


def test_a_session_is_looked_up_by_number_with_throttling_and_clear_errors(github, tmp_path):
    from marginal.ui.outcomes import Throttled

    outcomes = MagicMock(never_synced=False)
    outcomes.lookup.side_effect = [
        {"number": 12},
        {"number": 13, "reviewed": False},
        Throttled(7.2),
        GitHubNotFoundError(404, "Not Found"),
    ]
    with patch("marginal.ui.server.load_proposals", return_value=PROPOSALS):
        client = TestClient(
            create_app({"acme/shop": github}, tmp_path, outcomes={"acme/shop": outcomes}),
            base_url="http://localhost",
        )
        found = client.get("/api/sessions/12")
        unreviewed = client.get("/api/sessions/13")
        throttled = client.get("/api/sessions/14")
        missing = client.get("/api/sessions/15")

    assert found.json() == {"number": 12}
    # A PR marginal didn't review is still found, marked as such.
    assert unreviewed.json() == {"number": 13, "reviewed": False}
    assert throttled.status_code == 429 and throttled.headers["retry-after"] == "7"
    assert (
        missing.status_code == 404
        and "isn't a pull request in acme/shop" in missing.json()["error"]
    )


def test_outcomes_merge_every_repo_with_each_pr_labelled(github, tmp_path):
    def snapshot(repo, synced, prs):
        sync = MagicMock(never_synced=False)
        sync.snapshot.return_value = {
            "repo": repo,
            "days": 30,
            "synced_at": synced,
            "syncing": None,
            "error": None,
            "prs": [{"number": n, "updated_at": u, "repo": repo} for n, u in prs],
        }
        return sync

    outcomes = {
        "acme/shop": snapshot("acme/shop", "2026-12-04T10:00:00", [(3, "2026-12-03")]),
        "acme/api": snapshot("acme/api", "2026-12-04T09:00:00", [(3, "2026-12-04")]),
    }
    with patch("marginal.ui.server.load_proposals", return_value=PROPOSALS):
        app = create_app({"acme/shop": github, "acme/api": github}, tmp_path, outcomes=outcomes)
        client = TestClient(app, base_url="http://localhost")
        merged = client.get("/api/outcomes").json()
        repos = client.get("/api/repos").json()
        unknown = client.get("/api/proposals?repo=acme/other")

    assert merged["repos"] == ["acme/shop", "acme/api"]
    assert [(p["repo"], p["number"]) for p in merged["prs"]] == [("acme/api", 3), ("acme/shop", 3)]
    assert merged["synced_at"] == "2026-12-04T09:00:00"  # the oldest sync
    assert repos == {"repos": ["acme/shop", "acme/api"]}
    assert unknown.status_code == 404


def test_a_write_goes_to_the_repo_it_names(github, tmp_path):
    other = MagicMock()
    with patch("marginal.ui.server.load_proposals", return_value=PROPOSALS):
        app = create_app({"acme/shop": github, "acme/api": other}, tmp_path)
        client = TestClient(app, base_url="http://localhost")
        client.post("/api/claims/reject", json={"path": PATH, "repo": "acme/api"}, headers=WRITE)

    other.delete_file.assert_called_once()
    github.delete_file.assert_not_called()


def test_a_repo_that_isnt_text_is_an_unknown_repo_not_a_crash(ui, github):
    client, _ = ui
    response = client.post(
        "/api/claims/reject", json={"path": PATH, "repo": ["acme/shop"]}, headers=WRITE
    )
    assert response.status_code == 404
