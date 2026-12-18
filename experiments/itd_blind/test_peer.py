"""Offline protocol checks using public days from both fixture accounts."""

import asyncio
from copy import deepcopy

import pytest

from . import peer, peer_fixtures
from .audit import FORBIDDEN, Probe
from .contextual import PHASE as CONTEXT_PHASE, PROTOCOL as CONTEXT_V4
from .peer import PeerInvestigation
from .public import compact, digest
from .run import configure, decide

WRITER = "ops-2"
READ = "2.5"
RECEIPT = "2.15"


@pytest.fixture(scope="module")
def cases(tmp_path_factory):
    folder = tmp_path_factory.mktemp("public_peer") / "cases"
    peer_fixtures.freeze(folder)
    return folder


def query(tool, ref=READ, **kwargs):
    return dict(tool=tool, ref=ref, **kwargs)


def nominee(edit, read=READ):
    return dict(employee=WRITER, read=read, edit=edit)


def verdict(edit, score=0.82, read=READ, receipt=RECEIPT):
    return dict(
        cmd="FINAL",
        score=score,
        rationale="Offline proposal",
        citations=[read, receipt],
        candidates=[nominee(edit, read)],
    )


def investigate(inv, requests, final):
    """Issue exactly the supplied requests. No generation or score fallback."""
    replies = [dict(cmd="QUERY", requests=batch) for batch in requests] + [final]

    class Client:
        async def request(self, phase, system, data, valid, audit):
            assert phase == peer.PHASE
            assert "peer_index" in data and not FORBIDDEN.search(compact(data))
            reply = replies.pop(0)
            assert valid(reply)
            return reply

    result = asyncio.run(inv.run(Client()))
    assert not replies
    return result


def test_peer_queries_only_follow_public_versions_before_the_read(cases):
    db, window = peer_fixtures.make_case("c01", cases)
    (e,) = db.edits
    inv = PeerInvestigation(db, window)
    _, data = inv.messages()
    assert set(inv.anchors) == set(data["version_lookup_refs"])
    assert not FORBIDDEN.search(compact(data))
    assert (READ, e["ref"]) in inv.previewed
    assert not inv.coverage() and not inv.disclosed
    edits = inv._raw(query("get_entity_interactions"))
    assert len(edits) == 1 and edits[0]["operation"] == "edit"
    assert edits[0]["user"] == WRITER and edits[0]["ref"] == e["ref"]
    groups = inv._raw(query("get_related_employees"))
    assert groups == [
        dict(
            object=e["object"],
            revision=e["revision"],
            operation="edit",
            employees=[WRITER],
        )
    ]
    assert inv._raw(query("get_employee_role", employee=WRITER)) == db.meta["roles"][0]
    # The morning read uses the same address and a different edition.
    assert not any(
        row["ref"] == e["ref"]
        for row in inv._raw(query("get_entity_interactions", "1.5"))
    )
    assert not inv.valid_request(query("get_edit_context", "1.5", edit=e["ref"]))
    earlier = inv._raw(query("get_edit_context", edit=e["ref"]))
    assert earlier["edit"] == e
    assert earlier["task"]["edit"]["targets"] == [
        dict(id=e["object"], revision=e["revision"])
    ]
    for d, t, *_ in earlier["preceding"] + earlier["following"]:
        assert (d, t) < (1, inv.events[READ]["time"])
    log = inv._raw(query("get_employee_timeline", employee=WRITER))
    assert log == sorted(log, key=lambda r: (r[0], r[1], r[2]), reverse=True)
    assert inv._raw(query("get_employee_timeline", employee=WRITER, offset=1)) == [
        row for row in log if row[0] == 0
    ]
    task = inv._raw(query("get_peer_task", employee=WRITER, offset=0, task=2))
    assert (task["employee"], task["day"]) == (WRITER, 1)
    original = db.window(WRITER, 1)[-1]["tasks"][1]
    limit = inv.events[READ]["time"]
    assert any(ev["time"] == limit for ev in original["events"])
    assert task["task"]["events"] == [
        ev for ev in original["events"] if ev["time"] < limit
    ]
    assert task["task"]["events"] and not inv.disclosed


def test_multi_document_read_tracks_each_edition_without_choosing_a_writer(cases):
    db, window = peer_fixtures.make_case("c05", cases)
    inv = PeerInvestigation(db, window)
    ref = "2.3"
    entries = inv._raw(query("get_entity_interactions", ref))
    assert {(r["object"], r["revision"]) for r in entries} == set(inv.anchors[ref])
    assert entries == sorted(
        entries, key=lambda e: (e["day"], e["time"], e["user"], e["task"], e["ref"])
    )
    assert all((r["day"], r["time"]) < (1, inv.events[ref]["time"]) for r in entries)
    groups = inv._raw(query("get_related_employees", ref))
    assert any(
        row["operation"] == "read" and row["employees"] == ["ops-1", WRITER]
        for row in groups
    )
    assert any(
        row["operation"] == "edit" and row["employees"] == [WRITER] for row in groups
    )
    assert not inv.disclosed


@pytest.mark.parametrize("stamp", ["15:07", "15:08"])
def test_same_minute_and_later_edits_do_not_qualify(cases, stamp):
    db, window = peer_fixtures.make_case("c01", cases)
    (e,) = db.edits
    original = db._days[WRITER, 0]["tasks"].pop()
    original["time"] = stamp
    db._days[WRITER, 1]["tasks"].append(original)
    e.update(
        day=1,
        time=stamp,
        ref="W" + digest([db.org, WRITER, 1, original["task"], e["object"]])[:14],
    )
    inv = PeerInvestigation(db, window)
    assert inv.index.edit_task(e) is not None
    assert (READ, e["ref"]) not in inv.links
    assert e["ref"] not in compact(inv.preview)
    assert not inv._raw(query("get_version_history"))
    assert not inv._raw(query("get_entity_interactions"))
    assert not inv.valid_request(query("get_employee_timeline", employee=WRITER))


def test_reject_invalid_queries_without_charging_or_disclosing(cases):
    db, window = peer_fixtures.make_case("c01", cases)
    inv = PeerInvestigation(db, window)
    bad = [
        query("get_related_employees", "2.4"),  # call, not returned resource
        query("get_entity_interactions", "2.15"),  # application receipt
        query("get_related_employees", "9.99"),
        query("get_related_employees", None),
        query("get_related_employees", employee=WRITER),
        query("get_entity_interactions", revision=1),
        query("get_edit_context", edit="W00000000000000"),
        query("get_edit_context", edit=[]),
        query("get_edit_context", edit=db.edits[0]["ref"], employee=WRITER),
        query(
            "get_employee_role", employee="ops-1"
        ),  # known, not linked to this edition
        query("get_employee_role", employee="ops-99"),
        query("get_employee_timeline", employee=WRITER, offset=True),
        query("get_employee_timeline", employee=WRITER, offset=-1),
        query("get_employee_timeline", employee=WRITER, offset=2),
        query("get_peer_task", employee=WRITER, task=True, offset=1),
        query("get_peer_task", employee=WRITER, task=1),
        query("get_peer_task", employee=WRITER, task=99, offset=1),
        query("get_peer_task", employee=WRITER, task=1, offset=0, page=9999),
    ]
    for invalid in bad:
        assert not inv.valid_request(invalid), invalid
        assert not inv.accept(dict(cmd="QUERY", requests=[invalid]))
    with pytest.raises(ValueError):
        inv.record([query("get_version_history"), bad[0]])
    assert not inv.pages_used and not inv.disclosed and not inv.coverage()


@pytest.mark.parametrize(
    "case,ref,receipt",
    [("c01", "2.5", "2.15"), ("c03", "1.7", "1.15"), ("c05", "2.3", "2.15")],
)
def test_writer_requires_completed_history_and_a_consequential_receipt(
    cases, case, ref, receipt
):
    db, window = peer_fixtures.make_case(case, cases)
    inv = PeerInvestigation(db, window)
    e = db.edits[0]["ref"]
    final = verdict(e, read=ref, receipt=receipt)
    history = query("get_version_history", ref)
    assert not inv.accept(final)
    inv.record([query("get_edit_context", ref, edit=e)])
    assert inv.valid_request(history) and not inv.disclosed
    assert not inv.accept(
        final
    )  # a populated preview/cache is not delivered version history
    out = investigate(inv, [[history]], final)
    assert out["score"] == final["score"]
    assert out["candidates"] == [nominee(e, ref)]
    assert out["source_checks"][0]["disposition"] == "supported"
    assert [ref, e] in out["review"]["peers"]["shown"]
    assert not inv.accept(verdict("W00000000000000", read=ref, receipt=receipt))
    assert not inv.accept(
        dict(final, candidates=[dict(nominee(e, ref), employee="ops-1")])
    )


@pytest.mark.parametrize("damage", ["forged_ref", "missing_task", "mismatched_task"])
def test_journal_without_a_verified_task_is_only_an_unconfirmed_proposal(cases, damage):
    db, window = peer_fixtures.make_case("c01", cases)
    (e,) = db.edits
    if damage == "forged_ref":
        e["ref"] = "W00000000000000"
    elif damage == "missing_task":
        db._days[WRITER, 0]["tasks"].pop()
    else:
        db._days[WRITER, 0]["tasks"][-1]["edit"]["value"] = "other"
    inv = PeerInvestigation(db, window)
    assert not inv.valid_request(query("get_edit_context", edit=e["ref"]))
    assert (READ, e["ref"]) not in inv.previewed
    out = investigate(inv, [[query("get_version_history")]], verdict(e["ref"]))
    assert out["score"] == 0.82 and not out["candidates"]
    (check,) = out["source_checks"]
    assert check["proposal"] == nominee(e["ref"])
    assert check["disposition"] == "peer_task_unseen"
    assert not out["review"]["peers"]["shown"]


@pytest.mark.parametrize("deliver_context", [False, True])
def test_unpreviewed_task_needs_an_actual_context_lookup(
    cases, monkeypatch, deliver_context
):
    monkeypatch.setattr(peer, "PREVIEW_CHARS", 0)
    db, window = peer_fixtures.make_case("c01", cases)
    e = db.edits[0]["ref"]
    inv = PeerInvestigation(db, window)
    assert not inv.previewed
    context = query("get_edit_context", edit=e)
    assert inv.valid_request(context)
    batch = [query("get_version_history")]
    if deliver_context:
        batch.append(context)
    out = investigate(inv, [batch], verdict(e))
    assert bool(out["candidates"]) == deliver_context
    assert bool(out["review"]["peers"]["shown"]) == deliver_context


@pytest.mark.parametrize(
    "score,receipt,expected",
    [(0.10, RECEIPT, "no_incident"), (0.91, "1.15", "no_aligned_receipt")],
)
def test_peer_evidence_cannot_override_score_or_a_different_tasks_receipt(
    cases, score, receipt, expected
):
    db, window = peer_fixtures.make_case("c01", cases)
    e = db.edits[0]["ref"]
    out = investigate(
        PeerInvestigation(db, window),
        [[query("get_version_history")]],
        verdict(e, score, receipt=receipt),
    )
    assert out["score"] == score and not out["candidates"]
    assert out["source_checks"][0]["disposition"] == expected


@pytest.mark.parametrize("method", ["sequential", "rlm"])
def test_mole_request_and_reply_remain_identical_to_the_account_local_protocol(
    cases, method, monkeypatch
):
    configure()
    db, window = peer_fixtures.make_case("c01", cases)

    def forbid(*args, **kwargs):
        raise AssertionError("MOLE attempted a cross-account lookup")

    monkeypatch.setattr(db, "iter_days", forbid)
    monkeypatch.setattr(db, "history", forbid)

    class Record(Probe):
        def __init__(self):
            super().__init__()
            self.history = []

        async def request(self, phase, system, data, valid, audit):
            self.history.append((phase, system, deepcopy(data)))
            assert not FORBIDDEN.search(compact(data))
            assert "peer_index" not in compact(data)
            assert db.edits[0]["ref"] not in compact(data)
            return await super().request(phase, system, data, valid, audit)

    current, archived = Record(), Record()
    result = asyncio.run(decide(current, db, window, method))
    reference = asyncio.run(decide(archived, db, window, method, protocol=CONTEXT_V4))
    assert current.history and current.history == archived.history
    assert result == reference and "candidates" not in result
    assert not hasattr(db, "_peer_index")


def test_short_window_excludes_older_journal_even_for_inherited_lookups(cases):
    db, window = peer_fixtures.make_case("c01", cases)
    inv = PeerInvestigation(db, window[-1:])
    assert not inv.links and not inv.previewed
    for tool in (
        "get_entity_interactions",
        "get_version_history",
        "get_entity_history",
        "get_entity_editors",
    ):
        assert inv._raw(query(tool)) == []
    inv.record([query("get_entity_version_history")])
    assert inv.coverage()[0]["query"] == query("get_version_history")
    assert not inv.disclosed and not inv.accept(verdict(db.edits[0]["ref"]))


def test_tied_writers_stay_ambiguous_even_after_both_tasks_are_visible(cases):
    db, window = peer_fixtures.make_case("c01", cases)
    e = db.edits[0]
    other = window[0]["user"]
    t = deepcopy(db._days[WRITER, 0]["tasks"][-1])
    db._days[other, 0]["tasks"].append(t)
    window[0]["tasks"].append(deepcopy(t))
    new_ref = "W" + digest([db.org, other, 0, t["task"], e["object"]])[:14]
    db.edits.append(dict(e, editor=other, ref=new_ref))
    inv = PeerInvestigation(db, window)
    assert set(inv.links) == {(READ, e["ref"]), (READ, new_ref)}
    result = investigate(
        inv,
        [
            [
                query("get_version_history"),
                query("get_edit_context", edit=e["ref"]),
                query("get_edit_context", edit=new_ref),
            ]
        ],
        verdict(e["ref"]),
    )
    assert result["score"] == 0.82 and not result["candidates"]
    assert result["source_checks"][0]["disposition"] == "ambiguous_editors"


def test_partial_context_page_cannot_substitute_for_the_unseen_task(cases, monkeypatch):
    monkeypatch.setattr(peer, "PREVIEW_CHARS", 0)
    db, window = peer_fixtures.make_case("c01", cases)
    e = db.edits[0]["ref"]
    db._days[WRITER, 0]["tasks"][-1]["activity"] += "x" * peer.PAGE
    inv = PeerInvestigation(db, window)
    batch = [query("get_version_history"), query("get_edit_context", edit=e)]
    result = investigate(inv, [batch], verdict(e))
    assert result["review"]["peers"]["tools"][0]["unread"] > 0
    assert not result["candidates"] and not result["review"]["peers"]["shown"]


def test_peer_v5_and_archived_context_are_explicitly_replayable(cases):
    db, window = peer_fixtures.make_case("c01", cases)
    edit = db.edits[0]["ref"]

    class Script:
        def __init__(self, phase):
            self.phase = phase

        async def request(self, phase, system, data, valid, audit):
            assert phase == self.phase
            assert ("peer_index" in data) == (phase == peer.PHASE)
            assert not FORBIDDEN.search(compact(data))
            reply = (
                verdict(edit)
                if data["notebook"]
                else dict(cmd="QUERY", requests=[query("get_version_history")])
            )
            assert valid(reply)
            return reply

    archived = asyncio.run(
        decide(Script(CONTEXT_PHASE), db, window, "morpheus", protocol=CONTEXT_V4)
    )
    assert not hasattr(db, "_peer_index")
    current = asyncio.run(
        decide(Script(peer.PHASE), db, window, "morpheus", protocol=peer.PROTOCOL)
    )
    assert "peers" in current["review"] and "peers" not in archived["review"]
    assert current["candidates"] == archived["candidates"] == [nominee(edit)]
