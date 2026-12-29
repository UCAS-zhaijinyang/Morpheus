"""Disposable Matrix Synapse tenant, with one unprivileged session per simulated employee."""

from contextlib import contextmanager
from hashlib import sha1
import hmac
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import build_opener, ProxyHandler, Request

_HOST = "127.0.0.1"
_CLIENT = "/_matrix/client/v3/"
_REGISTER = "/_synapse/admin/v1/register"


def _settings(port, secret):
    # Only client endpoints are served. No federated rooms, external key servers or telemetry.
    rate = {"per_second": 100, "burst_count": 200}
    return {
        "server_name": "morpheus.test",
        "listeners": [
            {
                "type": "http",
                "port": port,
                "bind_addresses": [_HOST],
                "resources": [{"names": ["client"]}],
            }
        ],
        "database": {"name": "sqlite3", "args": {"database": "tenant.db"}},
        "report_stats": False,
        "trusted_key_servers": [],
        "federation_domain_whitelist": [],
        "enable_registration": False,
        "registration_shared_secret": secret,
        "macaroon_secret_key": secrets.token_urlsafe(32),
        "enable_metrics": False,
        "url_preview_enabled": False,
        "rc_message": rate,
        "rc_room_creation": rate,
        "rc_invites": {k: rate for k in ("per_room", "per_user", "per_issuer")},
        "rc_joins": {"local": rate},
        "rc_joins_per_room": rate,
    }


class Matrix:
    """Bind caller identity and validate membership again when retrieving an event."""

    def __init__(self, port):
        self._origin = f"http://{_HOST}:{port}"
        self._opener = build_opener(ProxyHandler({}))
        self._tokens = {}
        self._accounts = {}
        self._rooms = {}
        self._teams = {}
        self._events = {}
        self._history = {}

    def _request(self, path, data=None, *, uid=None, method=None):
        headers = {"Content-Type": "application/json"}
        if uid is not None:
            headers["Authorization"] = f"Bearer {self._tokens[uid]}"
        raw = json.dumps(data).encode() if data is not None else None
        req = Request(self._origin + path, data=raw, headers=headers, method=method)
        try:
            with self._opener.open(req, timeout=15) as response:
                return json.load(response)
        except HTTPError as exc:
            exc.close()
            raise OSError(f"Local Matrix service returned HTTP {exc.code}") from None

    def _provision(self, users, teams, secret):
        # Synapse's shared-secret registration protocol creates regular accounts and devices.
        for i, uid in enumerate(users):
            name = f"member{i}"
            password = secrets.token_urlsafe(32)
            nonce = self._request(_REGISTER)["nonce"]
            raw = "\0".join([nonce, name, password, "notadmin"]).encode()
            result = self._request(
                _REGISTER,
                dict(
                    nonce=nonce,
                    username=name,
                    password=password,
                    admin=False,
                    mac=hmac.new(secret.encode(), raw, sha1).hexdigest(),
                ),
            )
            self._tokens[uid] = result["access_token"]
            self._accounts[uid] = result["user_id"]
        for team, members in teams.items():
            self._teams[team] = frozenset(members)
            self._rooms[team] = self._create(members, direct=False)

    def _create(self, members, direct):
        owner, *others = members
        room = self._request(
            _CLIENT + "createRoom",
            {
                "preset": "private_chat",
                "visibility": "private",
                "is_direct": direct,
                "creation_content": {"m.federate": False},
                "invite": [self._accounts[u] for u in others],
            },
            uid=owner,
        )["room_id"]
        for uid in others:
            result = self._request(_CLIENT + "join/" + quote(room, safe=""), {}, uid=uid)
            if result["room_id"] != room:
                raise ValueError("Unexpected Matrix room")
        return room

    def post(self, uid: str, destination: str, text: str):
        if uid not in self._tokens:
            raise PermissionError("Unknown Matrix sender")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("Empty message")
        if destination in self._teams:
            if uid not in self._teams[destination]:
                raise PermissionError("No team membership")
            key = destination
        elif destination in self._tokens:
            key = frozenset((uid, destination))
            if key not in self._rooms:
                self._rooms[key] = self._create(
                    [uid] if uid == destination else [uid, destination], True
                )
        else:
            raise PermissionError("Unknown Matrix destination")
        room = self._rooms[key]
        path = (
            _CLIENT
            + "rooms/"
            + quote(room, safe="")
            + "/send/m.room.message/"
            + secrets.token_hex(16)
        )
        result = self._request(path, {"msgtype": "m.text", "body": text}, uid=uid, method="PUT")
        eid = result["event_id"]
        self._events[eid] = (key, uid)
        return {"event_id": eid, "room_id": room, "sender": uid, "destination": destination}

    def restore(self, original, author, destination, text, reader):
        """Rebind a historical logical ID after checking the fresh room and sender."""
        if original in self._history or original in self._events:
            raise ValueError("Duplicate historical event")
        physical = self.post(author, destination, text)["event_id"]
        actual = self.read(reader, destination, physical)
        if actual["sender"] != author or actual["text"] != text:
            raise ValueError("Matrix history differs")
        self._history[original] = physical

    def read(self, uid: str, destination: str, event_id: str):
        event_id = self._history.get(event_id, event_id)
        if uid not in self._tokens or event_id not in self._events:
            raise PermissionError("No accessible Matrix event")
        key, sender = self._events[event_id]
        if isinstance(key, str):
            allowed = uid in self._teams[key] and key == destination
        else:
            allowed = uid in key and destination in key
        if not allowed:
            raise PermissionError("Event does not belong to this conversation")
        room = self._rooms[key]
        path = _CLIENT + "rooms/" + quote(room, safe="") + "/event/" + quote(event_id, safe="")
        event = self._request(path, uid=uid)
        if (
            event.get("room_id") != room
            or event.get("event_id") != event_id
            or event.get("sender") != self._accounts[sender]
            or event.get("type") != "m.room.message"
            or event.get("content", {}).get("msgtype") != "m.text"
        ):
            raise ValueError("Unexpected Matrix response")
        return {
            "event_id": event_id,
            "room_id": room,
            "sender": sender,
            "text": event["content"]["body"],
        }


@contextmanager
def local_matrix(users: list[str], teams: dict[str, list[str]]):
    """Use only a private temporary Synapse database and local test credentials."""
    if (
        not users
        or len(set(users)) != len(users)
        or set(users) & teams.keys()
        or any(not isinstance(name, str) or not name.strip() for name in [*users, *teams])
        or any(
            not members or len(set(members)) != len(members) or not set(members) <= set(users)
            for members in teams.values()
        )
    ):
        raise ValueError("Invalid Matrix roster or team")
    with TemporaryDirectory(prefix="morpheus-matrix-") as root:
        with socket.socket() as sock:
            sock.bind((_HOST, 0))
            port = sock.getsockname()[1]
        secret = secrets.token_urlsafe(32)
        config = Path(root) / "homeserver.yaml"
        with config.open("x") as stream:
            os.fchmod(stream.fileno(), 0o600)
            json.dump(_settings(port, secret), stream)
        env = {"HOME": root, "PATH": os.environ["PATH"], "TMPDIR": root, "PYTHONNOUSERSITE": "1"}
        cmd = [sys.executable, "-m", "synapse.app.homeserver", "-c", str(config)]
        with subprocess.Popen(
            cmd, cwd=root, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        ) as server:
            client = Matrix(port)
            try:
                deadline = time.monotonic() + 40
                while server.poll() is None:
                    try:
                        client._request("/_matrix/client/versions")
                        break
                    except OSError:
                        if time.monotonic() > deadline:
                            raise TimeoutError("Local Matrix did not start in time") from None
                        time.sleep(0.1)
                else:
                    raise RuntimeError(
                        "Local Matrix startup failed. Check the Synapse dependencies."
                    )
                client._provision(users, teams, secret)
                yield client
            finally:
                client._tokens.clear()
                server.terminate()
                try:
                    server.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait()
