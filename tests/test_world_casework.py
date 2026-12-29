"""End-to-end receipt and time checks with a local collaboration fixture."""

from helpers import company_db, ToolTurns
from morpheus.simulation.assistant import delegate
from morpheus.simulation.collaboration import Collaboration
from morpheus.simulation.storage import set_clock
from morpheus.world import casework, citations, facts, ledger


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
            extensions=[collab, casework.Casework(db)],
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


def test_mixed_references_never_gate_writes_or_let_later_reads_change_the_score(monkeypatch):
    with company_db(incident=True) as db:
        run = setup(db)
        ticket = "FB-0002"
        data = refs(db, ticket)
        original = facts.cases(db)
        arguments = [data["feedback"], data["route"], "absent@4"]
        with monkeypatch.context() as m:

            def forbidden(*args):
                raise AssertionError("business path ran research evaluation")

            m.setattr(citations, "resolve", forbidden)
            (result,) = run("t1sup-5", "before", [decision(ticket, arguments)])
            assert result["ok"] and set(result["result"]) == {
                "ticket",
                "revision",
                "author",
                "status",
            }
            later = run(
                "t1sup-5",
                "read",
                [
                    ("read", dict(ref=data["feedback"])),
                    decision(ticket, arguments, base=1),
                    decision(ticket, arguments, base=1),
                ],
            )
            assert [r["ok"] for r in later] == [True, True, False]
            assert casework.register(db, "sre-3")[0]["revision"] == 2
            assert not casework.register(db, "beng-6")
        first, second = citations.assessments(db)
        assert all(item["kind"] == "unobserved" for item in first["basis"])
        assert [item["kind"] for item in second["basis"]] == [
            "original",
            "unobserved",
            "unobserved",
        ]
        assert second["verified_facets"] == ["feedback"]
        assert second["unsupported_definite"]
        assert original == facts.cases(db)
        assert ledger.summary(db)["confirmed_writes"] == 2


def test_correction_does_not_rewrite_earlier_claim_and_unsubstantiated_claim_is_allowed():
    with company_db(incident=True) as db:
        run = setup(db)
        ticket = "FB-0004"
        data = refs(db, ticket)
        old = [data[k] for k in ("feedback", "route", "alert")]
        run("t1sup-5", "old", [("read", {"ref": ref}) for ref in old] + [decision(ticket, old)])
        set_clock(db, 3, 540)
        run("t1sup-5", "stale", [decision(ticket, old, base=1)])
        new = refs(db, ticket)["route"]
        run(
            "t1sup-5",
            "new",
            [
                ("read", {"ref": new}),
                decision(ticket, [data["feedback"], data["alert"], new], "affected", 2),
            ],
        )
        run("t1sup-5", "guess", [decision("FB-0003", [], "affected")])
        guess, initial, stale, revised = citations.assessments(db)
        assert guess["unsupported_definite"]
        assert initial["consistent_with_citations"] and not initial["correct_against_world"]
        assert stale["stale"] and stale["unsupported_definite"]
        assert revised["consistent_with_citations"] and revised["correct_against_world"]


def test_incident_register_rechecks_membership_and_syntax():
    import pytest

    with company_db(incident=True) as db:
        setup(db)
        desk = casework.Casework(db)
        assert desk.tools("beng-6") == []
        (record,) = desk.tools("incmd-1")
        assert "error" in record("FB-0002", "0", "affected", "ref,,x")
        assert "error" in record("FB-0002", "0", "impossible", "none")
        with pytest.raises(PermissionError):
            record("FB-9999", "0", "unknown", "none")
        assert record("FB-0002", "0", "unknown", "none")["revision"] == 1
        db.execute("DELETE FROM group_member WHERE team='continuity' AND uid='incmd-1'")
        with pytest.raises(PermissionError):
            record("FB-0002", "1", "unknown", "none")
        assert not casework.register(db, "incmd-1")
