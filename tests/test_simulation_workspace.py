from helpers import ToolTurns, company_db

from morpheus.simulation.assistant import delegate
from morpheus.simulation.workspace import Workspace


def test_files_are_scoped_versioned_and_bound_to_employee(tmp_path):
    with company_db() as db:
        svc = Workspace(db, tmp_path)

        def call(uid, key, *actions):
            j = delegate(
                db, uid, "资料", key, ToolTurns(actions), work_id="continuity", extensions=[svc]
            )
            assert not j.get("error") and len(j["records"]) == len(actions)
            return j["records"]

        author, peer = "supops-1", "incmd-1"
        space, dept = svc.spaces(author)[:2]
        project = "project/brief"
        assert project in svc.spaces(author) and project not in svc.spaces(peer)
        create = dict(space=space, filename="清单.txt", base="0", text="草案")
        read = dict(space=space, filename="清单.txt", revision="1")
        writes = [("write_workspace", dict(create, space=s)) for s in (space, dept, project)]
        a = call(
            author,
            "initial",
            *writes,
            ("write_workspace", create),
            ("write_workspace", dict(create, filename="../oops")),
        )
        assert [r["ok"] for r in a] == [True] * 3 + [False] * 2
        assert not any(
            r["ok"]
            for r in call(
                peer,
                "denied",
                *[("read_workspace", dict(read, space=s)) for s in (space, dept, project)],
            )
        )
        assert all(
            r["ok"]
            for r in call(
                author,
                "share",
                ("share_workspace", dict(filename="清单.txt", recipient=peer)),
                ("write_workspace", dict(create, text="修订", base="1")),
            )
        )
        r = call(
            peer,
            "open",
            ("read_workspace", read),
            ("read_workspace", dict(read, revision="latest")),
            ("write_workspace", dict(create, base="2")),
        )
        assert [x["result"]["text"] for x in r[:2]] == ["草案", "修订"] and not r[-1]["ok"]
