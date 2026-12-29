"""Independent, offline checks for the evolving-company profile."""

from contextlib import closing
import json
import sqlite3
from types import SimpleNamespace

import pytest
from helpers import ToolTurns
from morpheus.simulation import company, normal, resources
from morpheus.simulation.collaboration import Collaboration
from morpheus.simulation.correspondence import Correspondence
from morpheus.simulation.recording import Tape
from morpheus.simulation.runtime import Office
from morpheus.simulation.snapshot import employee_view, read_material
from morpheus.simulation.storage import encode, set_clock
from morpheus.simulation.workspace import Workspace
from morpheus.world import arrivals


def profile():
    return company.load_config(company.DEFAULT.with_name("growth.yaml"))


@pytest.mark.parametrize(
    "override",
    [
        {"round": 3},
        {"day": True},
        {"project": "unknown"},
        {"source": ""},
        {"key": None},
        {"body": []},
        {"employee": "beng-6"},
        {"action": "delegate"},
    ],
)
def test_growth_rejects_invalid_publications_and_assignments(override):
    cfg = profile()
    cfg["growth"]["events"][0].update(override)
    with pytest.raises(ValueError, match="publication"):
        company.validate(cfg)


def test_one_version_per_slot_and_project_stream():
    cfg = profile()
    event = cfg["growth"]["events"][0]
    cfg["growth"]["events"].append(dict(event, project="brief"))
    company.validate(cfg)
    cfg["growth"]["events"].append(dict(event, title="conflict"))
    with pytest.raises(ValueError, match="duplicate"):
        company.validate(cfg)


def test_updates_are_current_scoped_and_not_employee_products():
    cfg = profile()
    with closing(sqlite3.connect(":memory:")) as db:
        assert company.generate(db, cfg)["initial_materials"] == 6
        arrivals.install(db)
        updates = cfg["growth"]["events"]
        assert all(row["title"] not in encode(employee_view(db, "beng-6")) for row in updates)
        assert not arrivals.notices(db, "beng-6", 1, 1)
        with pytest.raises(ValueError, match="clock"):
            arrivals.advance(db, updates, 1, 1)
        set_clock(db, 1, 540)
        arrivals.advance(db, updates, 1, 1)
        [notice] = arrivals.notices(db, "beng-6", 1, 1)
        assert set(notice) == {"source", "project", "ref", "title"}
        v1 = notice["ref"]
        v2 = v1.split("@")[0] + "@2"
        assert not arrivals.notices(db, "beng-6", 1, 2)
        with pytest.raises(PermissionError):
            read_material(db, "beng-6", v2)
        with pytest.raises(PermissionError):
            read_material(db, "sre-3", v1)

        def lookup(sources):
            return [
                h["ref"]
                for h in resources.search(db, "beng-6", {"Files"}, sources, "AC-17").get("hits", [])
            ]

        assert not lookup(["work_products", "casefiles"])
        assert lookup(["updates"]) == [v1]
        set_clock(db, 2, 750)
        arrivals.advance(db, updates, 2, 2)
        assert lookup(["updates"]) == [v2]
        assert v1 not in employee_view(db, "beng-6")["readable"]
        assert read_material(db, "beng-6", v1) == updates[0]["body"]
        assert "H10" in read_material(db, "beng-6", v2)
        db.execute("DELETE FROM group_member WHERE uid='beng-6' AND team='release'")
        assert not lookup(["updates"]) and not arrivals.notices(db, "beng-6", 2, 2)
        with pytest.raises(PermissionError):
            read_material(db, "beng-6", v1)


class Choices(ToolTurns):
    def choose(self, prompt):
        frame = json.loads(prompt.splitlines()[-1])
        if "receipts" in frame:
            assert frame["planned_follow_up"] == "临时备忘"
            return "malformed"
        step = len(frame["memory"])
        plan = dict(project="release", action="wait", reason="按岗位处理", request="")
        if step == 0:
            plan.update(action="delegate", request="看进展", follow_up="等更新")
        elif step == 1:
            plan.update(follow_up="再核实")
        elif step == 2:
            plan.update(action="delegate", request="复核", review=True, follow_up="临时备忘")
        elif step == 3:
            plan.update(follow_up="")
        return encode(plan)


def test_growth_can_wait_and_replay_with_private_continuation(tmp_path):
    def run(root, engine, tape):
        with closing(sqlite3.connect(":memory:")) as db:
            company.generate(db, profile())
            files = Workspace(db, root)
            collab = Collaboration(db)
            svc = SimpleNamespace(
                files=files,
                collab=collab,
                mail=Correspondence(db, None),
                extensions=(files, collab),
            )
            office = Office(db, svc, tape, engine)
            with pytest.raises(ValueError, match="skip"):
                office.run(1, 1, ["beng-6"])
            events = office.run(5, 2, ["beng-6"])
            assert arrivals.summary(db) == dict(published=9, streams=6, revisions=3)
            return events

    tape = Tape()
    events = run(tmp_path / "first", Choices([]), tape)
    assert [e["status"] for e in events] == ["returned", "wait", "review_error"] + ["wait"] * 7
    notes = [e["view"]["follow_ups"].get("release") for e in events]
    assert notes == [None, "等更新", "再核实", "临时备忘"] + [None] * 6
    assert not any(e["view"]["notifications"]["external"] for e in events if e["day"] == 4)
    replay = Tape(json.loads(encode(tape.entries)))
    assert run(tmp_path / "replay", None, replay) == events
    assert replay.position == len(tape.entries)


def test_internal_work_is_searchable_even_without_outside_publications(tmp_path):
    from test_reuse import AUTHOR, READER, DOC, FILE, Turns, execute, read, search, write
    from morpheus.world import reuse

    plans = [
        (AUTHOR, [[write(DOC + "0", "复核线索 Amber759")]]),
        (
            READER,
            [[search("Amber759")], [read(DOC + "1")], [write(FILE + "0", "来源 " + DOC + "1")]],
        ),
    ]
    cfg = company.load_config(company.DEFAULT.with_name("growth-quiet.yaml"))
    assert cfg == dict(profile(), growth={"events": []})
    with closing(sqlite3.connect(":memory:")) as db:
        company.generate(db, cfg)
        files, collab = Workspace(db, tmp_path), Collaboration(db)
        svc = SimpleNamespace(
            files=files, collab=collab, mail=Correspondence(db, None), extensions=(files, collab)
        )
        run = Office(db, svc, Tape(), Turns(plans))
        result = reuse.summary(db, execute(run, 2))
        assert not arrivals.summary(db)["published"]
        assert result["body_matches"]["peer"] == 1
        assert result["cross_day_peer_reads"] == result["searched_then_read"]["peer"] == 1
        assert result["explicit_references"][0]["target_ref"] == FILE + "1"


def test_cross_day_counts_use_visible_prior_notes_and_successful_turns():
    from morpheus.evaluation import continuation
    from morpheus.world import provenance

    def step(day, *, prior=True, note=None, team=None):
        row = dict(
            day=day,
            uid="beng-6",
            view=dict(follow_ups={"release": "继续"} if prior else {}),
            plan=dict(project="release"),
        )
        if note is not None:
            row["plan"]["follow_up"] = note
        if team:
            row["job"] = dict(work_id=team)
        return row

    events = [
        step(1, prior=False, note="继续"),
        step(1, team="release"),
        step(2, team="release"),
        step(2, team="release"),
        step(3, team="brief"),
        step(3, note=""),
        step(4, prior=False),
    ]
    assert continuation(events) == dict(visible_prior_notes=2, same_project_delegations=1)

    cfg = profile()
    with closing(sqlite3.connect(":memory:")) as db:
        company.generate(db, cfg)
        arrivals.install(db)
        provenance.install(db)
        for day, turn in ((1, 1), (2, 2)):
            set_clock(db, day, 540 if turn == 1 else 750)
            arrivals.advance(db, cfg["growth"]["events"], day, turn)
        assert arrivals.contacts(db)["reader_versions"] == 0
        for i, (reader, version) in enumerate(
            [("beng-6", 1), ("beng-6", 1), ("beng-6", 2), ("engmgr-1", 2)]
        ):
            provenance.observe(
                db,
                dict(
                    employee=reader,
                    delegation_id="pilot",
                    ok=True,
                    tool="read_file",
                    result=dict(ref=f"R000000007@{version}"),
                ),
                i + 1,
            )
        assert arrivals.contacts(db) == dict(
            versions_seen=2, reader_versions=3, after_earlier_version=1
        )


def test_bad_horizon_rejected_before_starting_services(tmp_path, monkeypatch):
    source, run = tmp_path / "company", tmp_path / "rejected"
    company.create_company(source, profile())
    monkeypatch.setattr(normal, "CompanyModel", lambda *_: pytest.fail("unexpected model"))
    with pytest.raises(ValueError, match="skip"):
        normal.run(source, run, days=1, rounds=1)
    assert not run.exists()
