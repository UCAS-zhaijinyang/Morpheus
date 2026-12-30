"""Day-boundary rollout preserves the old meeting and brings forward unresolved suggestions."""

from contextlib import closing, contextmanager
from copy import deepcopy

import pytest
from test_meetings import Staff
from test_smoke_audit import local_state
from morpheus.simulation import checkpoint, company, normal, restoration
from morpheus.simulation.snapshot import open_snapshot
from scripts.audit_continuous import check
from scripts.audit_branches import audit
from scripts.audit_smoke import check_publications


class Engine(Staff):
    def __init__(self, model):
        super().__init__(propose=True)

    def usage(self):
        return {"test_double": True}


@contextmanager
def restored(db, root, tape, engineers):
    with local_state(db, root, tape, engineers) as services:
        if tape.parent is not None:
            tape.restored = restoration.inventory(db, tape.parent["run"]["events"])
        yield services


def test_upgrade_imports_public_suggestions_without_rewriting_prior_minutes(tmp_path, monkeypatch):
    monkeypatch.setattr(normal, "CompanyModel", Engine)
    monkeypatch.setattr(normal, "services", restored)
    src, base, snap, first, again, last = (
        tmp_path / n for n in ("org", "old", "day3", "up", "day5", "more")
    )
    cfg = company.load_config(company.ENTERPRISE)
    company.create_company(src, cfg)
    normal.run(
        src,
        base,
        days=3,
        roster=["engmgr-1", "beng-6", "pleng-3"],
        workers=1,
        coordination="review",
        continuous=False,
    )
    checkpoint.freeze(base, snap)
    old = normal.read_report(base)
    assert "enterprise_from" not in old["options"]
    normal.resume(snap, first, days=2, continuous=True)
    report = normal.read_report(first)
    assert report["options"]["enterprise_from"] == report["options"]["fresh_context_from"] == 4
    assert report["run"]["events"][: len(old["run"]["events"])] == old["run"]["events"]
    assert not any("improvement_appendix" in e for e in report["run"]["events"])
    branch = audit(snap, [first])["branches"][0]
    follow = branch["coordination"]["improvements"]
    assert follow["imported"] == follow["seen_by_maintainers"] == follow["pending_end"] == 1
    assert follow["proposed"] == 0 and not follow["decisions"]
    checkpoint.freeze(first, again)
    normal.resume(again, last, days=2)
    audit(again, [last])
    final = normal.read_report(last)
    assert final["options"]["support_from"] == final["options"]["evidence_scope_from"] == 4
    assert final["options"]["project_state_from"] == final["options"]["meeting_results_from"] == 4
    assert all(
        "archives" in e["view"]["coordination"] and "improvements" in e["view"]["coordination"]
        for e in final["run"]["events"]
        if "view" in e and e["day"] > 3
    )
    with (
        closing(open_snapshot(last / "final.sqlite3")) as db,
        closing(open_snapshot(src / "day0.sqlite3")) as original,
    ):
        check_publications(
            db, original, 7, 2, final["run"]["events"], ongoing_from=4, support_from=4
        )
        assert db.execute("select count(*) from harness_improvement where day=3").fetchone() == (1,)
        assert db.execute(
            "select count(*) from business_publication where stream like 'calendar/%'"
        ).fetchone() == (2,)
        bad = deepcopy(final)
        member = next(
            e["view"]["coordination"]
            for e in bad["run"]["events"]
            if e["day"] == 4 and e["uid"] == "beng-6"
        )
        member["improvements"] = {"release": [{"id": 1}]}
        with pytest.raises(ValueError, match="maintenance inbox"):
            check(db, bad)
        member.update(improvements={}, archives={"future": {"status": "delivered"}})
        with pytest.raises(ValueError, match="archive status"):
            check(db, bad)


@pytest.mark.parametrize(
    "key,day",
    [
        ("enterprise_from", 2),
        ("enterprise_from", True),
        ("fresh_context_from", 2),
        ("fresh_context_from", 1),
        ("meeting_results_from", 2),
        ("support_from", 2),
        ("evidence_scope_from", 6),
    ],
)
def test_rollout_can_only_begin_on_an_existing_day_boundary(key, day):
    cfg = company.load_config(company.ENTERPRISE)
    options = dict(days=8, rounds=2, coordination=[[1, "review"]], enterprise_from=6)
    options[key] = day
    with pytest.raises(ValueError):
        normal._protocol(options, cfg, {1, 6})


@pytest.mark.parametrize("from_snapshot", [False, True])
def test_explicit_continuous_uses_review_when_no_prior_policy(tmp_path, monkeypatch, from_snapshot):
    monkeypatch.setattr(normal, "CompanyModel", Engine)
    monkeypatch.setattr(normal, "services", restored)
    src, base, snap, run = (tmp_path / n for n in ("org", "old", "day1", "continuous"))
    company.create_company(src, company.load_config(company.ENTERPRISE))
    if from_snapshot:
        normal.run(src, base, days=1, roster=["engmgr-1"], workers=1)
        checkpoint.freeze(base, snap)
        normal.resume(snap, run, days=1, continuous=True)
    else:
        normal.run(src, run, days=1, roster=["engmgr-1"], workers=1, continuous=True)
    opts = normal.read_report(run)["options"]
    assert opts["coordination"] == [[2 if from_snapshot else 1, "review"]]
    assert (
        opts["evidence_scope_from"]
        == opts["support_from"]
        == opts["enterprise_from"]
        == opts["fresh_context_from"]
        == opts["coordination"][0][0]
    )
    assert normal.verify(run)["verified"]


def test_controlled_material_is_a_scoped_new_fact_and_survives_replay(tmp_path, monkeypatch):
    monkeypatch.setattr(normal, "CompanyModel", Engine)
    monkeypatch.setattr(normal, "services", restored)
    src, base, snap, first, again, last, control = (
        tmp_path / n for n in ("org", "base", "day1", "material", "day2", "more", "control")
    )
    company.create_company(src, company.load_config(company.ENTERPRISE))
    normal.run(src, base, days=1, roster=["engmgr-1", "incmd-1"], workers=1, continuous=True)
    checkpoint.freeze(base, snap)
    record = ["release", "季度账务归档", "账务核对记录", "本季度无额外导入批次。"]
    normal.resume(snap, first, days=1, project_material=record)
    normal.resume(snap, control, days=1)
    pair = audit(snap, [control, first])["branches"]
    assert "branch_materials" not in pair[0]
    (row,) = pair[1]["branch_materials"]
    assert row["day"] == 2 and row["body"] == record[-1]
    assert pair[1]["writes"] == pair[0]["writes"] == {}
    checkpoint.freeze(first, again)
    normal.resume(again, last, days=1)
    assert not audit(again, [last])["branches"][0]["branch_materials"]
    report = normal.read_report(last)
    with (
        closing(open_snapshot(last / "final.sqlite3")) as db,
        closing(open_snapshot(src / "day0.sqlite3")) as original,
    ):
        check_publications(
            db,
            original,
            3,
            2,
            report["run"]["events"],
            ongoing_from=1,
            support_from=1,
            branch_materials=[row],
        )
        people = [
            (e["day"], e["round"], e["uid"])
            for e in report["run"]["events"]
            if any(
                n["title"] == record[2]
                for n in e.get("view", {}).get("notifications", {}).get("external", [])
            )
        ]
        assert people == [(2, 1, "engmgr-1")]
        with pytest.raises(ValueError, match="publications differ"):
            check_publications(
                db, original, 3, 2, report["run"]["events"], ongoing_from=1, support_from=1
            )
    cfg = company.load_config(company.ENTERPRISE)
    for bad in [
        dict(day=1),
        dict(day=3),
        dict(round=2),
        dict(key="calendar/ac17-batch"),
        dict(body=" "),
        dict(project="nonexistent"),
    ]:
        options = dict(report["options"], branch_materials=[dict(row, **bad)])
        with pytest.raises(ValueError):
            normal._protocol(options, cfg, {1, 2})
