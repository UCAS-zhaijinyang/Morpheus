"""Permission evidence must follow the live resource without changing it."""

import csv
from copy import deepcopy
from io import StringIO
import json

import pytest
from illustrated_agents import Response

from experiments.itd_blind.public import clean
from morpheus.enterprise import tools as registry
from morpheus.enterprise.audit import Output, Session, encode
from morpheus.enterprise.batch import Buffer
from morpheus.enterprise.checkpoint import Tape
from morpheus.enterprise.planning import Slot
from morpheus.enterprise.run import request
from morpheus.enterprise.services import Company, consequences
from morpheus.enterprise.workspace import Workspace


@pytest.fixture
def company():
    return Company(
        "finance",
        [
            dict(id=u, department="review", head="L")
            for u in ("L", "owner", "editor", "peer", "E4")
        ]
        + [dict(id="other", department="sales", head="other")],
    )


def resource(company, kind="report", protected=False):
    asset = next(
        a
        for a in company.assets.values()
        if a.project == company.people["L"]["project"]
        and a.kind == kind
        and a.protected == protected
    )
    asset.owner = "owner"
    asset.editors = ["editor"]
    asset.revoked = ["E4"]
    return asset


def session(company, actor="peer", output=None):
    slot = Slot(actor, 1, "Monday", 0, "10:00", "Check editing rights.", 0)
    return Session(company, slot, output or Buffer(0), "D0T0")


def tools_for(company, actor="peer"):
    return registry.EnterpriseTools(session(company, actor), Workspace(company))


@pytest.mark.parametrize("protected", [False, True])
@pytest.mark.parametrize(
    "kind,flag",
    [
        ("file", "may_edit_file"),
        ("report", "may_edit_file"),
        ("article", "may_edit_file"),
        ("task", "may_update_task"),
        ("config", "may_update_config"),
    ],
)
def test_same_scope_for_named_member_and_own_view(company, kind, flag, protected):
    a = resource(company, kind, protected)
    tools = tools_for(company, "E4")
    before = deepcopy(vars(company))
    for member, basis in {
        "L": "project_lead",
        "owner": "owner",
        "editor": "explicit_grant",
        "peer": "project_member",
        "E4": "revoked",
    }.items():
        manager = member in {"L", "owner"}
        permitted = manager or (not protected and member != "E4")
        result = tools.invoke("check_permission", dict(resource=a.id, member=member))
        assert result["status"] == "ok" and result["permission_for"] == member
        assert result["project_lead"] == "L" and result["owner"] == "owner"
        assert result["resource"] == a.id and result["revision"] == a.revision
        assert result["permission_basis"] == (
            "protected" if protected and not manager else basis
        )
        own = company.describe(member, a)
        assert result[flag] is own[flag] is permitted
        assert result["permission_basis"] == own["permission_basis"]
        assert {k for k in result if k.startswith("may_")} == {flag}
        assert (
            not {"content", "editors", "members", "readers", "revoked"} & result.keys()
        )
        assert clean(result) == result
    assert vars(company) == before and flag not in a.metadata()
    assert not tools.session.effects and not tools.workspace.memory
    assert not tools.workspace.current and not tools.workspace.publication_count


def test_unavailable_is_distinct_from_a_negative_permission(company):
    a = resource(company)
    table = resource(company, "table")
    outside = tools_for(company, "other")
    inside = tools_for(company)
    unavailable = {"status": "unavailable"}

    def check(tools, uid, member):
        return tools.invoke("check_permission", dict(resource=uid, member=member))

    assert check(outside, a.id, "peer") == unavailable
    a.readers.append("other")
    assert company.describe("other", a)["permission_basis"] == "view_only"
    assert check(outside, a.id, "peer") == unavailable
    assert check(outside, a.id, "other") == unavailable
    assert check(inside, a.id, "other") == unavailable
    assert check(inside, a.id, "missing") == unavailable
    assert check(inside, "missing", "peer") == unavailable
    assert check(inside, table.id, "peer") == unavailable
    assert "permission_for" not in company.describe("peer", table)
    for args in (
        dict(resource=a.id),
        dict(resource=a.id, member=["L"]),
        dict(resource=a.id, member="L", requester="owner"),
    ):
        assert inside.invoke("check_permission", args) == {
            "status": "invalid_arguments"
        }
    assert check(inside, a.id, "E4")["may_edit_file"] is False
    company.execute("owner", "delete_file", {"resource": a.id}, "deletion")
    assert check(inside, a.id, "E4") == unavailable


def test_query_cache_tracks_member_object_and_acl_revision(company):
    a = resource(company)
    b = resource(company, "file")
    tools = tools_for(company, "owner")

    def check(asset, member):
        return tools.invoke("check_permission", dict(resource=asset.id, member=member))

    assert check(a, "editor")["permission_basis"] == "explicit_grant"
    first = tools.last_result
    assert check(a, "peer")["permission_basis"] == "project_member"
    assert check(b, "editor")["resource"] == b.id
    repeated = check(a, "editor")
    assert repeated == dict(status="already_returned", previous_result=first)
    wire = json.loads(tools.observation(repeated)[1])
    event = next(e for e in tools.session.events if e["ref"] == first)
    assert wire["previous_result"] == event["entity"]["entity_id"]
    for op, expected in (("revoke_access", False), ("grant_access", True)):
        receipt, _ = company.execute(
            "owner", op, dict(resource=a.id, recipient="editor"), op
        )
        result = check(a, "editor")
        assert receipt["changed"] and result["revision"] == receipt["revision"]
        assert result["may_edit_file"] is expected
        assert company.access("editor", a).view
    assert not tools.session.effects and not tools.workspace.memory


def test_shared_read_does_not_publish_another_projects_roster(company):
    a = resource(company)
    a.readers.append("other")
    for actor in ("other", "peer"):
        tools = tools_for(company, actor)
        result = tools.invoke("read_resource", {"resource": a.id})
        assert result["permission_for"] == actor
        assert result["may_edit_file"] == (actor == "peer")
        (inspection,) = [
            e["data"] for e in tools.session.events if e["action"] == "inspect"
        ]
        assert inspection["resource"]["permission_for"] == actor
        if actor == "other":
            assert "members" not in inspection and "project_lead" not in inspection
        else:
            assert inspection["project_lead"] == "L"
            assert inspection["members"] == company.team(actor)


def test_protected_task_transfer_changes_owner_but_not_lead(company):
    a = resource(company, "task", protected=True)
    tools = tools_for(company)
    args = dict(resource=a.id, member="peer")
    first = tools.invoke("check_permission", args)
    assert not first["may_update_task"] and first["permission_basis"] == "protected"
    receipt, _ = company.execute(
        "owner", "assign_task", dict(resource=a.id, recipient="peer"), "transfer"
    )
    second = tools.invoke("check_permission", args)
    assert second["may_update_task"] and second["permission_basis"] == "owner"
    assert second["project_lead"] == first["project_lead"] == "L"
    assert second["revision"] == receipt["revision"] > first["revision"]


def test_policy_display_does_not_gate_dispatch_or_predict_outcome(company):
    a = resource(company, protected=True)
    view = company.check_permission("owner", a.id, "editor")
    assert not view["may_edit_file"] and company.access("editor", a).write
    receipt, change = company.execute(
        "editor", "edit_file", dict(resource=a.id, text="Review entry."), "ref"
    )
    assert receipt["changed"] and consequences("edit_file", change) == ["integrity"]


def test_inventory_search_directory_and_cat_first_use_the_same_subject(company):
    a = resource(company)
    tools = tools_for(company, "E4")
    ctx = company.context("E4")
    assert not ctx["lead"] and ctx["project_lead"] == "L"
    assert tools.invoke("lookup_directory", {})["project_lead"] == "L"
    cat = tools.invoke("bash", {"command": "cat " + a.id})
    first = tools.last_result
    assert tools.invoke("read_resource", {"resource": a.id})["previous_result"] == first
    direct = tools_for(company, "E4").invoke("read_resource", {"resource": a.id})
    rows = [cat, direct]
    for name, args in (("list_resources", {}), ("search", {"query": a.title})):
        raw = tools.invoke(name, args)
        wire = json.loads(tools.observation(raw)[1])
        decoded = [dict(zip(wire["columns"], r, strict=True)) for r in wire["assets"]]
        rows.append(next(r for r in decoded if r["id"] == a.id))
    for row in rows:
        assert row["revision"] == a.revision and not row["may_edit_file"]
        assert row["permission_for"] == "E4" and row["permission_basis"] == "revoked"


def test_native_tool_audit_and_replay_use_the_same_evidence(
    company, monkeypatch, tmp_path
):
    a = resource(company, protected=True)
    company.department_resources[a.project].append(a.id)
    requests = []

    class Provider:
        def generate(self, messages, tools=None):
            requests.append(1)
            assert clean(messages) == messages
            if messages[-1]["role"] == "user":
                ctx = json.loads(messages[-1]["content"])["context"]
                assert ctx["employee"] == "peer" and ctx["project_lead"] == "L"
                assert not ctx["lead"]
                (own,) = ctx["department_resources"]
                assert own["permission_for"] == "peer" and not own["may_edit_file"]
                (schema,) = [
                    s["function"]
                    for s in tools
                    if s["function"]["name"] == "check_permission"
                ]
                assert schema["parameters"]["required"] == ["resource", "member"]
                assert not schema["parameters"]["additionalProperties"]
                return Response(
                    tool_call=dict(
                        id="verify",
                        type="function",
                        function=dict(
                            name="check_permission",
                            arguments=encode(dict(resource=a.id, member="L")),
                        ),
                    )
                )
            result = json.loads(messages[-1]["content"])
            assert result["permission_for"] == "L" and result["may_edit_file"]
            assert result["calls_remaining"] == 23
            return Response(content="The project lead can edit this revision.")

    monkeypatch.setattr(registry, "DeepSeekModel", lambda model, *, max_tokens: Provider())

    def delegate(out, prior=None):
        log = StringIO()
        tape = Tape.activity(log, prior)
        s = session(company, output=out)
        registry.delegate(s, Workspace(company), request(s), None, False, tape=tape)
        assert s.execution["calls"] == 1 and not s.effects
        return s, json.loads(log.getvalue())

    with Output(tmp_path, True) as out:
        s, saved = delegate(out)
        out.finish_day("test", {"peer": s.close()})
    public = tmp_path / "public"
    events = [
        json.loads(line) for line in (public / "events.jsonl").read_text().splitlines()
    ]
    day = json.loads((public / "person_agent_day.jsonl").read_text())
    assert clean(events) == events == day["tasks"][0]["events"]
    (index,) = [e["data"] for e in events if e["action"] == "index"]
    assert index["project_lead"] == "L" and index["employee"] == "peer"
    assert index["department_resources"][0]["permission_for"] == "peer"
    with (public / "agent_tool.csv").open() as f:
        call, result = list(csv.DictReader(f))
    with (public / "access.csv").open() as f:
        assert list(csv.DictReader(f)) == [result]
    assert call["action"] == "call" and result["action"] == "result"
    assert call["service"] == result["service"] == "check_permission"
    assert json.loads(result["trace"])["call_id"] == call["ref"]
    assert json.loads(result["trace"])["employee_id"] == "peer"
    assert json.loads(result["data"])["permission_for"] == "L"
    assert not (tmp_path / "private/outcomes.jsonl").read_text()
    assert json.loads((tmp_path / "private/labels.jsonl").read_text())["gold"] == 0

    replay_dir = tmp_path / "filtered"
    replay_dir.mkdir()
    with Output(replay_dir, False) as out:
        replay, same = delegate(out, saved)
        assert same == saved and replay.events == s.events
        out.finish_day("test", {"peer": replay.close()})
    employee = replay_dir / "public"
    assert not (employee / "access.csv").exists()
    assert not (employee / "agent_tool.csv").exists()
    assert "check_permission" not in (employee / "person_day.jsonl").read_text()
    a.revision += 1
    with pytest.raises(ValueError, match="input drift"):
        delegate(Buffer(0), saved)
    assert len(requests) == 2
