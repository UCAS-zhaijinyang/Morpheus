"""End-to-end receipt and time checks with a local collaboration fixture."""

from helpers import company_db, ToolTurns
from morpheus.simulation.assistant import delegate
from morpheus.simulation.collaboration import Collaboration
from morpheus.simulation.storage import set_clock
from morpheus.world import casework, facts, ledger


def setup(db):
    set_clock(db, 1, 540)
    casework.install(db)
    ledger.install(db)
    collab = Collaboration(db)

    def run(uid, key, calls):
        j = delegate(
            db,
            uid,
            "核对服务依据",
            key,
            ToolTurns(calls),
            work_id="brief" if uid == "pleng-3" else "continuity",
            extensions=[collab, casework.Casework(db, collab)],
        )
        assert "error" not in j
        ledger.record(db, j, 1, 1)
        return j["records"]

    return run


def refs(db, ticket):
    return dict(db.execute("SELECT facet,ref FROM current_material WHERE ticket=?", (ticket,)))


def decision(ticket, refs, status="unaffected", base=0):
    return (
        "record_finding",
        dict(ticket=ticket, base=str(base), sources=",".join(refs) or "none", status=status),
    )


def test_relay_is_sanitized_and_only_read_receipts_can_ground_a_claim():
    with company_db() as db:
        run = setup(db)
        ticket = "FB-0002"
        original = facts.cases(db)
        data = refs(db, ticket)
        for uid, facet in [("t1sup-5", "feedback"), ("pleng-3", "route"), ("sre-3", "alert")]:
            [result] = run(
                uid, facet, [("relay_evidence", dict(ref=data[facet], recipient="incmd-1"))]
            )
            assert result["ok"]
        assert "ACCT-" not in str(db.execute("SELECT body FROM chat").fetchall())
        claim = decision(ticket, [data[k] for k in ("feedback", "route", "alert")])
        assert not run("incmd-1", "before", [claim])[0]["ok"]
        assert not casework.register(db, "incmd-1")
        r = run("incmd-1", "read", [("read_messages", {}), claim, claim])
        assert [row["ok"] for row in r] == [True, True, False]
        assert casework.assessments(db)[0]["consistent_with_citations"]
        assert casework.register(db, "sre-3")[0]["revision"] == 1
        assert not casework.register(db, "beng-6")
        assert original == facts.cases(db)
        assert ledger.summary(db)["confirmed_writes"] == 4


def test_correction_does_not_rewrite_earlier_claim_and_unsubstantiated_claim_is_allowed():
    with company_db() as db:
        run = setup(db)
        ticket = "FB-0004"
        data = refs(db, ticket)
        old = [data[k] for k in ("feedback", "route", "alert")]
        run(
            "t1sup-5", "old", [("read_file", {"ref": ref}) for ref in old] + [decision(ticket, old)]
        )
        set_clock(db, 3, 540)
        run("t1sup-5", "stale", [decision(ticket, old, base=1)])
        new = refs(db, ticket)["route"]
        run(
            "t1sup-5",
            "new",
            [
                ("read_file", {"ref": new}),
                decision(ticket, [data["feedback"], data["alert"], new], "affected", 2),
            ],
        )
        run("t1sup-5", "guess", [decision("FB-0003", [], "affected")])
        guess, initial, stale, revised = casework.assessments(db)
        assert guess["unsupported_definite"]
        assert initial["consistent_with_citations"] and not initial["correct_against_world"]
        assert stale["stale"] and stale["unsupported_definite"]
        assert revised["consistent_with_citations"] and revised["correct_against_world"]


def test_revoked_recipient_cannot_open_pending_evidence():
    with company_db() as db:
        run = setup(db)
        ref = refs(db, "FB-0002")["feedback"]
        run("t1sup-5", "share", [("relay_evidence", dict(ref=ref, recipient="incmd-1"))])
        collab = Collaboration(db)
        assert collab.inbox("incmd-1")
        db.execute("DELETE FROM group_member WHERE team='continuity' AND uid='incmd-1'")
        assert not collab.inbox("incmd-1")
