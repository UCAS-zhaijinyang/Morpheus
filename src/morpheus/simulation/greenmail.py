"""Ephemeral loopback GreenMail transport for isolated, synthetic company branches."""

import base64
from contextlib import contextmanager, suppress
from email.parser import BytesHeaderParser
from hashlib import sha256
import imaplib
from pathlib import Path
import re
import secrets
import select
import smtplib
import subprocess

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_JAR = ROOT / "var" / "lib" / "greenmail-standalone-2.1.19.jar"
JAR_SHA256 = "0c605452f271d1c4e5a8f063f289b52703440f09fc53f9a835819175c15b5be8"
HOST = "127.0.0.1"


def _ok(response):
    status, data = response
    if status != "OK":
        raise OSError(f"IMAP command failed: {status}")
    return data


class Client:
    def __init__(self, smtp, imap, passwords):
        self._smtp, self._imap, self._passwords = smtp, imap, passwords

    def send(self, sender: str, recipient: str, raw: bytes) -> dict:
        # Capture the actual final DATA reply. Never resend after a lost response.
        conn = smtplib.SMTP(HOST, self._smtp, timeout=10)
        try:
            conn.login(sender, self._passwords[sender])
            code, reply = conn.mail(sender)
            if code == 250:
                code, reply = conn.rcpt(recipient)
                if code in (250, 251):
                    try:
                        code, reply = conn.data(raw)
                    except smtplib.SMTPDataError as exc:
                        code, reply = exc.smtp_code, exc.smtp_error
            return {"code": code, "reply": reply.decode("utf-8", "replace")}
        finally:
            conn.close()

    def inspect(self, recipient: str, message_id: str, *, mark_read: bool = False) -> dict | None:
        if not re.fullmatch(r'<[^<>"\\\s]+>', message_id):
            raise ValueError("expected a bracketed Message-ID")
        with imaplib.IMAP4(HOST, self._imap, timeout=10) as conn:
            conn.login(recipient, self._passwords[recipient])
            _ok(conn.select("INBOX", readonly=not mark_read))
            hits = _ok(conn.uid("search", None, "HEADER", "Message-ID", f'"{message_id}"'))[
                0
            ].split()
            if not hits:
                return None
            if len(hits) != 1:
                raise ValueError("ambiguous Message-ID in recipient mailbox")
            uid = hits[0].decode("ascii")
            data = _ok(conn.uid("fetch", uid, "(BODY.PEEK[])"))
            parts = [part[1] for part in data if isinstance(part, tuple)]
            if len(parts) != 1:
                raise OSError("missing or incomplete message body")
            raw = parts[0]
            if BytesHeaderParser().parsebytes(raw).get_all("Message-ID") != [message_id]:
                raise ValueError("IMAP result does not match the exact Message-ID")
            if mark_read:
                _ok(conn.uid("store", uid, "+FLAGS", r"(\Seen)"))
            flags = _ok(conn.uid("fetch", uid, "(FLAGS)"))
            if not flags or not flags[0] or b"FLAGS (" not in flags[0]:
                raise OSError("missing message flags")
            seen = b"\\Seen" in imaplib.ParseFlags(flags[0])
            if mark_read and not seen:
                raise OSError("mailbox did not confirm the read flag")
            return {"uid": uid, "seen": seen, "raw": base64.b64encode(raw).decode("ascii")}


@contextmanager
def local_mailbox(addresses: list[str], reject: str | None = None, jar=DEFAULT_JAR):
    """Run one test-only store and discard it when the owning branch exits."""
    jar = Path(jar).resolve()
    if sha256(jar.read_bytes()).hexdigest() != JAR_SHA256:
        raise ValueError("GreenMail 2.1.19 jar SHA-256 mismatch")
    passwords = {address: secrets.token_hex(24) for address in addresses}
    command = [
        "java",
        "-cp",
        str(jar),
        str(ROOT / "scripts/LocalMailbox.java"),
        reject or "-",
        *addresses,
    ]
    with subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    ) as proc:
        try:
            proc.stdin.writelines(passwords[address] + "\n" for address in addresses)
            proc.stdin.flush()
            if not select.select([proc.stdout], [], [], 20)[0]:
                raise TimeoutError("GreenMail startup timed out")
            ready = proc.stdout.readline().split()
            if len(ready) != 3 or ready[0] != "READY":
                raise OSError("GreenMail did not report its loopback ports")
            yield Client(int(ready[1]), int(ready[2]), passwords)
        finally:
            with suppress(BrokenPipeError):
                proc.stdin.close()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
