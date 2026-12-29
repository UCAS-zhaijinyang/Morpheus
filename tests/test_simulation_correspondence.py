"""Confirm employee mailbox isolation, transport errors, and delivery evidence."""

import base64
from email.parser import BytesHeaderParser

import pytest

from morpheus.simulation.correspondence import Correspondence
from morpheus.simulation.storage import state
from helpers import company_db
from morpheus.simulation.snapshot import fingerprint

SENDER, READER = "supops-1", "incmd-1"
LETTER = dict(recipient=READER, subject="关于附件的疑问", body="普通邮件。\n不构成复核通过。")


class Service:
    def __init__(self):
        self.messages = {}
        self.attempts = 0
        self.observations = []
        self.reject = False
        self.offline = False
        self.lost_reply = False

    def send(self, sender, recipient, raw):
        self.attempts += 1
        if self.reject:
            return {"code": 550, "reply": "rejected"}
        header = BytesHeaderParser().parsebytes(raw)
        assert header["From"] == sender and header["To"] == recipient
        self.messages[recipient, header["Message-ID"]] = {
            "raw": base64.b64encode(raw).decode(),
            "seen": False,
            "uid": str(self.attempts),
        }
        if self.lost_reply:
            raise TimeoutError
        return {"code": 250, "reply": "ok"}

    def inspect(self, recipient, message_id, *, mark_read=False):
        self.observations.append((recipient, message_id, mark_read))
        if self.offline:
            raise TimeoutError
        row = self.messages.get((recipient, message_id))
        if row and mark_read:
            row["seen"] = True
        return dict(row) if row else None


@pytest.fixture
def mail():
    with company_db() as db:
        yield Correspondence(db, Service())


def test_only_the_recipient_can_open_a_delivered_message(mail):
    before = state(mail.db)
    receipt = mail.execute(SENDER, "send_mail", **LETTER)
    mid = receipt["message_id"]
    assert receipt["smtp_code"] == 250 and receipt["inbox_confirmed"]
    assert not mail.observe("sre-3")
    assert mail.execute(SENDER, "list_mail") == {"messages": []}
    assert "error" in mail.execute(SENDER, "read_mail", message_id=mid)
    assert "error" in mail.execute(READER, "read_mail", message_id="<unassigned@internet.test>")
    assert len(mail.client.observations) == 1
    assert mid in mail.observe(READER)[0] and "不构成" not in str(mail.observe(READER))
    assert mail.execute(READER, "list_mail") == {
        "messages": [dict(sender=SENDER, message_id=mid, subject=LETTER["subject"], opened=False)]
    }
    opened = mail.execute(READER, "read_mail", message_id=mid)
    assert opened["body"] == LETTER["body"] and opened["opened"]
    assert not mail.observe(READER)
    assert mail.execute(READER, "list_mail")["messages"][0]["opened"]
    assert state(mail.db) == before


@pytest.mark.parametrize(
    "extra",
    [
        dict(recipient="someone@example.org"),
        dict(recipient="x"),
        dict(subject="ok\r\nTo: someone"),
        dict(body=" "),
        dict(sender="sre-3"),
    ],
)
def test_no_arbitrary_destination_or_impersonation(mail, extra):
    assert "error" in mail.execute(SENDER, "send_mail", **(LETTER | extra))
    assert "error" in mail.execute("unknown", "send_mail", **LETTER)
    assert mail.client.attempts == 0


def test_do_not_open_wrong_version_or_recipient(mail):
    mid = mail.execute(SENDER, "send_mail", **LETTER)["message_id"]
    entry = next(iter(mail.client.messages.values()))
    entry["uid"] = "different"
    assert "error" in mail.execute(READER, "read_mail", message_id=mid)
    entry.update(uid="1", raw=base64.b64encode(b"From: unrelated\r\n\r\nno").decode())
    assert "error" in mail.execute(READER, "read_mail", message_id=mid)
    assert mail.observe(READER)
    mail.db.execute("UPDATE employee SET mailbox='new@internet.test' WHERE id=?", (READER,))
    assert not mail.observe(READER)
    assert "error" in mail.execute(READER, "read_mail", message_id=mid)


def test_rejection_has_no_implicit_delivery(mail):
    mail.client.reject = True
    receipt = mail.execute(SENDER, "send_mail", **LETTER)
    assert receipt["status"] == "rejected" and receipt["smtp_code"] == 550 and "error" in receipt
    assert mail.execute(READER, "list_mail") == {"messages": []}
    assert not mail.client.observations


@pytest.mark.parametrize("lost_reply", [False, True])
def test_uncertain_delivery_reconciles_without_duplicate_send(mail, lost_reply):
    mail.client.offline = True
    mail.client.lost_reply = lost_reply
    result = mail.execute(SENDER, "send_mail", **LETTER)
    assert result["status"] == "unknown" and not result["inbox_confirmed"]
    assert result["smtp_code"] == (0 if lost_reply else 250)
    assert not mail.observe(READER)
    assert mail.execute(SENDER, "send_mail", **LETTER) == result
    mail.client.offline = False
    assert mail.execute(READER, "list_mail")["messages"][0]["message_id"] == result["message_id"]
    assert mail.client.attempts == 1 and len(mail.observe(READER)) == 1


def test_wire_and_database_are_reproducible(mail):
    def run(branch):
        mid = branch.execute(SENDER, "send_mail", **LETTER)["message_id"]
        branch.execute(READER, "read_mail", message_id=mid)
        return branch.client.messages, fingerprint(branch.db)

    with company_db() as other:
        assert run(mail) == run(Correspondence(other, Service()))


def test_delegation_binds_inbox_and_sender_to_the_employee(mail):
    from helpers import ToolTurns
    from morpheus.simulation.assistant import delegate

    def request(uid, key, team, calls):
        job = delegate(mail.db, uid, "核实邮件", key, ToolTurns(calls), work_id=team, mail=mail)
        assert len(job["records"]) == len(calls)
        assert all(record["employee"] == uid for record in job["records"])
        return job["records"]

    forged, sent = request(
        SENDER,
        "compose",
        "continuity",
        [("send_mail", dict(LETTER, sender="beng-6")), ("send_mail", LETTER)],
    )
    assert not forged["ok"] and sent["ok"]
    assert mail.client.attempts == 1
    args = {"message_id": sent["result"]["message_id"]}
    assert not request("beng-6", "foreign", "release", [("read_mail", args)])[0]["ok"]
    opened = request(READER, "open", "continuity", [("read_mail", args)])[0]
    assert opened["result"]["sender"] == SENDER and opened["result"]["body"] == LETTER["body"]


def test_failed_confirmation_cannot_hide_another_actors_replay(mail):
    from morpheus.simulation.recording import Tape, MailTransport

    tape = Tape()
    tape.actor = "D1-R1-supops-1"
    mail.client = MailTransport(mail.client, tape)
    row = dict(recipient_address="reader@internet.test", message_id="<missing@internet.test>")
    assert not mail._confirm(row)

    replay = Tape(tape.entries)
    replay.actor = "D1-R1-incmd-1"
    mail.client = MailTransport(None, replay)
    with pytest.raises(LookupError, match="differs during replay"):
        mail._confirm(row)
