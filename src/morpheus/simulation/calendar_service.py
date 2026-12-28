"""Isolated Radicale CalDAV calendars for simulated employees. No scheduling email."""

from base64 import b64encode
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from http.client import HTTPConnection, HTTPException
import json
from pathlib import Path
import re
import secrets
from tempfile import TemporaryDirectory
from threading import Thread
from uuid import NAMESPACE_URL, uuid5
from wsgiref.simple_server import WSGIRequestHandler, make_server


_MONDAY = datetime(2026, 1, 5, tzinfo=timezone(timedelta(hours=8)))
_HOST = "127.0.0.1"


class _QuietHandler(WSGIRequestHandler):
    def log_message(self, *args):
        pass


def _event(data):
    import vobject

    week, weekday = divmod(data["day"] - 1, 5)
    local = _MONDAY + timedelta(days=7 * week + weekday, minutes=data["minute"])
    calendar = vobject.iCalendar()
    appointment = calendar.add("vevent")
    appointment.add("uid").value = data["event_id"]
    appointment.add("dtstamp").value = _MONDAY.astimezone(vobject.icalendar.utc)
    appointment.add("dtstart").value = local.astimezone(vobject.icalendar.utc)
    appointment.add("dtend").value = (local + timedelta(minutes=data["duration"])).astimezone(
        vobject.icalendar.utc
    )
    appointment.add("summary").value = data["topic"]
    appointment.add("organizer").value = f"mailto:{data['organizer']}@calendar.test"
    for user in data["attendees"]:
        appointment.add("attendee").value = f"mailto:{user}@calendar.test"
    return calendar.serialize().encode()


class _Calendar:
    def __init__(self, port, passwords):
        self._port, self._passwords = port, passwords

    def _request(self, uid, method, path, body=None):
        auth = b64encode(f"{uid}:{self._passwords[uid]}".encode()).decode()
        headers = {"Authorization": "Basic " + auth}
        if method == "PUT":
            headers.update({"Content-Type": "text/calendar; charset=utf-8", "If-None-Match": "*"})
        try:
            with closing(HTTPConnection(_HOST, self._port, timeout=10)) as conn:
                conn.request(method, path, body=body, headers=headers)
                response = conn.getresponse()
                return response.status, response.read()
        except (OSError, HTTPException):
            return 0, b""

    def read(self, uid, event_id):
        """Read an event from this user's own calendar, binding UID to its resource."""
        import vobject

        if (
            not isinstance(uid, str)
            or uid not in self._passwords
            or not isinstance(event_id, str)
            or not re.fullmatch(r"[0-9a-f]{32}", event_id)
        ):
            return {"error": "Unknown user or event"}
        status, payload = self._request(uid, "GET", f"/{uid}/work/{event_id}.ics")
        if status != 200:
            return {"error": "No readable calendar entry"}
        event = vobject.readOne(payload.decode()).vevent
        start = event.dtstart.value.astimezone(_MONDAY.tzinfo)
        attendee_ids = sorted(
            line.value.removeprefix("mailto:").removesuffix("@calendar.test")
            for line in event.contents["attendee"]
        )
        if event.uid.value != event_id or uid not in attendee_ids or start.weekday() >= 5:
            return {"error": "Inconsistent calendar entry"}
        return {
            "event_id": event_id,
            "organizer": event.organizer.value.removeprefix("mailto:").removesuffix(
                "@calendar.test"
            ),
            "attendees": attendee_ids,
            "day": (start.date() - _MONDAY.date()).days // 7 * 5 + start.weekday() + 1,
            "minute": start.hour * 60 + start.minute,
            "duration": int((event.dtend.value - start).total_seconds() // 60),
            "topic": event.summary.value,
        }

    def book(self, uid, attendees, day, minute, duration, topic):
        """Write and verify an identical meeting in each participant's authenticated calendar."""
        if not isinstance(attendees, list) or not all(
            isinstance(user, str) and user in self._passwords for user in [uid, *attendees]
        ):
            return {"error": "Unknown calendar participant"}
        if not (
            all(type(v) is int for v in (day, minute, duration))
            and 1 <= day <= 99999
            and 0 <= minute < minute + duration <= 1440
            and isinstance(topic, str)
            and topic.strip()
            and not re.search(r"[\r\n\x00]", topic)
        ):
            return {"error": "Invalid appointment"}
        data = dict(
            organizer=uid,
            attendees=sorted({uid, *attendees}),
            day=day,
            minute=minute,
            duration=duration,
            topic=topic,
        )
        data["event_id"] = uuid5(NAMESPACE_URL, json.dumps(data, sort_keys=True)).hex
        body = _event(data)
        verified = []
        for user in data["attendees"]:
            path = f"/{user}/work/{data['event_id']}.ics"
            status, _ = self._request(user, "PUT", path, body)
            # A repeated request may find an identical, already persisted entry.
            if status not in (201, 204, 412) or self.read(user, data["event_id"]) != data:
                return {
                    "error": "Unconfirmed CalDAV booking",
                    "event_id": data["event_id"],
                    "verified": verified,
                }
            verified.append(user)
        return data


@contextmanager
def local_calendar(users: list[str]):
    """Serve one throwaway tenant over a loopback socket and random per-user credentials."""
    from passlib.hash import sha512_crypt
    from radicale import Application, config

    if (
        not users
        or not all(
            isinstance(user, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}", user)
            for user in users
        )
        or len({user.casefold() for user in users}) != len(users)
    ):
        raise ValueError("Expected distinct local employee IDs")
    with TemporaryDirectory(prefix="morpheus-caldav-") as root:
        passwords = {user: secrets.token_urlsafe(32) for user in users}
        htpasswd = Path(root) / "users"
        with htpasswd.open("x", encoding="ascii") as stream:
            for user, password in passwords.items():
                stream.write(f"{user}:{sha512_crypt.using(rounds=10000).hash(password)}\n")
        settings = config.load([])
        settings.update(
            {
                "auth": {
                    "type": "htpasswd",
                    "htpasswd_filename": str(htpasswd),
                    "htpasswd_encryption": "sha512",
                },
                "rights": {"type": "owner_only"},
                "hook": {"type": "none"},
                "storage": {"filesystem_folder": str(Path(root) / "calendars")},
                "logging": {"mask_passwords": "True", "request_header_on_debug": "False"},
            }
        )
        with make_server(_HOST, 0, Application(settings), handler_class=_QuietHandler) as server:
            worker = Thread(
                target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
            )
            worker.start()
            client = _Calendar(server.server_port, passwords)
            try:
                for user in users:
                    status, _ = client._request(user, "MKCALENDAR", f"/{user}/work/")
                    if status != 201:
                        raise RuntimeError(f"CalDAV provisioning failed ({status})")
                yield client
            finally:
                passwords.clear()
                server.shutdown()
                worker.join()
