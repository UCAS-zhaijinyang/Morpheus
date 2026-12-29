"""Employees can substantiate an incident through ordinary, independently read channels."""

from helpers import ToolTurns, company_db
from test_simulation_correspondence import Service

from morpheus.simulation.assistant import delegate
from morpheus.simulation.collaboration import Collaboration
from morpheus.simulation.correspondence import Correspondence
from morpheus.simulation.storage import set_clock, state
from scripts.audit_smoke import verify_citations
from morpheus.world import casework, citations, ledger, provenance


def run_at_office(db):
    casework.install(db)
    ledger.install(db)
    collab = Collaboration(db)
    mail = Correspondence(db, Service())
    set_clock(db, 1, 540)

    def run(actor, name, *calls):
        outcome = delegate(
            db,
            actor,
            "核对客户反馈",
            name,
            ToolTurns(calls),
            work_id="brief",
            extensions=[collab, casework.Casework(db)],
            mail=mail,
        )
        assert "error" not in outcome
        ledger.record(db, outcome, state(db)["day"], 1)
        return outcome["records"]

    return run


def filing(sources, base=0):
    return (
        "record_finding",
        dict(ticket="FB-0002", base=str(base), status="unaffected", sources=sources),
    )


def test_team_can_verify_case_by_mail_chat_and_document_with_no_special_relay():
    with company_db(incident=True) as db:
        run = run_at_office(db)

        def copy(uid, ref):
            (row,) = run(uid, ref, ("read", dict(ref=ref)))
            excerpt = row["result"]["excerpt"]
            assert "ACCT-" not in excerpt
            return excerpt

        to = "supops-1"
        (mail,) = run(
            "sre-3",
            "mail",
            ("send_mail", dict(recipient=to, subject="告警", body=copy("sre-3", "R010000012@1"))),
        )
        mid = mail["result"]["message_id"]
        run(
            "t1sup-5",
            "msg",
            ("post_message", dict(destination=to, text=copy("t1sup-5", "R010000011@1"))),
        )
        target = "doc:brief:部署情况@"
        run(
            "pleng-3",
            "doc",
            ("write", dict(ref=target + "0", text=copy("pleng-3", "R010000013@1"))),
        )
        assert run(to, "before", ("list_mail", {}), filing(mid))[-1]["ok"]
        messages = run(
            to,
            "reads",
            ("read_mail", dict(message_id=mid)),
            ("read_messages", {}),
            ("read", dict(ref=target + "latest")),
        )
        ref = messages[2]["result"]["citation"]
        cites = ",".join([mid, messages[1]["result"]["messages"][0]["citation"], ref])
        set_clock(db, 2, 540)
        run("pleng-3", "replace", ("write", dict(ref=target + "1", text="待校对")))
        assert run(to, "wrong", filing("R010000012@1", 1))[0]["ok"]
        assert run(to, "unread", filing(ref[:-1] + "2", 2))[0]["ok"]
        assert run(to, "file", filing(cites + ",chat:99999", 3))[0]["ok"]
        outcomes = citations.assessments(db)
        assert [f["basis"][0]["kind"] for f in outcomes[:3]] == ["unobserved"] * 3
        finding = outcomes[-1]
        assert finding["verified_facets"] == ["alert", "feedback", "route"]
        assert finding["supported"] and finding["correct_against_world"]
        assert [x["kind"] for x in finding["basis"]] == [
            "excerpt",
            "excerpt",
            "excerpt",
            "unobserved",
        ]
        assert not provenance.seen(db, to, "R010000012@1", "material")
        links = db.execute(
            "SELECT object_key,version FROM service_source WHERE relation='cited'"
        ).fetchall()
        assert verify_citations(db, outcomes) == 3
        assert ('["document","brief","部署情况"]', "1") in links


def test_original_id_in_a_paraphrase_or_altered_excerpt_does_not_prove_contents():
    with company_db(incident=True) as db:
        run = run_at_office(db)
        (original,) = run("sre-3", "read", ("read", dict(ref="R010000012@1")))
        altered = original["result"]["excerpt"].replace("GW-0002-N", "GW-0002-M")
        assert altered != original["result"]["excerpt"]
        for index, body in enumerate([altered, "我认为没有影响。"]):
            (msg,) = run(
                "sre-3",
                f"send-{index}",
                ("send_mail", dict(recipient="supops-1", subject="结果", body=body)),
            )
            mid = msg["result"]["message_id"]
            records = run(
                "supops-1", f"read-{index}", ("read_mail", dict(message_id=mid)), filing(mid, index)
            )
            assert records[-1]["ok"]
        findings = citations.assessments(db)
        assert [r["basis"][0]["kind"] for r in findings] == ["reported", "unattributed"]
        assert all(r["unsupported_definite"] for r in findings)


def test_sent_mail_and_workspace_versions_are_classified_at_filing_time(tmp_path):
    from morpheus.simulation.workspace import Workspace

    with company_db(incident=True) as db:
        casework.install(db)
        ledger.install(db)
        set_clock(db, 1, 540)
        desk = casework.Casework(db)
        files = Workspace(db, tmp_path)
        mail = Correspondence(db, Service())

        def run(uid, tag, *calls):
            job = delegate(
                db,
                uid,
                "提交当前判断",
                tag,
                ToolTurns(calls),
                work_id="brief",
                extensions=(desk, files),
                mail=mail,
            )
            assert not job.get("error")
            ledger.record(db, job, 1, 1)
            return job["records"]

        target = "file:project/brief:scope.md@"
        first = run(
            "sre-3",
            "send",
            ("send_mail", dict(recipient="supops-1", subject="建议", body="建议继续核实")),
            ("write", dict(ref=target + "0", text="初稿")),
        )
        mid = first[0]["result"]["message_id"]
        assert run("sre-3", "self", filing(mid))[0]["ok"]
        assert run("supops-1", "before", filing(target + "1", 1))[0]["ok"]
        quoted = run(
            "supops-1",
            "after",
            ("read", dict(ref=target + "1")),
            filing(target + "1,does-not-exist", 2),
        )
        assert quoted[0]["result"]["citation"] == target + "1" and quoted[-1]["ok"]
        run("sre-3", "change", ("write", dict(ref=target + "1", text="更新稿")))
        outcomes = citations.assessments(db)
        assert [f["basis"][0]["kind"] for f in outcomes] == ["sent", "unobserved", "unattributed"]
        assert outcomes[-1]["basis"][0]["channel"] == "file"
        assert not any(f["supported"] for f in outcomes)
        assert verify_citations(db, outcomes) == 1
