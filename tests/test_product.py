"""An operating product is a project, not a new authority over customer projects."""

from contextlib import closing
from copy import deepcopy
import json
import sqlite3

import pytest
from helpers import ToolTurns
from morpheus.__main__ import main
from morpheus.simulation import company, improvements, normal, releases
from morpheus.simulation.assistant import delegate
from morpheus.simulation.correspondence import Correspondence
from morpheus.simulation.maintenance import Maintenance
from morpheus.simulation.snapshot import employee_view, read_material
from morpheus.simulation.storage import encode, set_clock
from morpheus.world import ledger, product
from test_improvements import review
from test_simulation_correspondence import Service


def test_default_cli_has_four_projects_and_old_profiles_are_unchanged(
    tmp_path, capsys, monkeypatch
):
    origin = tmp_path / "origin"
    main(["create", str(origin)])
    company_view = json.loads(capsys.readouterr().out)
    assert company_view["projects"] == {
        "release": "engmgr-1",
        "brief": "supops-1",
        "continuity": "rellead-1",
        "harness": "engmgr-1",
    }
    assert company_view["initial_materials"] == 9
    config = json.loads((origin / "config.json").read_bytes())
    assert "普通业务咨询" in config["harness"]["prompt"]
    assert "[Harness]" not in company.load_config(company.ENTERPRISE)["harness"]["prompt"]
    for path in (company.DEFAULT, company.ENTERPRISE):
        cfg = company.load_config(path)
        assert cfg["enterprise"]["projects"] == 3
        assert "harness_project" not in cfg.get("operations", {})
    monkeypatch.setattr(normal, "_live", lambda folder, cfg, initial, options, *args: options)
    opts = normal.run(origin, tmp_path / "run")
    assert (
        opts["days"] == 5
        and opts["enterprise_from"] == 1
        and opts["coordination"] == [[1, "review"]]
    )
    assert normal.run(origin, tmp_path / "longer", days=30)["days"] == 30
    assert "coordination" not in normal.run(origin, tmp_path / "off", continuous=False)


@pytest.mark.parametrize("size", [8, 30])
def test_public_contacts_never_grant_project_or_publication_access(size):
    cfg = company.load_config(company.PRODUCT)
    cfg["enterprise"]["employees"] = size
    with closing(sqlite3.connect(":memory:")) as db:
        company.generate(db, cfg)
        team = {"engmgr-1", "pleng-3"}
        assert {
            uid for (uid,) in db.execute("SELECT uid FROM group_member WHERE team='harness'")
        } == team
        refs = [r for (r,) in db.execute("SELECT ref FROM library_scope WHERE team='harness'")]
        assert len(refs) == 2
        for (uid,) in db.execute("SELECT uid FROM staff"):
            view = employee_view(db, uid)
            assert view["harness"]["feedback"] == dict(
                project="harness",
                subject_prefix="[Harness]",
                contacts=dict(
                    Prompt=["engmgr-1"],
                    Skill=["engmgr-1"],
                    Tool=["pleng-3"],
                    RAG=["pleng-3"],
                    Memory=["pleng-3"],
                ),
            )
            if uid in team:
                assert "共享助手" in view["duty"]
                assert "harness" in view["projects"] and read_material(db, uid, refs[0])
            else:
                assert "harness" not in view["projects"] and not view["harness"]["can_publish"]
                with pytest.raises(PermissionError):
                    read_material(db, uid, refs[0])
                assert not Maintenance(db).tools(uid)


def test_product_rejects_unstaffed_grants_and_shadow_usage():
    cfg = company.load_config(company.PRODUCT)
    for case in ("owner", "stream", "inactive"):
        change = deepcopy(cfg)
        if case == "owner":
            change["harness"]["publishers"]["beng-6"] = ["Prompt"]
        if case == "stream":
            change["growth"]["events"][0]["key"] = "product/usage"
        if case == "inactive":
            change["enterprise"]["projects"] = 3
        with pytest.raises(ValueError, match="Harness project"):
            company.validate(change)


def test_product_feedback_rejects_outsiders_and_restricted_references():
    with closing(sqlite3.connect(":memory:")) as db:
        company.generate(db, company.load_config(company.PRODUCT))
        mailbox = Correspondence(db, Service())

        def send(to, body):
            return mailbox.execute(
                "t1sup-5", "send_mail", recipient=to, subject="[Harness] 反馈", body=body
            )

        (ref,) = db.execute("SELECT ref FROM library_scope WHERE team='brief' LIMIT 1").fetchone()
        for to, body in [
            ("sre-3", "资料检索不便"),
            ("engmgr-1", ref),
            ("pleng-3", "doc:brief:保密内容@2"),
            ("pleng-3", "file:personal/t1sup-5:草稿@1"),
        ]:
            assert "error" in send(to, body)
        assert not db.execute("SELECT 1 FROM correspondence").fetchone()
        assert "message_id" in send("pleng-3", "经验检索无匹配")
        ordinary = mailbox.execute(
            "beng-6",
            "send_mail",
            recipient="engmgr-1",
            subject="研发工单进展",
            body="请核对研发项目的进展和证据",
        )
        assert "message_id" in ordinary


def test_usage_counts_prior_day_only_and_drops_private_fields():
    rows = [
        dict(component="Memory", ok=False, result=dict(error="No matching shared memory")),
        dict(component="Tool", ok=False, result=dict(error="private exception")),
        dict(component="Tool", ok=True, result=dict(text="private body")),
    ]

    def event(day, team, release):
        return dict(
            day=day, job=dict(work_id=team, employee="private", release=release, records=rows)
        )

    items = [
        event(1, "brief", "release-1"),
        event(1, "brief", "release-2"),
        event(1, "harness", "private"),
        event(2, "release", "private"),
        dict(
            kind="meeting",
            team="brief",
            day=1,
            contributions=[dict(proposal=dict(component="Memory", problem="private"))],
            job=dict(work_id="brief", release="private", records=rows),
        ),
    ]
    body = product.report("harness", 2, items)["body"]
    assert "private" not in body and "brief" not in body
    assert "release-1 共 1 次委托" in body and "release-2 共 1 次委托" in body
    assert body.count("Memory 操作成功 0 次，无匹配 1 次，其他未成功 0 次") == 2
    assert body.count("Tool 操作成功 1 次，无匹配 0 次，其他未成功 1 次") == 2
    assert "Memory 1 条" in body
    assert "无业务委托" in product.report("harness", 4, items)["body"]


def test_origin_reviewer_can_link_own_product_release_without_copying_a_suggestion():
    with closing(sqlite3.connect(":memory:")) as db:
        company.generate(db, company.load_config(company.PRODUCT))
        ledger.install(db)
        improvements.install(db)
        set_clock(db, 1, 540)
        improvements.record(
            db,
            dict(
                day=1,
                team="release",
                minutes_ref=None,
                view_seq=0,
                contributions=[
                    dict(
                        uid="beng-6",
                        proposal=dict(
                            component="Skill", problem="原项目私有反馈", change="调整检查项"
                        ),
                    )
                ],
            ),
        )
        assert improvements.pending(db, "engmgr-1").keys() == {"release"}
        assert not improvements.pending(db, "pleng-3")

        def work(team, tag, call):
            return delegate(
                db,
                "engmgr-1",
                "核对本人维护的组件",
                tag,
                ToolTurns([call]),
                work_id=team,
                extensions=(Maintenance(db), improvements.Review(db, team, tag)),
                on_action=lambda job, _: ledger.record_latest(db, job, 1, 1),
            )["records"][0]

        item = improvements.pending(db, "engmgr-1")["release"][0]
        assert not improvements._confirmed(db, "engmgr-1", item, "release-1")
        change = dict(
            name="Skill",
            base="release-1",
            definition=encode(dict(name="适用性核查", checks=["适用时段"])),
        )
        assert work("harness", "publish", ("publish_component", change))["ok"]
        assert not improvements._confirmed(db, "pleng-3", item, "release-2")
        assert work("release", "confirm", review("published", release="release-2"))["ok"]
        assert releases.release(db)["release"] == "release-2"
        assert db.execute("SELECT team,status FROM improvement_head").fetchone() == (
            "release",
            "published",
        )


def test_two_review_cycles_without_demand_do_not_assign_tasks_or_publish(tmp_path, monkeypatch):
    from test_continuous_resume import restored
    from test_meetings import Staff
    from morpheus.simulation.snapshot import open_snapshot
    from morpheus.simulation.storage import copy_db
    from scripts.audit_smoke import check_publications

    class Quiet(Staff):
        def usage(self):
            return {"test_double": True}

    model = Quiet()
    monkeypatch.setattr(normal, "CompanyModel", lambda _: model)
    monkeypatch.setattr(normal, "services", restored)
    origin, run = tmp_path / "origin", tmp_path / "run"
    company.create_company(origin, company.load_config(company.PRODUCT))
    normal.run(origin, run, days=6)
    report = normal.read_report(run)
    events = report["run"]["events"]
    assert sum(e["status"] == "held" for e in events) == 8
    assert sum(e["status"] == "wait" for e in events) == 96
    assert all("usage_catalog" not in x for x in model.frames if x["team"] != "harness")
    for frame in model.frames:
        if frame["team"] == "harness" and frame["stage"] == "prepare":
            assert [row["title"] for row in frame["usage_catalog"]] == [
                f"共享助手使用日报 · 第 {day} 工作日"
                for day in ([2, 1] if frame["day"] == 3 else [5, 4, 3])
            ]
            assert all(set(r) == {"title", "ref"} for r in frame["usage_catalog"])
    with (
        closing(open_snapshot(origin / "day0.sqlite3")) as base,
        closing(open_snapshot(run / "final.sqlite3")) as final,
        closing(copy_db(final)) as db,
    ):
        assert not db.execute("SELECT 1 FROM work_request").fetchone()
        assert releases.release(db)["release"] == "release-1"
        assert not db.execute("SELECT 1 FROM harness_improvement").fetchone()
        versions = list(
            db.execute(
                "SELECT p.day,m.id,m.revision,m.ref FROM material m JOIN business_publication p USING(ref) WHERE p.stream='product/usage' ORDER BY p.day"
            )
        )
        assert len({r[1] for r in versions}) == 1
        assert [(r[0], r[2]) for r in versions] == [(d, d - 1) for d in range(2, 7)]
        assert "无业务委托" in read_material(db, "pleng-3", versions[-1][3])
        with pytest.raises(PermissionError):
            read_material(db, "beng-6", versions[-1][3])

        def check():
            check_publications(db, base, 6, 2, events, ongoing_from=1, support_from=1)

        check()
        db.execute("INSERT INTO reader VALUES('beng-6',?)", (versions[-1][3],))
        with pytest.raises(ValueError, match="grants differ"):
            check()
