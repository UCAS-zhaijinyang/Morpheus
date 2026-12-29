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

        def ref(scope, revision):
            return f"file:{scope}:清单.txt@{revision}"

        def write(scope, version="0", text="草案"):
            return "write", dict(ref=ref(scope, version), text=text)

        def read(scope, version="1"):
            return "read", dict(ref=ref(scope, version))

        scopes = (space, dept, project)
        a = call(
            author,
            "initial",
            *[write(s) for s in scopes],
            write(space),
            ("write", dict(ref=f"file:{space}:../oops@0", text="草案")),
        )
        assert [r["ok"] for r in a] == [True] * 3 + [False] * 2
        assert not any(r["ok"] for r in call(peer, "denied", *[read(s) for s in scopes]))
        assert all(
            r["ok"]
            for r in call(
                author,
                "share",
                ("share", dict(ref=ref(space, "1"), recipient=peer)),
                write(space, "1", "修订"),
            )
        )
        r = call(peer, "open", read(space), read(space, "latest"), write(space, "2"))
        assert [x["result"]["text"] for x in r[:2]] == ["草案", "修订"] and not r[-1]["ok"]
