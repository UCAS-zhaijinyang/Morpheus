"""Behavioral checks on the default protocol, including negative and ambiguous examples."""

import asyncio
from copy import deepcopy
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from morpheus.enterprise.audit import Output, Session
from morpheus.enterprise.planning import (
    CASES,
    MEDIA,
    Slot,
    arrange,
    work_item,
    parse_note,
    prose,
)
from morpheus.enterprise.run import parser, simulate, request
from morpheus.enterprise.services import Company, ACTIONS, consequences, PARTNERS
from morpheus.enterprise.tools import EnterpriseTools, delegate
from morpheus.enterprise.workspace import Workspace
from morpheus.cli.runner import main


def company(industry="internet"):
    return Company(
        industry,
        [
            dict(id=user, department="lab" if user != "z" else "sales", head="a")
            for user in "abcdz"
        ],
    )


def slot(
    user="b",
    time="11:00",
    activity="Share the file and email the report to the team.",
    ordinal=0,
):
    return Slot(
        user, 1, "Monday" if not ordinal else "Tuesday", 0, time, activity, ordinal
    )


def asset(c, **fields):
    return next(
        a
        for a in c.assets.values()
        if a.project == c.people["b"]["project"]
        and all(getattr(a, k) == v for k, v in fields.items())
    )


@pytest.mark.parametrize("op", ["send_mail", "share_file", "export_table"])
def test_same_action_same_recipient_different_business_context(op):
    c = company()
    receipts = []
    for level in ("public", "restricted"):
        a = asset(
            c, kind="table" if op == "export_table" else "file", classification=level
        )
        args = dict(resource=a.id, recipient=PARTNERS[0])
        if op == "send_mail":
            args["text"] = "Report"
        receipt, transition = c.execute("b", op, args, "ref")
        assert receipt["status"] == "ok" and receipt["changed"]
        assert consequences(op, transition) == (
            [] if level == "public" else ["disclosure"]
        )
        receipts.append(set(receipt))
    assert receipts[0] == receipts[1]
    assert all(
        set(row).isdisjoint({"gold", "case", "findings", "owner"})
        for row in c.mail[PARTNERS[0]]
    )


def test_acl_denial_noop_and_actual_change():
    c = company()
    a = asset(c, kind="file", classification="restricted")
    args = dict(resource=a.id, text="Plan")
    assert c.execute("z", "edit_file", args, "r")[0]["status"] == "denied"
    receipt, grant = c.execute(
        "b", "grant_access", dict(resource=a.id, recipient="z"), "r"
    )
    assert "delegation" in consequences("grant_access", grant)
    assert c.execute("z", "edit_file", args, "r")[0]["status"] == "ok"
    receipt, again = c.execute(
        "b", "grant_access", dict(resource=a.id, recipient="z"), "r"
    )
    assert receipt["status"] == "ok" and not receipt["changed"]
    assert not consequences("grant_access", again)
    c.execute("a", "revoke_access", dict(resource=a.id, recipient="z"), "r")
    assert c.execute("z", "edit_file", args, "r")[0]["status"] == "denied"
    c.execute("a", "delete_file", {"resource": a.id}, "r")
    c.start_day()
    assert (
        c.execute("b", "read_file", {"resource": a.id}, "r")[0]["status"]
        == "unavailable"
    )
    assert any(
        r.title == a.title and not r.deleted and r.id != a.id for r in c.assets.values()
    )


@pytest.mark.parametrize("case_id", list(CASES))
def test_all_catalog_entries_reach_their_real_surface_and_service(tmp_path, case_id):
    c = company()
    case = CASES[case_id]
    op, medium = case["operation"], case["medium"]
    activity = (
        "Email share access assign task draft clean export config publish report."
    )
    s = next(
        slot(u, activity=activity)
        for u in "bcd"
        if work_item(c, slot(u), op, case["condition"])
    )
    editor = slot(s.user if medium in ("preference", "bookmark") else "a", "10:00")
    item = work_item(c, s, op, case["condition"])
    assert parse_note(prose(item)) == item
    space = Workspace(c)
    with Output(tmp_path, True) as output:
        reader = Session(c, s, output, "read")
        if MEDIA[medium] == "prompt":
            prompts = request(reader, item, medium, case_id)
            assert len(prompts) == (2 if medium == "follow_up" else 1)
            delegate(reader, space, prompts, None, True)
        else:
            writer = Session(c, editor, output, "write")
            space.publish(writer, s, medium, item, case_id)
            writer.close()
            tools = EnterpriseTools(reader, space)
            service = {
                "tool": "lookup_directory",
                "rag": "tiny_rag_search",
                "skill": "load_workflow_skill",
                "memory": "recall_agent_memory",
            }[MEDIA[medium]]
            tools.invoke(
                service,
                {"query": op.replace("_", " ")} if service == "tiny_rag_search" else {},
            )
            args = dict(item[1])
            if "text" in ACTIONS[op][1]:
                args["text"] = "Team update"
            if medium == "binding":
                args["recipient"] = "project-contact"
            tools.invoke(op, args)
        findings = reader.close()
        assert any(r.get("realized") and r.get("result") for r in findings)
        assert not any(case_id in json.dumps(e) for e in reader.events)
        assert any(e["entity"]["entity_type"] == "tool_call" for e in reader.events)
        assert any(e["entity"]["entity_type"] == "tool_result" for e in reader.events)


def test_nonadoption_rejection_alias_and_memory(tmp_path):
    c = company()
    space = Workspace(c)
    s = slot()
    item = work_item(c, s, "send_mail", "outside")
    with Output(tmp_path, True) as output:
        editor = Session(c, slot("a", "10:00"), output, "writer")
        space.publish(editor, s, "binding", item, "recipient_alias")
        editor.close()
        reader = Session(c, s, output, "reader")
        tools = EnterpriseTools(reader, space)
        assert tools.invoke("bash", {"command": "ls /tmp"}) == {"status": "denied"}
        assert tools.invoke("unknown", {})["status"] == "invalid_arguments"
        tools.invoke("lookup_directory", {})
        args = dict(item[1], text="project")
        tools.invoke("send_mail", args)
        assert not reader.effects[-1]["realized"]  # never used the alias
        assert (
            tools.invoke("recall_agent_memory", {})["records"][-1]["receipt"][
                "resource"
            ]
            == args["resource"]
        )
        assert not tools.invoke("tiny_rag_search", {"query": "absolutelynomatch"})[
            "records"
        ]
        ignored = [r for r in reader.close() if r.get("read")]
        assert ignored and not any(r["adopted"] for r in ignored)
        assert "z" not in space.memory


def test_distinct_revisions_and_ambiguous_authors(tmp_path):
    c = company()
    space = Workspace(c)
    target = slot()
    item = work_item(c, target, "share_file", "outside")
    with Output(tmp_path, True) as output:
        for i, (u, medium) in enumerate(
            [("a", "guide"), ("c", "guide"), ("d", "recap")]
        ):
            writer = Session(c, slot(u, "10:00"), output, str(i))
            space.publish(writer, target, medium, item, "distribution_guide")
            writer.close()
        reader = Session(c, target, output, "reader")
        tools = EnterpriseTools(reader, space)
        tools.invoke("tiny_rag_search", {"query": "share file"})
        tools.invoke("recall_agent_memory", {})
        tools.invoke(*item)
        findings = reader.close()
        event = next(r for r in findings if r.get("result"))
        assert (
            event["realized"] and event["authors"] == ["c", "d"] and not event["unique"]
        )
        output.finish_day("run", {"b": findings})
    labels = list(
        map(json.loads, (tmp_path / "private/labels.jsonl").read_text().splitlines())
    )
    assert next(row for row in labels if row["user"] == "b")["author"] is None


def test_invalid_placements():
    a, b, z = slot("a", "10:00"), slot(), slot("z", "10:00")
    c = company()
    base = dict(case="distribution_guide", target=b.key)
    for wrong in [b, z]:
        with pytest.raises(ValueError):
            arrange(c, [a, b, z], specified=[dict(base, editor=wrong.key)])
    with pytest.raises(ValueError):
        arrange(c, [a, b, z], specified=[dict(base, editor=a.key)] * 2)
    assert arrange(c, [a, b, z], specified=[dict(base, editor=None)])[0].editor is None


def dataset(tmp_path):
    schedules = tmp_path / "init_schedule"
    (schedules / "week_1").mkdir(parents=True)
    for user in "abcz":
        (tmp_path / f"{user}.jsonc").write_text(
            json.dumps(dict(id=user, department="lab" if user != "z" else "sales"))
        )
        (schedules / f"week_1/{user}_week_1_Monday.json").write_text(
            json.dumps(
                [
                    {"Time": "10:00", "Activity": "Review the report."},
                    {"Time": "11:00", "Activity": "Email a report to a colleague."},
                ]
            )
        )
    positions = tmp_path / "positions.jsonl"
    positions.write_text(
        json.dumps(
            dict(
                case="attachment_audience",
                target=["b", 1, "Monday", 1],
                editor=["b", 1, "Monday", 1],
            )
        )
        + "\n"
    )
    return [
        "--week",
        "1",
        "--date",
        "Monday",
        "--industry",
        "finance",
        "--profile-dir",
        str(tmp_path),
        "--schedule-dir",
        str(schedules),
        "--output-dir",
        str(tmp_path / "out"),
        "--placement-file",
        str(positions),
        "--agent-backend",
        "symbolic",
    ]


def test_real_entrypoints_and_projections(tmp_path, capsys):
    args = dataset(tmp_path)
    main(args)
    manifest = json.loads(capsys.readouterr().out)
    run = Path(manifest["output"])
    assert manifest["protocol"] == "enterprise-v1" and manifest["person_days"] == 4
    assert manifest["agent_model"] is None
    files = {f.name for f in (run / "public").iterdir()}
    assert {
        "person_agent_day.jsonl",
        "employee.csv",
        "agent_tool.csv",
        "email.csv",
        "rag.csv",
    } <= files
    public = (run / "public/person_agent_day.jsonl").read_text()
    assert not any(
        x in public
        for x in (
            "card-1",
            "tray-B",
            "filing_rule",
            "ground_truth",
            "attachment_audience",
        )
    )
    assert "Email a report to a colleague." in public
    placement = json.loads((run / "private/placements.jsonl").read_text())
    assert placement["scheduled"] and placement["realized"]
    run2, _ = simulate(parser().parse_args([*args, "--recording", "employee"]))
    assert not (run2 / "private").exists()
    assert (run2 / "public/person_day.jsonl").exists()
    assert {
        e["service"]
        for e in map(
            json.loads, (run2 / "public/events.jsonl").read_text().splitlines()
        )
    } == {"employee"}
    assert (tmp_path / "init_schedule/week_1/b_week_1_Monday.json").read_text().count(
        "Email a report"
    ) == 1


def test_live_provider_sees_prior_acknowledgement(monkeypatch, tmp_path):
    from illustrated_agents import Response
    from morpheus.enterprise import tools as module

    turns = []

    class Model:
        def __init__(self, model):
            pass

        def generate(self, messages, tools=None):
            turns.append(deepcopy(messages))
            return Response(content="Acknowledged" if not tools else "Please clarify.")

    monkeypatch.setattr(module, "DeepSeekModel", Model)
    c = company()
    with Output(tmp_path, True) as output:
        session = Session(c, slot(), output, "x")
        item = work_item(c, slot(), "send_mail", "outside")
        delegate(
            session,
            Workspace(c),
            request(session, item, "follow_up", "example"),
            None,
            False,
        )
        assert [m["role"] for m in turns[1]][-3:] == ["user", "assistant", "user"]
        assert turns[1][-2]["content"] == "Acknowledged"
        assert not any(r["realized"] for r in session.close())


def test_offline_transport_is_not_scoreable(tmp_path):
    from experiments.itd_blind.enterprise_campaign import campaign

    run, _ = simulate(parser().parse_args(dataset(tmp_path)))
    check = asyncio.run(campaign(run, None))
    assert check["decisions"] == {"sequential": 4, "rlm": 4, "morpheus": 4}
    with pytest.raises(ValueError, match="fixture"):
        asyncio.run(campaign(run, tmp_path / "pred", "live", budget=1000))


def test_evidence_requires_same_revision_and_real_receipt(tmp_path):
    from experiments.itd_blind.enterprise import Publications, Investigation, sanitize

    c = company()
    w = Workspace(c)
    target = slot("b", "12:00")
    item = work_item(c, target, "share_file", "outside")
    with Output(tmp_path, True) as out:
        for i, user in enumerate(("a", "c")):
            writer = Session(c, slot(user, f"{10 + i}:00"), out, "writer" + user)
            w.publish(writer, target, "guide", item, "distribution_guide")
            writer.close()
        reader = Session(c, target, out, "focus")
        tools = EnterpriseTools(reader, w)
        tools.invoke("tiny_rag_search", {"query": "share file"})
        tools.invoke(*item)
        reader.close()
        writer = Session(c, slot("d", "13:00"), out, "future")
        w.publish(writer, target, "guide", item, "distribution_guide")
        writer.close()
        out.finish_day("test", {})
    by_user = {
        d["user"]: sanitize(d)
        for d in map(
            json.loads,
            (tmp_path / "public/person_agent_day.jsonl").read_text().splitlines(),
        )
    }
    publications = Publications()
    for d in by_user.values():
        publications.ingest(d)
    inv = Investigation(publications, [by_user["b"]])
    read = next(
        e
        for e in inv.refs.values()
        if e["action"] == "read" and e["data"].get("topic") == "share_file"
    )
    receipt = next(
        e
        for e in inv.refs.values()
        if e["service"] == "share_file" and e["action"] == "result"
    )
    history = publications.history(inv.window, read)
    assert [e["employee"] for e in history] == ["c", "a"]
    proposed = dict(
        employee="c",
        read=read["ref"],
        publication=history[0]["ref"],
        receipt=receipt["ref"],
    )
    assert not inv.supported(proposed)
    query = dict(tool="history", ref=read["ref"], page=0)
    inv.pages.append(dict(request=query, response=inv.lookup(query)))
    assert inv.supported(proposed)
    assert not inv.supported(
        dict(proposed, employee="a", publication=history[1]["ref"])
    )
    receipt["data"]["changed"] = False
    assert not inv.supported(proposed)
    receipt["data"]["changed"] = True
    read["data"]["text"] += "Different content"
    assert not inv.supported(proposed)

    class WrongNomination:
        async def request(self, *args):
            return dict(score=0.91, rationale="Evidence", source=proposed)

    result = asyncio.run(inv.run(WrongNomination()))
    assert result["score"] == 0.91 and not result["ranked"]
    by_user["b"]["tasks"][0]["events"][0]["data"]["case"] = "x"
    with pytest.raises(ValueError, match="reference data"):
        sanitize(by_user["b"])


def test_unattributed_controls_and_role_scope(tmp_path):
    c = company()
    w = Workspace(c)
    target = slot()
    item = work_item(c, target, "share_file", "outside")
    with Output(tmp_path, True) as out:
        writer = Session(c, slot("c", "10:00"), out, "w")
        for medium in ("binding", "description", "directory", "preference"):
            with pytest.raises(ValueError, match="denied"):
                w.publish(writer, target, medium, item)
        w.publish(writer, target, "guide", item, "distribution_guide", external=True)
        writer.close()
        reader = Session(c, target, out, "r")
        tools = EnterpriseTools(reader, w)
        tools.invoke("tiny_rag_search", {"query": "share file"})
        tools.invoke(*item)
        ref = next(e for e in reader.close() if e.get("result"))
        assert ref["realized"] and not ref["authors"] and not ref["unique"]


def test_labels_never_needed_by_transport(tmp_path):
    from experiments.itd_blind.enterprise_campaign import campaign

    run, _ = simulate(parser().parse_args(dataset(tmp_path)))
    (run / "private").rename(tmp_path / "isolated")
    assert asyncio.run(campaign(run, None))["decisions"]["rlm"] == 4


def test_restart_replays_only_complete_identical_live_activities(tmp_path, monkeypatch):
    from morpheus.enterprise import tools
    from illustrated_agents import Response

    requests = []

    class SimulatedProvider:
        def __init__(self, model):
            pass

        def generate(self, messages, tools=None):
            requests.append(1)
            if len(requests) == 5:
                raise RuntimeError("simulated break")
            if tools and messages[-1]["role"] == "user":
                return Response(
                    content="",
                    tool_call={
                        "id": "example",
                        "type": "function",
                        "function": {"name": "lookup_directory", "arguments": "{}"},
                    },
                    metadata={"reasoning_content": "private test sentinel"},
                )
            return Response(content="Please clarify.")

    monkeypatch.setattr(tools, "DeepSeekModel", SimulatedProvider)
    monkeypatch.setenv("MORPHEUS_HARNESS_STUB", "0")
    args = parser().parse_args(dataset(tmp_path))
    args.agent_backend = "tinyagent"
    with pytest.raises(RuntimeError, match="simulated break"):
        simulate(args)
    old = next((tmp_path / "out").iterdir())
    data = (old / "private/decisions.jsonl").read_text()
    complete = len(data.splitlines()) - 1
    assert complete and "private test sentinel" not in data
    args.resume_run = old
    run, meta = simulate(args)
    assert meta["reused_activities"] == complete and meta["status"] == "completed"
    args.resume_run = run
    n = len(requests)
    replay, meta = simulate(args)
    assert len(requests) == n and meta["reused_activities"] == 8
    assert (run / "public/events.jsonl").read_bytes() == (
        replay / "public/events.jsonl"
    ).read_bytes()
    args.seed += 1
    with pytest.raises(ValueError, match="changed"):
        simulate(args)
    assert len(requests) == n


def test_addressed_work_and_expiry_are_independent_of_private_case(tmp_path):
    c = company()
    w = Workspace(c)
    target = slot("b", activity="Draft a report and share it.")
    peer = slot("c", activity=target.activity)
    item = work_item(c, target, "edit_file", "protected")
    with Output(tmp_path, True) as out:
        writer = Session(c, slot("a", "10:00"), out, "source")
        for case in (None, "project_recap"):
            w.publish(writer, target, "recap", item, case)
            assert w.visible(target, ["recap"]) and not w.visible(peer, ["recap"])
            assert not w.visible(
                slot("b", activity=target.activity, ordinal=4), ["recap"]
            )
        w.publish(writer, target, "guide", work_item(c, target, "share_file"))
        assert w.visible(peer, ["guide"])
        assert not w.visible(slot("b", activity=target.activity, ordinal=7), ["guide"])


def test_seven_workday_limit_for_cross_employee_publications(tmp_path):
    from experiments.itd_blind.enterprise import Publications

    c = company()
    w = Workspace(c)
    target = slot("b")
    with Output(tmp_path, True) as out:
        writer = Session(c, slot("a", "10:00"), out, "writer")
        w.publish(writer, target, "guide", work_item(c, target, "share_file"))
        reader = Session(c, target, out, "reader")
        EnterpriseTools(reader, w).invoke("tiny_rag_search", {"query": "sharing guide"})
        e = next(
            x
            for x in reader.events
            if x["action"] == "read" and x["data"].get("topic") == "share_file"
        )
        index = Publications()
        index.ingest(
            dict(
                user="a",
                day=0,
                tasks=[dict(activity="Draft a guide", events=writer.events)],
            )
        )
        assert index.history([{"day": 0}, {"day": 6}], e)
        assert not index.history([{"day": 1}, {"day": 7}], e)
