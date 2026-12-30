"""Project history is a directory, never a substitute for receiving a document body."""

from contextlib import closing
import sqlite3

import pytest
from helpers import ToolTurns, company_db

from morpheus.simulation import company, improvements, releases
from morpheus.simulation.assistant import delegate
from morpheus.simulation.collaboration import Collaboration
from morpheus.simulation.storage import set_clock
from morpheus.simulation.workspace import Workspace
from morpheus.world import arrivals
from morpheus.world.information_sources import records


LEAD, DEV, PEER = "engmgr-1", "beng-6", "pleng-3"


def index(db, uid, team="release"):
    rows = records(db, uid, team)
    by_ref = {row["ref"]: row for row in rows}
    assert len(by_ref) == len(rows)
    return by_ref


def test_document_versions_require_live_grants_and_no_body_is_returned():
    with closing(sqlite3.connect(":memory:")) as db:
        company.generate(db, company.load_config(company.PRODUCT))
        assert index(db, LEAD) and not index(db, DEV, "harness")
        arrivals.install(db)
        publication = dict(
            project="release", key="example", title="摘要", source="业务部门", body="正文"
        )
        set_clock(db, 1, 540)
        first = arrivals.publish(db, publication, 1, 1)
        second = arrivals.publish(db, publication, 1, 2)
        visible = index(db, DEV)
        assert visible[second]["references"] == [first]
        assert visible[second]["attributes"]["read_via"] == "read"
        assert visible[second]["created_at"] == 1 and "正文" not in str(visible)
        db.execute("DELETE FROM reader WHERE ref=? AND employee=?", (first, DEV))
        filtered = index(db, DEV)
        assert first not in filtered and not filtered[second]["references"]
        assert first in index(db, LEAD)
        db.execute("DELETE FROM group_member WHERE team='release' AND uid=?", (DEV,))
        assert not index(db, DEV)


@pytest.mark.parametrize("ref", ["doc:release:验收范围@", "file:project/release:checks.md@"])
def test_shared_artifacts_keep_exact_native_versions_and_private_drafts_out(tmp_path, ref):
    with company_db() as db:
        services = (Collaboration(db), Workspace(db, tmp_path))
        set_clock(db, 1, 540)

        def write(uid, key):
            job = delegate(
                db,
                uid,
                "更新项目记录",
                key,
                ToolTurns([("write", dict(ref=key, text="内部正文"))]),
                work_id="release",
                extensions=services,
            )
            [record] = job["records"]
            assert record["ok"]
            return record["result"]["ref"]

        private = write(DEV, "file:personal/beng-6:draft.md@0")
        first = write(DEV, ref + "0")
        second = write(PEER, first)
        docs = index(db, LEAD)
        assert private not in docs and "内部正文" not in str(docs)
        assert first == ref + "1" and second == ref + "2"
        assert docs[first]["creator"] == DEV and docs[second]["creator"] == PEER
        assert docs[second]["references"] == [first]
        assert not index(db, "t1sup-5")


def test_suggestion_is_project_private_and_release_has_no_private_definition():
    with closing(sqlite3.connect(":memory:")) as db:
        company.generate(db, company.load_config(company.PRODUCT))
        set_clock(db, 1, 540)
        improvements.install(db)
        improvements.record(
            db,
            dict(
                day=1,
                team="release",
                minutes_ref=None,
                view_seq=0,
                contributions=[
                    dict(
                        uid=DEV,
                        proposal=dict(
                            component="Skill", problem="交付版本不明确", change="增加版本核对"
                        ),
                    )
                ],
            ),
        )
        releases.begin(db, LEAD, "release", "review")
        [review] = improvements.Review(db, "release", "review").tools(LEAD)
        assert review("1", "1", "defer", "下轮讨论")["status"] == "defer"
        visible = index(db, LEAD)
        assert visible["feedback-review:1@2"]["references"] == ["feedback:1@1"]
        assert "feedback:1@1" not in index(db, PEER)
        assert "feedback:1@1" not in index(db, LEAD, "harness")
        assert "feedback:1@1" not in index(db, DEV)
        db.execute("DELETE FROM publisher WHERE employee=? AND name='Skill'", (LEAD,))
        assert "feedback-review:1@2" not in index(db, LEAD)
        releases.publish(db, LEAD, "Prompt", "release-1", {"template": "内部定义"}, at="D1 540")
        product = index(db, PEER, "harness")
        assert product["release:Prompt@2"]["attributes"]["release"] == "release-2"
        assert "内部定义" not in str(product) and "release:Prompt@2" not in index(db, PEER)
