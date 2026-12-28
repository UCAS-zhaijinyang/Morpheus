"""Validate employee binding against an isolated real Synapse server when installed."""

from importlib.util import find_spec
import json

import pytest

from morpheus.simulation.matrix import local_matrix


@pytest.mark.parametrize(
    "users,teams",
    [
        ([], {}),
        (["u", "u"], {}),
        (["u"], {"u": ["u"]}),
        (["u"], {"group": ["other"]}),
        (["u"], {"group": []}),
    ],
)
def test_invalid_roster(users, teams):
    with pytest.raises(ValueError, match="roster"):
        with local_matrix(users, teams):
            pytest.fail("invalid roster started")


@pytest.mark.skipif(find_spec("synapse") is None, reason="requires optional Matrix Synapse")
def test_private_and_team_messages_by_distinct_accounts():
    users = [f"employee-{i}" for i in range(8)]
    a, b, c, *_ = users
    teams = {"all": users, "engineering": [a, b], "operations": users[2:]}
    with local_matrix(users, teams) as service:
        p = service.post(a, b, "请复核报告版本。")
        reply = service.post(b, a, "已核对 v1。")
        assert service.read(b, b, p["event_id"])["sender"] == a
        assert service.read(a, b, reply["event_id"])["text"] == "已核对 v1。"
        assert p["room_id"] == reply["room_id"] and p["event_id"] != reply["event_id"]
        with pytest.raises(PermissionError):
            service.read(c, b, p["event_id"])
        with pytest.raises(PermissionError):
            service.post(c, "engineering", "denied")
        with pytest.raises(PermissionError):
            service.post("outside", "all", "denied")
        with pytest.raises(PermissionError):
            service.post(a, "@someone:external.test", "denied")
        first = service.post(a, "engineering", "初稿\n待核对")
        second = service.post(b, "engineering", "修订稿\n已核对")
        assert first["room_id"] != p["room_id"]
        assert service.read(b, "engineering", first["event_id"])["text"] == "初稿\n待核对"
        assert service.read(a, "engineering", second["event_id"])["sender"] == b
        with pytest.raises(PermissionError):
            service.read(c, "engineering", first["event_id"])
        with pytest.raises(PermissionError):
            service.read(b, "all", first["event_id"])
        public = service.post(c, "all", "公告")
        assert all(service.read(uid, "all", public["event_id"])["text"] == "公告" for uid in users)
        assert "access_token" not in json.dumps([p, reply, first, second, public])
    with pytest.raises(PermissionError):
        service.post(a, b, "closed")
