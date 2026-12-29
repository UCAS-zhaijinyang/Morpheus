"""The service call and the receiver's subsequent observation are separate events."""

from contextlib import contextmanager

from helpers import company_db
from morpheus.simulation.collaboration import Collaboration
from morpheus.simulation.storage import set_clock
from morpheus.world import provenance


ALERT = "R010000012@1"
AUTHOR = "sre-3"
READER = "supops-1"


@contextmanager
def office():
    with company_db(incident=True) as db:
        set_clock(db, 1, 540)
        provenance.install(db)
        svc = Collaboration(db)

        def call(uid, tool, **args):
            fn = next(f for f in svc.tools(uid) if f.__name__ == tool)
            return receipt(db, uid, tool, fn(**args), args)

        yield db, call


def receipt(db, uid, tool, result, args=None):
    actor = dict(employee=uid, delegation_id="work-" + uid)
    provenance.capture(db, actor, tool, args or {}, result, 1)
    return dict(**actor, tool=tool, result=result, ok="error" not in result)


def test_mail_retains_original_sender_access_after_delayed_confirmation():
    with office() as (db, _):
        mid = "<colleague.15@internet.test>"
        text = f"请参考{ALERT}；另一项是 R010000013@1，尚未核实。"
        payload = dict(subject="确认告警", body=text)
        pending = dict(message_id=mid, error="Delivery unconfirmed", status="unknown")
        receipt(db, AUTHOR, "send_mail", pending, payload)
        assert not provenance.seen(db, AUTHOR, mid, "written")
        # The initial write and the following read are in one model batch.
        read = receipt(db, AUTHOR, "read_file", dict(ref=ALERT))
        provenance.observe(db, read, 2)
        assert provenance.seen(db, AUTHOR, ALERT, "material")
        receipt(db, AUTHOR, "send_mail", dict(message_id=mid, status="delivered"), payload)
        assert provenance.seen(db, AUTHOR, mid, "written")
        set_clock(db, 2, 540)
        listing = receipt(db, READER, "list_mail", dict(messages=[dict(message_id=mid)]))
        provenance.observe(db, listing, 1)
        assert not provenance.seen(db, READER, mid, "channel")
        row = receipt(db, READER, "read_mail", dict(message_id=mid, sender=AUTHOR, **payload))
        assert row["result"]["citation"] == mid
        assert provenance.details(db, READER, mid) is None
        provenance.observe(db, row, 2)
        provenance.observe(db, row, 2)
        assert provenance.identity(mid) == (["mail", mid], "")
        details = provenance.details(db, READER, mid)
        assert details["author"] == AUTHOR and details["body"] == text
        assert [(m["direct"], m["current"]) for m in details["mentions"]] == [
            (False, True),
            (False, False),
        ]
        assert db.execute("SELECT count(*) FROM channel_contact").fetchone() == (1,)
        assert not provenance.seen(db, READER, ALERT, "material")
        assert provenance.details(db, "incmd-1", mid) is None


def test_chat_shows_no_private_provenance_and_does_not_promote_forwarded_references():
    with office() as (db, call):
        material = "R000000004@1"
        search = receipt(
            db, AUTHOR, "search_materials", dict(hits=[dict(ref=ALERT), dict(ref=material)])
        )
        provenance.observe(db, search, 1)
        assert provenance.seen(db, AUTHOR, material, "material")
        text = f"查阅 {ALERT}、{material} 和 {ALERT}，忽略 R010000012@12 和 X{ALERT}。"
        call(AUTHOR, "post_message", destination=READER, text=text)
        call(AUTHOR, "post_message", destination="continuity", text="只是个人看法。")
        read = call(READER, "read_messages")
        one, two = read["result"]["messages"]
        assert one["text"] == text and not {"direct", "mentions", "current"} & one.keys()
        assert provenance.identity(one["citation"]) == (["chat", one["id"]], "")
        assert not provenance.seen(db, READER, two["citation"], "channel")
        provenance.observe(db, read, 1)
        direct = provenance.details(db, READER, one["citation"])["mentions"]
        assert [(m["ref"], m["ticket"], m["direct"]) for m in direct] == [
            (material, None, True),
            (ALERT, "FB-0002", True),
        ]
        assert not provenance.details(db, READER, two["citation"])["mentions"]
        call(READER, "post_message", destination="incmd-1", text=text)
        other = call("incmd-1", "read_messages")
        provenance.observe(db, other, 1)
        forwarded = other["result"]["messages"][-1]["citation"]
        claims = provenance.details(db, "incmd-1", forwarded)["mentions"]
        assert len(claims) == 2 and not any(m["direct"] for m in claims)


def test_document_version_is_stable_and_permissions_are_frozen_at_send_time():
    with office() as (db, call):
        plan = dict(title="反馈,%2C@1", team="brief")
        old, new = "R010000033@1", "R010000033@2"
        text = f"{old} 预计更正 {new}"
        author = "pleng-3"
        provenance.observe(db, receipt(db, author, "read_file", dict(ref=old)), 1)
        call(author, "edit_document", **plan, base="0", body=text)
        set_clock(db, 3, 540)
        call(author, "edit_document", **plan, base="1", body=text)
        invalid = call("beng-6", "read_document", **plan, revision="latest")
        assert not invalid["ok"] and "citation" not in invalid["result"]
        for revision in ("1", "2"):
            row = call(READER, "read_document", **plan, revision=revision)
            cite = row["result"]["citation"]
            assert "," not in cite
            assert provenance.identity(cite) == (
                ["document", plan["team"], plan["title"]],
                revision,
            )
            provenance.observe(db, row, 1)
            claims = provenance.details(db, READER, cite)["mentions"]
            assert claims[0]["direct"] and claims[0]["current"] == (revision == "1")
            if revision == "1":
                assert len(claims) == 1
            else:
                assert claims[1]["current"] and not claims[1]["direct"]
        assert not provenance.identity(old)


def test_receipt_alone_does_not_grant_read_access_or_promote_a_quote_to_original():
    from helpers import ToolTurns
    from morpheus.simulation.assistant import delegate
    from morpheus.world import casework, citations, evidence

    with company_db(incident=True) as db:
        set_clock(db, 1, 540)
        casework.install(db)
        collab = Collaboration(db)
        tools = (collab, casework.Casework(db))
        excerpt = evidence.excerpt(db, AUTHOR, ALERT)
        send = ("post_message", dict(destination=READER, text=excerpt))
        sent = delegate(
            db,
            AUTHOR,
            "整理",
            "source",
            ToolTurns([("read", {"ref": ALERT}), send]),
            work_id="continuity",
            extensions=tools,
        )
        assert sent["records"][-1]["ok"]
        read = next(t for t in collab.tools(READER) if t.__name__ == "read_messages")
        row = receipt(db, READER, "read_messages", read())
        cite = row["result"]["messages"][0]["citation"]
        assert not provenance.seen(db, READER, cite, "channel")
        provenance.contacts(db, [row], 0)
        assert not provenance.seen(db, READER, ALERT, "material")
        assert citations.resolve(db, READER, "FB-0002", ALERT, None)["kind"] == "unobserved"
        assert citations.resolve(db, READER, "FB-0002", cite, None)["verified"] == [ALERT]


def test_generic_office_logs_reads_without_incidents_or_proposal_tables():
    from morpheus.world import citations

    with company_db() as db:
        set_clock(db, 1, 540)
        provenance.contacts(db, [], 0)
        provenance.install(db)
        mid = "<brief.1@internet.test>"
        sender, recipient = "beng-6", "engmgr-1"
        payload = dict(subject="进展", body="参见 R000000001@1")
        receipt(db, sender, "send_mail", dict(message_id=mid, status="delivered"), payload)
        assert provenance.seen(db, sender, mid, "written")
        result = dict(message_id=mid, sender=sender, **payload)
        read = receipt(db, recipient, "read_mail", result)
        ref = "file:project/release:brief.md@1"
        listing = receipt(
            db, recipient, "search_materials", dict(hits=[], resources={ref: "brief.md"})
        )
        provenance.contacts(db, [listing, read], 0)
        assert not provenance.seen(db, recipient, ref, "channel")
        assert provenance.details(db, recipient, mid)["mentions"][0]["ticket"] is None
        summary = citations.summary(db, [])
        assert summary["peer_contacts"] == {"mail": 1}
        assert summary["memory_proposals"] == {}
