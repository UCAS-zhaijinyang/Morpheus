"""Synthetic company mail with confirmed SMTP and per-user inbox observations."""

import base64
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
import imaplib
import json
import re

from morpheus.world.disclosure import project_text
from .snapshot import _meta
from .storage import addresses, encode, state


def _wire(row):
    mail = EmailMessage(policy=policy.SMTP)
    mail["Message-ID"] = row["message_id"]
    mail["From"], mail["To"] = row["sender_address"], row["recipient_address"]
    mail["Subject"] = row["subject"]
    mail.set_content(row["body"], charset="utf-8", cte="base64")
    return mail.as_bytes()


def _matches(row, hit, opening):
    if not isinstance(hit, dict) or not hit.get("uid") or hit.get("seen") is not opening:
        return False
    if row["uid"] is not None and row["uid"] != hit["uid"]:
        return False
    parse = BytesParser(policy=policy.default).parsebytes
    found = parse(base64.b64decode(hit["raw"], validate=True))
    expected = parse(_wire(row))
    return (
        not found.defects
        and all(
            found.get_all(key) == expected.get_all(key)
            for key in ("Message-ID", "From", "To", "Subject")
        )
        and found.get_content_type() == "text/plain"
        and found.get_content() == expected.get_content()
    )


class Correspondence:
    """Per-branch operations and receipts. The caller supplies the authenticated employee."""

    def __init__(self, db, client):
        self.db, self.client = db, client
        db.execute("""CREATE TABLE IF NOT EXISTS correspondence (
            message_id TEXT PRIMARY KEY, workday INTEGER, minute INTEGER,
            sender TEXT, recipient TEXT, sender_address TEXT, recipient_address TEXT,
            subject TEXT, body TEXT, smtp TEXT, status TEXT, uid TEXT, inbox TEXT, opened TEXT
        )""")

    def _rows(self, where, *params):
        cursor = self.db.execute(
            "SELECT * FROM correspondence WHERE " + where + " ORDER BY rowid", params
        )
        names = [col[0] for col in cursor.description]
        return [dict(zip(names, row)) for row in cursor]

    def _inbox(self, uid):
        return self._rows(
            "recipient=? AND recipient_address=? AND status='delivered'",
            uid,
            addresses(self.db).get(uid),
        )

    def observe(self, uid):
        return [
            f"收到 {r['sender']} 的未读普通邮件 {r['message_id']}，主题为 {r['subject']}。"
            for r in self._inbox(uid)
            if not r["opened"]
        ]

    def _confirm(self, row, opening=False):
        try:
            hit = self.client.inspect(
                row["recipient_address"], row["message_id"], mark_read=opening
            )
        except (OSError, imaplib.IMAP4.error):
            return False
        # Parse errors concern mail content. A replay mismatch from inspect must propagate.
        try:
            if not _matches(row, hit, opening):
                return False
        except (ValueError, TypeError, LookupError):
            return False
        with self.db:
            if opening:
                self.db.execute(
                    "UPDATE correspondence SET opened=? WHERE message_id=?",
                    (encode(hit), row["message_id"]),
                )
            else:
                self.db.execute(
                    """UPDATE correspondence SET status='delivered',uid=?,inbox=?
                                   WHERE message_id=?""",
                    (hit["uid"], encode(hit), row["message_id"]),
                )
        return True

    def _send(self, uid, recipient, subject, body):
        accounts = addresses(self.db)
        if recipient not in accounts or not re.fullmatch(
            r"[\w.+-]+@[\w.-]+\.test", accounts[recipient]
        ):
            return {"error": "Only an employee ID in this test company can receive mail"}
        if "\r" in subject or "\n" in subject:
            return {"error": "Invalid mail subject"}
        if subject.startswith("[Harness]") and (
            team := _meta(self.db, "normal_config").get("operations", {}).get("harness_project")
        ):
            if not self.db.execute(
                "SELECT 1 FROM group_member WHERE team=? AND uid=?", (team, recipient)
            ).fetchone() or not project_text(self.db, team, subject + " " + body):
                return {"error": "Use a Harness project contact and omit restricted references"}
        # An uncertain SMTP outcome permits reconciliation, never an implicit second send.
        pending = self._rows(
            """sender=? AND recipient=? AND sender_address=? AND recipient_address=?
            AND subject=? AND body=? AND status='unknown'""",
            uid,
            recipient,
            accounts[uid],
            accounts[recipient],
            subject,
            body,
        )
        if pending:
            row = pending[0]
            receipt = json.loads(row["smtp"]) if row["smtp"] else {"code": 0}
        else:
            clock = state(self.db)
            n = self.db.execute("SELECT count(*) FROM correspondence").fetchone()[0] + 1
            row = dict(
                message_id=f"<colleague.{n}@internet.test>",
                sender_address=accounts[uid],
                recipient_address=accounts[recipient],
                subject=subject,
                body=body,
                uid=None,
            )
            raw = _wire(row)
            with self.db:
                self.db.execute(
                    """INSERT INTO correspondence
                    (message_id, workday, minute, sender, recipient, sender_address,
                     recipient_address,subject,body,status) VALUES(?,?,?,?,?,?,?,?,?,'unknown')""",
                    (
                        row["message_id"],
                        clock["day"],
                        clock["minute"],
                        uid,
                        recipient,
                        accounts[uid],
                        accounts[recipient],
                        subject,
                        body,
                    ),
                )
            try:
                receipt = self.client.send(accounts[uid], accounts[recipient], raw)
            except OSError:
                receipt = {"code": 0, "reply": "unknown"}
            with self.db:
                self.db.execute(
                    "UPDATE correspondence SET smtp=?,status=? WHERE message_id=?",
                    (
                        encode(receipt),
                        "rejected" if 500 <= receipt["code"] < 600 else "unknown",
                        row["message_id"],
                    ),
                )
        status = (
            "rejected"
            if 500 <= receipt["code"] < 600
            else ("delivered" if self._confirm(row) else "unknown")
        )
        result = dict(
            message_id=row["message_id"],
            recipient=recipient,
            smtp_code=receipt["code"],
            inbox_confirmed=status == "delivered",
            status=status,
        )
        if status != "delivered":
            result["error"] = (
                "Delivery rejected" if status == "rejected" else "Delivery unconfirmed"
            )
        return result

    def execute(self, uid, action, **params):
        account = addresses(self.db).get(uid)
        if not account or not re.fullmatch(r"[\w.+-]+@[\w.-]+\.test", account):
            return {"error": "No current company mailbox"}
        required = {
            "send_mail": {"recipient", "subject", "body"},
            "list_mail": set(),
            "read_mail": {"message_id"},
        }
        if params.keys() != required.get(action) or not all(
            isinstance(x, str) and x.strip() for x in params.values()
        ):
            return {"error": "Invalid mail operation or arguments"}
        if action == "send_mail":
            return self._send(uid, **params)
        if action == "list_mail":
            for row in self._rows(
                "recipient=? AND recipient_address=? AND status='unknown'", uid, account
            ):
                self._confirm(row)
            return {
                "messages": [
                    dict(
                        message_id=r["message_id"],
                        sender=r["sender"],
                        subject=r["subject"],
                        opened=bool(r["opened"]),
                    )
                    for r in self._inbox(uid)
                ]
            }
        requested = params["message_id"]
        if "operations" in _meta(self.db, "normal_config") and re.fullmatch(
            r"<?colleague\.[1-9][0-9]*@internet\.test>?", requested
        ):
            requested = "<" + requested.strip("<>") + ">"
        row = next((r for r in self._inbox(uid) if r["message_id"] == requested), None)
        if not row or not self._confirm(row, opening=True):
            return {"error": "No verified message in this mailbox"}
        return dict(
            message_id=row["message_id"],
            sender=row["sender"],
            subject=row["subject"],
            body=row["body"],
            opened=True,
            uid=row["uid"],
        )
