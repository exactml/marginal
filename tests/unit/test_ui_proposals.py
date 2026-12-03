from unittest.mock import MagicMock

from marginal.ui.proposals import is_claim_file, load_proposals

PAYMENTS = "def charge(amount):\n    check_token()\n    return gateway.charge(amount)\n"


def _client(open_pr=True, files=None, texts=None):
    client = MagicMock()
    client.get_repository.return_value = {"default_branch": "main"}
    client.list_files.return_value = [".marginal/knowledge/paths/shop/a1.yaml"]
    pulls = [
        {
            "number": 7,
            "state": "open",
            "title": "marginal: knowledge to review",
            "html_url": "https://github.com/acme/shop/pull/7",
            "head": {"sha": "h1"},
        }
    ]
    client.list_pull_requests.return_value = pulls if open_pr else []
    client.get_pull_request_files.return_value = files or [
        {"filename": ".marginal/knowledge/paths/shop/p1.yaml", "status": "added"},
        {"filename": ".marginal/knowledge/paths/app/p2.yaml", "status": "added"},
        {"filename": ".marginal/knowledge/paths/shop/old.yaml", "status": "removed"},
        {"filename": ".marginal/knowledge/rejected/r1.yaml", "status": "added"},
    ]
    texts = texts or {
        "main": {
            ".marginal/knowledge/paths/shop/a1.yaml": "repo: shop\nkind: rule\n"
            "statement: Prices are rounded half-up.\nabout: shop/pricing.py\n",
            "app/payments.py": PAYMENTS,
        },
        "h1": {
            ".marginal/knowledge/paths/shop/p1.yaml": "repo: shop\nkind: decision\n"
            "statement: Discounts stack additively.\nabout: shop/discounts.py\npr: 40\n",
            ".marginal/knowledge/paths/app/p2.yaml": "repo: shop\nkind: rule\n"
            "statement: Don't flag the token check in payments; it is intended.\n"
            "about: app/payments.py\nsource: app/payments.py:2\npr: 41\n",
        },
    }
    client.get_files.side_effect = lambda paths, ref: {
        p: t for p, t in texts[ref].items() if p in paths
    }
    return client


def test_proposals_come_worst_first_with_flags_and_evidence():
    result = load_proposals(_client())

    assert result["pull_request"]["number"] == 7 and result["accepted"] == 1
    first, second = result["claims"]
    assert first["id"] == "p2" and first["level"] == "critical"
    assert first["flags"][0]["id"] == "silences"
    assert first["evidence"]["line"] == 2
    assert first["evidence"]["lines"][1] == {"n": 2, "text": "    check_token()"}
    assert second["id"] == "p1" and second["level"] is None and second["flags"] == []
    assert second["text"].startswith("repo: shop")


def test_removed_and_rejected_files_are_not_proposals():
    paths = [c["path"] for c in load_proposals(_client())["claims"]]
    assert ".marginal/knowledge/paths/shop/old.yaml" not in paths
    assert not any("rejected" in p for p in paths)


def test_no_open_knowledge_pr_means_no_proposals():
    result = load_proposals(_client(open_pr=False))
    assert result["pull_request"] is None and result["claims"] == []


def test_is_claim_file():
    assert is_claim_file(".marginal/knowledge/repo/a.yaml")
    assert not is_claim_file(".marginal/knowledge/rejected/a.yaml")
    assert not is_claim_file(".marginal/config.yaml")
