from marginal.oic.domain.schema import Relation
from marginal.oic.services.proposals import (
    PROPOSAL_MARKER,
    ProposedClaim,
    knowledge_claims,
    render_proposal,
)


def _file(filename, patch=""):
    return {"filename": filename, "patch": patch}


WHY = "Marketing promised it for the 2026 campaign."


def _triples(claims):
    return [(c.subject, c.relation, c.object) for c in claims]


def test_claim_id_is_stable_and_depends_only_on_the_triple():
    a = ProposedClaim("x", Relation.DEPENDS_ON, "y", "a.txt:1")
    b = ProposedClaim("x", Relation.DEPENDS_ON, "y", "b.txt:9")

    assert a.id == b.id
    assert a.id != ProposedClaim("x", Relation.INSTALLS, "y").id


def test_render_says_what_state_the_pr_is_in():
    claim = ProposedClaim("widgets", Relation.DEPENDS_ON, "requests", "pyproject.toml:4")

    merged = render_proposal([claim], "merged")

    assert merged.startswith(PROPOSAL_MARKER)
    assert "Proposed for the knowledge graph" in merged and claim.id in merged
    assert "candidates" in merged
    assert "will propose" in render_proposal([claim], "open")
    assert "nothing is proposed" in render_proposal([claim], "closed")
    assert "No knowledge found" in render_proposal([], "merged")


def test_render_keeps_table_cells_intact():
    odd = ProposedClaim("a|b", Relation.OWNED_BY, "x`y")

    text = render_proposal([odd], "merged")

    assert "`a\\|b`" in text and "`x'y`" in text


def test_review_knowledge_is_kept_only_while_its_quote_is_in_the_merged_diff():
    files = [_file("shop/pricing.py", "@@ -1,1 +1,2 @@\n x = 1\n+if total >= 100:\n")]
    pricing, refund = "shop/pricing.py", "shop/refund.py"
    knowledge = [
        (
            "rule",
            "Orders of 100 or more ship free.",
            pricing,
            pricing,
            2,
            "if  total >= 100:",
            "",
            WHY,
        ),
        ("decision", "Refunds take 3 days.", refund, refund, 9, "DAYS = 3", "", WHY),
        ("opinion", "Looks fine.", pricing, pricing, 1, "x = 1", "", WHY),
        # Quoted, but no reason anyone wrote: the code restated (or a marker from
        # before reviews asked for one).
        (
            "rule",
            "Totals of 100 or more qualify.",
            pricing,
            pricing,
            2,
            "if total >= 100:",
            "",
            " ",
        ),
    ]

    claims = knowledge_claims(knowledge, files)

    assert _triples(claims) == [
        ("rule: Orders of 100 or more ship free.", Relation.CONSTRAINS, "shop/pricing.py")
    ]
    assert claims[0].source == "shop/pricing.py:2"
    assert claims[0].reason == WHY


def test_review_knowledge_about_something_not_a_path_points_at_its_evidence_file():
    files = [_file("shop/pricing.py", "@@ -1,1 +1,2 @@\n x = 1\n+if total >= 100:\n")]
    knowledge = [
        ("rule", "Free shipping.", "pricing logic", "shop/pricing.py", 2, "total >= 100", "", WHY)
    ]

    assert _triples(knowledge_claims(knowledge, files)) == [
        ("rule: Free shipping.", Relation.CONSTRAINS, "shop/pricing.py")
    ]


def test_review_knowledge_about_a_folder_of_a_changed_file_is_anchored_to_the_folder():
    files = [_file("shop/pay/stripe.py", "@@ -1,1 +1,2 @@\n x = 1\n+TIMEOUT = 30\n")]
    knowledge = [
        (
            "rule",
            "Payment calls time out after 30 s.",
            "shop/pay/",
            "shop/pay/stripe.py",
            2,
            "TIMEOUT = 30",
            "",
            WHY,
        )
    ]

    assert _triples(knowledge_claims(knowledge, files)) == [
        ("rule: Payment calls time out after 30 s.", Relation.CONSTRAINS, "shop/pay/")
    ]


def test_review_knowledge_about_a_folder_with_no_changed_file_points_at_its_evidence_file():
    files = [_file("shop/pay/stripe.py", "@@ -1,1 +1,2 @@\n x = 1\n+TIMEOUT = 30\n")]
    knowledge = [
        (
            "rule",
            "Payment calls time out after 30 s.",
            "shop/refund/",
            "shop/pay/stripe.py",
            2,
            "TIMEOUT = 30",
            "",
            WHY,
        ),
        (
            "rule",
            "Retries back off exponentially.",
            "shop/pay",
            "shop/pay/stripe.py",
            2,
            "TIMEOUT = 30",
            "",
            WHY,
        ),
    ]

    assert [c.object for c in knowledge_claims(knowledge, files)] == [
        "shop/pay/stripe.py",
        "shop/pay/stripe.py",
    ]


def test_a_reason_cannot_ping_or_render_markdown():
    reason = "needed by @acme/payments <b> | `x`"
    claim = ProposedClaim("lib", Relation.DEPENDS_ON, "pkg>=1", "pyproject.toml:4", reason)

    assert "`needed by @acme/payments <b> \\| 'x'`" in render_proposal([claim], "merged")
