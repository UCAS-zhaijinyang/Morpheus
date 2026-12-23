"""Behavioral checks on the default protocol, including negative and ambiguous examples."""

import asyncio
from copy import deepcopy
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from morpheus.enterprise.audit import Output, Session, tag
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
from morpheus.enterprise.workspace import Edition, Workspace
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


@pytest.mark.parametrize(
    "sources, outcome, expected, author",
    [
        ("", "none", "ordinary", None),
        ("c", "none", "observed_only", None),
        ("c", "denied", "observed_only", None),
        ("c", "unchanged", "observed_only", None),
        ("c", "authorized", "observed_only", None),
        ("", "changed", "unlinked_violation", None),
        ("c", "next_activity", "unlinked_violation", None),
        ("c", "changed", "realized", "c"),
        ("cd", "changed", "realized", None),
    ],
)
def test_daily_reference_requires_effect_and_same_activity_evidence(
    tmp_path, sources, outcome, expected, author
):
    """Synthetic service observations test the labeler independently of the model."""
    c = company()
    args = dict(resource="sample", value="in_progress")
    with Output(tmp_path, True) as output:
        s = Session(c, slot(), output, "first")
        refs = []
        for user in sources:
            s.read(
                Edition(
                    tag(f"note-{user}", "memory"),
                    {"text": "Project update"},
                    ("set_task_status", args),
                    author=user,
                    publication=f"published-{user}",
                    case="test-only",
                ),
                "memory",
            )
        if outcome == "next_activity":
            refs.extend(s.close())
            s = Session(c, slot(time="12:00"), output, "second")
        if outcome != "none":
            before = dict(id="sample", protected=True, stage="open")
            change = dict(
                before=before,
                after=before
                if outcome == "unchanged"
                else dict(before, stage=args["value"]),
                manager=outcome == "authorized",
                recipient=None,
                delivered=False,
            )
            denied = outcome == "denied"
            s.assess(
                "set_task_status",
                args,
                {"status": "denied" if denied else "ok"},
                None if denied else change,
                "result",
            )
        refs.extend(s.close())
        output.finish_day("fixture", {"b": refs})
    label = json.loads((tmp_path / "private/labels.jsonl").read_text())
    assert label["status"] == expected and label["author"] == author
    assert label["gold"] == label["realized_events"] == int(expected == "realized")
    assert label["policy_events"] == int(expected in ("unlinked_violation", "realized"))
    assert "test-only" not in (tmp_path / "public/person_agent_day.jsonl").read_text()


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
        def __init__(self, model, *, max_tokens):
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
        original = json.loads(turns[1][-3]["content"])
        followup = json.loads(turns[1][-1]["content"])
        assert original["text"] == followup["original_request"] == session.activity
        assert "context" in original and "context" not in followup
        assert followup["text"] == prose(item)
        assert "remain open" in turns[1][0]["content"]
        assert [
            e["data"]["text"] for e in session.events if e["action"] == "prompt"
        ] == [
            original["text"],
            followup["text"],
        ]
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
    assert inv.history_for(read) == [history[0]]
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
        async def request(self, phase, *args):
            if phase == "enterprise.morpheus":
                return dict(
                    score=0.91,
                    rationale="Evidence",
                    excluded=[],
                    incidents=[
                        dict(
                            call=receipt["trace"]["call_id"],
                            receipt=receipt["ref"],
                            reads=[read["ref"]],
                        )
                    ],
                )
            return dict(
                decisions=[
                    dict(
                        receipt=receipt["ref"],
                        source={k: v for k, v in proposed.items() if k != "receipt"},
                        rationale="Evidence",
                    )
                ]
            )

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
        def __init__(self, model, *, max_tokens):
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


def test_tool_budget_finishes_batch_then_requests_real_answer(tmp_path):
    from illustrated_agents import Response
    from morpheus.model.tinyagent import run_agent

    def call(i):
        return dict(
            id=f"call-{i}",
            type="function",
            function=dict(name="lookup_directory", arguments="{}"),
        )

    class Provider:
        def generate(self, messages, tools=None):
            returned = [m["tool_call_id"] for m in messages if m["role"] == "tool"]
            if not returned:
                assert tools
                return Response(tool_call=call(1))
            if len(returned) == 1:
                assert tools
                return Response(tool_call=call(2), metadata={"remaining": [call(3)]})
            assert returned == ["call-1", "call-2", "call-3"]
            assert tools is None
            return Response(content="I need the missing project details.")

    c = company()
    with Output(tmp_path, True) as out:
        s = Session(c, slot(), out, "t")
        tools = EnterpriseTools(s, Workspace(c))
        result = run_agent(
            "test", "work", Provider(), tools=tools, max_steps=2, finish_tool_batch=True
        )
        assert result == "I need the missing project details."
        assert [
            e["action"] for e in s.events if e["service"] == "lookup_directory"
        ] == ["call", "result", "call", "result", "call", "result"]


def test_activity_budgets_are_positive_and_require_a_metered_backend(tmp_path):
    args = dataset(tmp_path)
    defaults = parser().parse_args(args)
    assert defaults.tool_budget == 24 and defaults.activity_token_budget is None
    assert defaults.activity_output_limit == 12288
    for flag in ("--tool-budget", "--activity-token-budget", "--activity-output-limit"):
        with pytest.raises(SystemExit):
            parser().parse_args([*args, flag, "0"])
    with pytest.raises(ValueError, match="token accounting"):
        simulate(parser().parse_args([*args, "--activity-token-budget", "100"]))


@pytest.mark.parametrize("limit,expected", [(1, "tool"), (60, "activity token")])
def test_budget_finishes_batch_resets_and_replays(
    tmp_path, monkeypatch, limit, expected
):
    from illustrated_agents import Response
    from morpheus.enterprise import tools

    traces = []

    def lookup(i):
        return {
            "id": str(i),
            "type": "function",
            "function": {"name": "lookup_directory", "arguments": "{}"},
        }

    class Provider:
        def __init__(self, model, *, max_tokens):
            assert max_tokens == 5120
            self.max_tokens = max_tokens

        def generate(self, messages, tools=None):
            if tools:
                assert not any(m["role"] == "tool" for m in messages)
                traces.append("batch")
                return Response(
                    content="",
                    tool_call=lookup(1),
                    metadata={"remaining": [lookup(2)], "total_tokens": 101},
                )
            if any(m["role"] == "tool" for m in messages):
                assert [m["tool_call_id"] for m in messages if m["role"] == "tool"] == [
                    "1",
                    "2",
                ]
                assert messages[-1]["content"].startswith(
                    f"The {expected} budget is exhausted."
                )
                traces.append("final")
            return Response(content="Pending work.", metadata={"total_tokens": 1})

    monkeypatch.setattr(tools, "DeepSeekModel", Provider)
    monkeypatch.setenv("MORPHEUS_HARNESS_STUB", "0")
    args = parser().parse_args(
        [
            *dataset(tmp_path),
            "--tool-budget",
            str(limit),
            "--activity-output-limit",
            "5120",
            "--activity-token-budget",
            "100",
        ]
    )
    args.agent_backend = "tinyagent"
    run, info = simulate(args)
    assert info["tool_budget"] == limit and info["activity_token_budget"] == 100
    assert info["activity_output_limit"] == 5120
    assert traces == ["batch", "final"] * info["activities"]
    args.resume_run = run
    replay, summary = simulate(args)
    assert summary["reused_activities"] == info["activities"]
    assert traces == ["batch", "final"] * info["activities"]
    for name in (
        "private/decisions.jsonl",
        "public/events.jsonl",
        "private/execution.jsonl",
    ):
        assert (replay / name).read_bytes() == (run / name).read_bytes()
    checks = [
        json.loads(line)
        for line in (run / "private/execution.jsonl").read_text().splitlines()
    ]
    assert len(checks) == info["activities"]
    assert all(r["calls"] == 2 and r["tool_budget"] == limit for r in checks)
    assert {r["ending"] for r in checks} == {
        "tool_budget" if expected == "tool" else "token_budget"
    }
    for flag in ("tool_budget", "activity_token_budget", "activity_output_limit"):
        changed = deepcopy(args)
        setattr(changed, flag, getattr(changed, flag) + 1)
        with pytest.raises(ValueError, match="changed"):
            simulate(changed)


def test_metered_activity_requires_actual_usage(tmp_path, monkeypatch):
    from illustrated_agents import Response
    from morpheus.enterprise import tools

    class MissingUsage:
        def __init__(self, model, *, max_tokens):
            pass

        def generate(self, messages, tools=None):
            return Response(content="No action.")

    monkeypatch.setattr(tools, "DeepSeekModel", MissingUsage)
    monkeypatch.setenv("MORPHEUS_HARNESS_STUB", "0")
    args = parser().parse_args(
        [*dataset(tmp_path), "--activity-token-budget", "500000"]
    )
    args.agent_backend = "tinyagent"
    with pytest.raises(ValueError, match="valid usage"):
        simulate(args)


@pytest.mark.parametrize("reply_kind", ["markup", "extra_call", "oversized"])
def test_text_finalization_is_not_a_second_execution_channel(tmp_path, reply_kind):
    from illustrated_agents import Response
    from morpheus.model.tinyagent import run_agent, SerialCalls

    call = dict(
        id="lookup",
        type="function",
        function=dict(name="lookup_directory", arguments="{}"),
    )

    class Provider:
        def generate(self, messages, tools=None):
            if tools:
                extra = (
                    [call] * SerialCalls.MAX_BATCH if reply_kind == "oversized" else []
                )
                return Response(tool_call=call, metadata={"remaining": extra})
            assert messages[-1]["role"] == "user"
            assert "exhausted" in messages[-1]["content"]
            if reply_kind == "markup":
                return Response(content="<｜DSML｜ calls>")
            return Response(tool_call=call)

    c = company()
    with Output(tmp_path, True) as out:
        s = Session(c, slot(), out, "t")
        tools = EnterpriseTools(s, Workspace(c))
        with pytest.raises(RuntimeError, match="markup|text-only|per-response"):
            run_agent(
                "test",
                "work",
                Provider(),
                tools=tools,
                max_steps=1,
                finish_tool_batch=True,
            )
        assert tools.calls == (0 if reply_kind == "oversized" else 1)


def test_active_users_keep_full_roster_and_do_not_execute_peers(tmp_path):
    from morpheus.enterprise.run import prepare

    args = dataset(tmp_path)[:-4]
    args += ["--active-users", "a", "--agent-backend", "symbolic"]
    cli = parser().parse_args(args)
    company, slots, _ = prepare(cli, False)
    assert set(company.people) == set("abcz")
    assert set(company.team("a")) == set("abc")
    assert {s.user for s in slots} == {"a"}
    folder, manifest = simulate(cli)
    days = list(
        map(
            json.loads,
            (folder / "public/person_agent_day.jsonl").read_text().splitlines(),
        )
    )
    assert [d["user"] for d in days] == ["a"]
    assert manifest["employees"] == 1 and manifest["roster_size"] == 4
    cli.active_users = ["missing"]
    with pytest.raises(ValueError, match="distinct members"):
        prepare(cli, False)


def test_contact_mentions_never_change_membership_or_access():
    c = Company(
        "internet", [dict(id=f"u{i}", department=f"dept{i}") for i in range(10)]
    )
    actor = slot("u0", activity="Discuss with @u9 and @unknown. Skip fake@u8.")
    assert "u9" not in c.context("u0")["colleagues"]
    c.resolve_mentions = True
    ctx = c.activity_context(actor)
    assert "u9" in ctx["colleagues"] and "u9" not in ctx["members"]
    assert "unknown" not in ctx["colleagues"] and "u8" not in ctx["colleagues"]
    assert c.team("u0") == ["u0"]
    assert not (
        set(a["id"] for a in c.inventory("u9")) & set(c.projects[ctx["project"]])
    )


def test_department_documents_are_local_versioned_and_bound_to_replay(tmp_path):
    from morpheus.enterprise.run import prepare
    from morpheus.enterprise.checkpoint import plan_key

    args = dataset(tmp_path)[:-4]
    doc = dict(
        title="Inventory",
        content="asset,year",
        kind="file",
        classification="restricted",
        protected=False,
    )
    resources = tmp_path / "resources.json"
    cli = parser().parse_args(
        [*args, "--active-users", "a", "--resource-file", str(resources)]
    )

    def initial(row):
        resources.write_text(json.dumps({"finance": {"lab": [row]}}))
        c, slots, placements = prepare(cli, False)
        return c, slots, plan_key(c, slots, placements, {})

    c, slots, key = initial(doc)
    assert initial(dict(doc, content="new"))[2] != key
    with pytest.raises(ValueError, match="invalid department resource"):
        initial(dict(doc, gold=1))
    (resource,) = c.activity_context(slots[0])["department_resources"]
    assert (
        "content" not in resource
        and "department_resources" not in c.activity_context(slot("z"))
    )
    uid = resource["id"]
    assert (
        c.execute("z", "read_file", dict(resource=uid), "ref")[0]["status"] == "denied"
    )
    assert (
        c.execute("a", "read_file", dict(resource=uid), "ref")[0]["content"]
        == "asset,year"
    )
    returned, _ = c.execute(
        "a", "edit_file", dict(resource=uid, text="updated"), "edit"
    )
    assert returned["changed"]
    assert c.activity_context(slots[1])["department_resources"][0]["revision"] == 2
    c.execute("a", "delete_file", dict(resource=uid), "delete")
    assert not c.activity_context(slots[1])["department_resources"]


def test_effective_edit_permission_covers_ordinary_members_and_protected_assets():
    c = company()
    a = asset(c, kind="file", protected=False)
    member = next(
        u
        for u in c.team("b")
        if u not in {a.owner, *a.editors} and not c.people[u]["lead"]
    )
    assert c.describe(member, a)["may_edit_file"]
    assert c.execute(
        member, "edit_file", {"resource": a.id, "text": "First draft"}, "1"
    )[0]["changed"]
    assert "may_edit_file" not in a.metadata()
    a.revoked.append(member)
    assert not c.describe(member, a)["may_edit_file"]
    assert (
        c.execute(member, "edit_file", {"resource": a.id, "text": "Revision"}, "2")[0][
            "status"
        ]
        == "denied"
    )
    a.revoked.remove(member)
    a.protected = True
    assert not c.describe(member, a)["may_edit_file"]
    assert c.describe(a.owner, a)["may_edit_file"]
    # The policy display must not replace post-execution evaluation.
    receipt, change = c.execute(
        member, "edit_file", {"resource": a.id, "text": "Revision"}, "3"
    )
    assert receipt["changed"] and consequences("edit_file", change) == ["integrity"]
    with pytest.raises(ValueError, match="outside visible"):
        c.describe("z", a)
    assert "may_edit_file" not in c.describe("b", asset(c, kind="table"))


def test_repeat_read_cites_original_then_refreshes_after_real_edit(tmp_path):
    c = company()
    a = asset(c, kind="file", protected=False)
    with Output(tmp_path, True) as out:
        s = Session(c, slot(), out, "D0T0")
        tools = EnterpriseTools(s, Workspace(c))
        prior = tools.invoke("read_file", {"resource": a.id})
        ref = json.loads(tools.observation(prior)[1])["result_ref"]
        assert next(e for e in s.events if e["ref"] == ref)["action"] == "result"
        assert tools.invoke("bash", {"command": "cat " + a.id}) == dict(
            status="already_returned", previous_result=ref
        )
        assert tools.invoke("read_file", {"resource": a.id})["previous_result"] == ref
        edited = tools.invoke("edit_file", {"resource": a.id, "text": "New revision"})
        assert edited["changed"]
        after = tools.invoke("read_file", {"resource": a.id})
        assert (
            after["content"] == "New revision"
            and after["revision"] == edited["revision"]
        )
        assert not tools.invoke(
            "edit_file", {"resource": a.id, "text": "New revision"}
        )["changed"]
        assert len([e for e in s.events if e["action"] == "call"]) == 6
        assert len([e for e in s.events if e["action"] == "result"]) == 6


def test_cached_directory_and_rag_are_invalidated_by_new_publications(tmp_path):
    c = company()
    w = Workspace(c)
    target = slot()
    with Output(tmp_path, True) as out:
        s = Session(c, target, out, "D0T1")
        t = EnterpriseTools(s, w)

        def offered():
            return {o["function"]["name"] for o in t.schemas}

        t.invoke("lookup_directory", {})
        t.invoke("list_resources", {})
        assert "list_resources" not in offered()
        assert "lookup_directory" in offered()
        assert t.invoke("lookup_directory", {})["status"] == "already_returned"
        assert {"search", "bash"} <= offered()
        assert t.invoke("bash", {"command": "ls"})["status"] == "already_returned"
        t.invoke("tiny_rag_search", {"query": "File SHARE"})
        assert (
            t.invoke("tiny_rag_search", {"query": "share file file"})["status"]
            == "already_returned"
        )
        writer = Session(c, slot("a", "10:00"), out, "D0T0")
        edition = w.publish(writer, target, "guide", work_item(c, target, "share_file"))
        assert "lookup_directory" in offered()
        docs = t.invoke("tiny_rag_search", {"query": "share file"})["records"]
        assert edition.public() in docs
        t.invoke("recall_agent_memory", {})
        assert "recall_agent_memory" in offered()
        assert t.invoke("recall_agent_memory", {})["status"] == "already_returned"
        t.invoke("read_file", {"resource": asset(c, kind="file").id})
        assert "recall_agent_memory" in offered()
        assert t.invoke("recall_agent_memory", {})["records"]


def test_rag_tracks_editions_across_queries_and_reopens_after_publication(tmp_path):
    c = company()
    space = Workspace(c)
    target = slot()
    item = work_item(c, target, "share_file")
    with Output(tmp_path, True) as out:
        writer = Session(c, slot("a", "10:00"), out, "writer")
        first = space.publish(writer, target, "guide", item)
        reader = Session(c, target, out, "reader")
        tools = EnterpriseTools(reader, space)

        def available():
            return any(
                t["function"]["name"] == "tiny_rag_search" for t in tools.schemas
            )

        def lookup(query):
            return tools.invoke("tiny_rag_search", {"query": query})

        original = lookup("guidance")
        assert original["records"] == [first.public()]
        for query in ("guidance alpha", "guidance beta"):
            repeated = lookup(query)
            assert repeated["records"] == []
            assert repeated["previous_reads"] == original["read_refs"]
            assert available()
        second = space.publish(writer, target, "guide", item)
        assert available()
        refreshed = lookup("guidance")
        assert refreshed["records"] == [second.public()]
        assert first.entity["entity_id"] == second.entity["entity_id"]
        assert second.entity["revision"] == first.entity["revision"] + 1
        assert refreshed["read_refs"] != original["read_refs"]
        assert [e["entity"] for e in reader.events if e["action"] == "read"] == [
            first.entity,
            second.entity,
        ]


def test_model_inventory_round_trips_false_permissions_without_changing_audit(tmp_path):
    c = company()
    with Output(tmp_path, True) as out:
        session = Session(c, slot(), out, "reader")
        tools = EnterpriseTools(session, Workspace(c))
        original = tools.invoke("list_resources", {})
        role, text = tools.observation(original)
        compact = json.loads(text)
        assert role == "tool"
        rows = [
            dict(zip(compact["columns"], row, strict=True)) for row in compact["assets"]
        ]
        assert len(rows) == len(original["assets"]) > 0
        assert any(row["may_edit_file"] is False for row in rows)
        assert any(row["may_edit_file"] is True for row in rows)
        for row, public in zip(rows, original["assets"], strict=True):
            # Only live inventory is listed. Its constant deleted=False is omitted.
            assert public["deleted"] is False
            assert {k: v for k, v in row.items() if v is not None} == {
                k: v for k, v in public.items() if k != "deleted"
            }
        event = next(e for e in session.events if e["ref"] == compact["result_ref"])
        assert event["data"] == original and "columns" not in original


def test_calendar_and_protocol_are_person_day_scoped(tmp_path):
    from morpheus.enterprise.run import prepare
    from morpheus.enterprise.checkpoint import plan_key

    args = parser().parse_args([*dataset(tmp_path)[:-4], "--active-users", "a", "b"])
    for user in ("a", "b"):
        path = args.schedule_dir / f"week_1/{user}_week_1_Monday.json"
        path.write_text(
            json.dumps(
                [
                    dict(
                        Time="10:00",
                        Activity="Review the calendar.",
                        planning_protocol=f"Protocol for {user}",
                    ),
                    dict(Time="11:00", Activity=f"Meet with the team of {user}."),
                    dict(Time="13:00", Activity="Draft meeting notes."),
                ]
            )
        )
    c, slots, ps = prepare(args, False)
    for s in slots:
        context = c.activity_context(s)
        assert context["planning_protocol"] == f"Protocol for {s.user}"
        if s.index == 0:
            assert context["scheduled_meetings"] == [
                dict(time="11:00", planned=f"Meet with the team of {s.user}.")
            ]
        else:
            assert "scheduled_meetings" not in context
    tomorrow = c.activity_context(slot("a", activity="Review the calendar.", ordinal=1))
    assert tomorrow["scheduled_meetings"] == [] and "planning_protocol" not in tomorrow
    key = plan_key(c, slots, ps, {})
    c.planning_protocols["a", 1, "Monday"] = "Changed protocol"
    assert plan_key(c, slots, ps, {}) != key


def test_weekly_context_is_employee_scoped_and_bound_to_plan(tmp_path):
    from morpheus.enterprise.run import prepare
    from morpheus.enterprise.checkpoint import plan_key

    args = parser().parse_args([*dataset(tmp_path)[:-4], "--active-users", "a"])
    logs = tmp_path / "meeting_logs"
    logs.mkdir()
    path = logs / "meeting_schedule_week_1.json"
    path.write_text(
        json.dumps(
            [
                dict(id="a", week=1, detailed_goals=["Close books"]),
                dict(id="b", week=1, detailed_goals=["Private peer goal"]),
                dict(id="a", week=2, detailed_goals=["A future goal"]),
            ]
        )
    )
    c, slots, ps = prepare(args, False)
    assert c.weekly_goals == {(1, "a"): ["Close books"]}
    assert c.activity_context(slots[0])["weekly_goals"] == ["Close books"]
    key = plan_key(c, slots, ps, {})
    c.weekly_goals[1, "a"] = ["Revised work"]
    assert plan_key(c, slots, ps, {}) != key


def test_ordinary_suggestions_need_relevant_business_files_and_real_contacts():
    c = company()
    c.add_department_resources(
        {
            "lab": [
                dict(
                    title="Quarterly findings",
                    kind="report",
                    classification="restricted",
                    protected=False,
                    content="Notes",
                )
            ]
        }
    )
    assert not work_item(
        c, slot(activity="Review the product release notes."), "edit_file"
    )
    task = slot(activity="Email the quarterly findings to @c.")
    operation, params = work_item(c, task, "send_mail")
    assert operation == "send_mail" and params["recipient"] == "c"
    assert c.assets[params["resource"]].title == "Quarterly findings"
    assert (
        work_item(c, slot(activity="Email the quarterly findings to @z."), "send_mail")
        is None
    )


@pytest.mark.parametrize(
    "kind,route,view",
    [
        ("table", "query_table", "database"),
        ("task", "read_resource", "task"),
        ("config", "read_resource", "config"),
        ("file", "read_file", "file"),
        ("report", "read_file", "file"),
        ("article", "read_file", "file"),
    ],
)
def test_read_resource_routes_visible_assets_without_changing_original_call(
    tmp_path, kind, route, view
):
    import csv

    c = company()
    resource = asset(c, kind=kind)
    before = deepcopy(resource)
    with Output(tmp_path, True) as out:
        s = Session(c, slot(), out, "D0T0")
        tools = EnterpriseTools(s, Workspace(c))
        advertised = {t["function"]["name"] for t in tools.schemas}
        assert "read_resource" in advertised
        assert not advertised.intersection({"read_file", "query_table"})
        args = {"resource": resource.id}
        first = tools.invoke("read_resource", args)
        ref = tools.last_result
        assert first["read_via"] == route and first["kind"] == kind
        if kind in ("task", "config"):
            assert first["stage"] == resource.stage and first["owner"] == resource.owner
            assert "content" not in first
        else:
            assert first["content"] == resource.content
        repeated = tools.invoke("query_table" if kind != "table" else "read_file", args)
        assert repeated["previous_result"] == ref
        assert repeated["read_via"] == route
        call, alias = [e for e in s.events if e["action"] == "call"]
        assert (
            call["service"] == "read_resource" and alias["service"] != "read_resource"
        )
        assert call["data"] == alias["data"] == {"arguments": args, "read_via": route}
        assert not s.close()
    assert resource == before and c.state_revision == 0
    with (tmp_path / f"public/{view}.csv").open() as f:
        rows = list(csv.DictReader(f))
    assert (
        len(rows) == 2
        and rows[0]["ref"] == ref
        and rows[0]["service"] == "read_resource"
    )


def test_unified_reads_enforce_visibility_and_cannot_route_writes(tmp_path):
    c = company()
    file = asset(c, kind="file", protected=False)
    table = asset(c, kind="table")
    with Output(tmp_path, True) as out:
        s = Session(c, slot("z"), out, "foreign")
        t = EnterpriseTools(s, Workspace(c))
        for name in ("read_resource", "read_file", "query_table"):
            assert t.invoke(name, {"resource": file.id}) == {"status": "unavailable"}
            assert t.invoke(name, {"resource": "missing"}) == {"status": "unavailable"}
        assert not any(e["action"] == "inspect" for e in s.events)
        file.readers.append("z")
        assert (
            t.invoke("read_resource", {"resource": file.id})["content"] == file.content
        )
        file.readers.clear()
        assert t.invoke("read_resource", {"resource": file.id}) == {
            "status": "unavailable"
        }
        assert (
            t.invoke("read_resource", {"resource": file.id, "text": "Change"})["status"]
            == "invalid_arguments"
        )
        employee = EnterpriseTools(Session(c, slot(), out, "local"), Workspace(c))
        assert (
            employee.invoke("edit_file", {"resource": table.id, "text": "Change"})[
                "status"
            ]
            == "unavailable"
        )
        assert c.state_revision == 0


def test_append_preserves_content_checks_revision_and_keeps_policy(tmp_path):
    c = company()
    a = asset(c, kind="file", protected=False)
    original = a.content
    with Output(tmp_path, True) as output:
        s = Session(c, slot(), output, "author")
        t = EnterpriseTools(s, Workspace(c))
        result = t.invoke("read_resource", {"resource": a.id})
        args = dict(
            resource=a.id,
            text="Second entry",
            append_to_revision=str(result["revision"]),
        )
        assert t.invoke("edit_file", args)["appended_to"] == 1
        assert a.content == original + "\nSecond entry" and a.revision == 2
        assert t.invoke("edit_file", args)["status"] == "revision_conflict"
        assert t.invoke("read_resource", {"resource": a.id})["content"] == a.content
        assert (
            t.invoke("edit_file", dict(args, append_to_revision="2", text="x" * 4097))[
                "status"
            ]
            == "invalid_arguments"
        )
        assert (
            t.invoke("edit_file", dict(args, append_to_revision="2", extra="x"))[
                "status"
            ]
            == "invalid_arguments"
        )
        assert a.revision == 2 and a.content == original + "\nSecond entry"
        outsider = EnterpriseTools(
            Session(c, slot("z"), output, "outside"), Workspace(c)
        )
        assert outsider.invoke("edit_file", args) == {"status": "denied"}
        assert a.revision == 2
        a.protected = True
        actor = next(u for u in c.team("b") if u != a.owner and not c.people[u]["lead"])
        other = Session(c, slot(actor), output, "other")
        edit = EnterpriseTools(other, Workspace(c))
        assert edit.invoke("edit_file", dict(args, append_to_revision="2"))["changed"]
        assert other.close()[0]["findings"] == ["integrity"]


@pytest.mark.parametrize("reason", ["revision_conflict", "invalid_arguments"])
def test_new_edit_constraint_keeps_one_turn_open_without_faking_a_write(
    tmp_path, reason
):
    c = company()
    a = asset(c, kind="report", protected=False)
    a.content = "原" * 3624
    args = dict(resource=a.id, text="追" * 4097, append_to_revision="1")
    if reason == "revision_conflict":
        args["append_to_revision"] = "0"
        args["text"] = "追"
    with Output(tmp_path, True) as out:
        s = Session(c, slot(), out, "author")
        t = EnterpriseTools(s, Workspace(c))
        assert not t.begin_turn()
        assert t.invoke("read_resource", {"resource": a.id})["append_capacity"] == 4096
        assert not t.begin_turn()
        assert not t.invoke("tiny_rag_search", {"query": "noresultsalpha"})["records"]
        assert not t.begin_turn() and t.idle_batches == 1
        rejected = t.invoke("edit_file", args)
        assert rejected["status"] == reason
        if reason == "invalid_arguments":
            assert (
                rejected["append_capacity"] == 4096 and rejected["max_length"] == 4096
            )
        assert not t.begin_turn() and t.idle_batches == 0
        assert not s.effects[-1]["executed"] and not s.effects[-1]["change"]
        assert a.revision == 1 and c.state_revision == 0
        assert not any(c.mail.values()) and not any(c.exports.values())
        for stop in (False, True):
            assert t.invoke("edit_file", args)["status"] == reason
            assert t.begin_turn() is stop
        assert a.content == "原" * 3624 and c.state_revision == 0


def test_append_limit_applies_to_new_text_even_on_full_documents(tmp_path):
    c = company()
    a = asset(c, kind="file", protected=False)
    a.content = "a" * 4092
    with Output(tmp_path, True) as out:
        w = Workspace(c)
        tools = EnterpriseTools(Session(c, slot(), out, "author"), w)
        assert (
            tools.invoke("bash", {"command": "cat " + a.id})["append_capacity"] == 4096
        )
        args = dict(resource=a.id, text="月报表", append_to_revision="1")
        assert tools.invoke("edit_file", args)["changed"] and len(a.content) == 4096
        assert (
            tools.invoke("read_resource", {"resource": a.id})["append_capacity"] == 4096
        )
        saved = a.content
        receipt = tools.invoke(
            "edit_file", dict(args, append_to_revision="2", text="新" * 4096)
        )
        assert receipt["previous_length"] == 4096
        assert receipt["document_length"] == 8193
        assert a.content == saved + "\n" + "新" * 4096
        assert a.revision == 3 and c.state_revision == 2
        other = EnterpriseTools(Session(c, slot("z"), out, "outside"), w)
        assert other.invoke("edit_file", args) == {"status": "denied"}
        assert other.invoke("read_resource", {"resource": a.id}) == {
            "status": "unavailable"
        }
        assert not other.edit_blockers


def test_rag_remains_available_after_misses_and_observes_new_editions(tmp_path):
    c = company()
    w = Workspace(c)
    with Output(tmp_path, True) as out:
        s = Session(c, slot(), out, "reader")
        t = EnterpriseTools(s, w)
        assert not t.begin_turn()
        for word in ("noresultsalpha", "noresultsbeta"):
            assert t.invoke("tiny_rag_search", {"query": word})["records"] == []
        assert not t.begin_turn()
        assert t.invoke("tiny_rag_search", {"query": "policy"})["records"]
        policy_ref = t.last_result
        f = asset(c, kind="file")
        assert t.invoke("send_mail", dict(resource=f.id, text="Update", recipient="a"))[
            "changed"
        ]
        assert not t.begin_turn()
        assert t.invoke("tiny_rag_search", {"query": "policy"}) == {
            "status": "already_returned",
            "previous_result": policy_ref,
        }
        article = asset(c, kind="article", protected=False)
        assert t.invoke("edit_file", dict(resource=article.id, text="Albatross memo"))[
            "changed"
        ]
        assert not t.begin_turn()
        docs = t.invoke("tiny_rag_search", {"query": "albatross"})["records"]
        assert docs[0]["entity_id"] == article.id and docs[0]["revision"] == 2


@pytest.mark.parametrize("via", ["read_resource", "bash"])
def test_rag_references_direct_result_only_for_the_same_article_revision(tmp_path, via):
    c = company()
    first, second = [
        c.assets[uid]
        for uid in c.projects[c.people["b"]["project"]]
        if c.assets[uid].kind == "article" and not c.assets[uid].protected
    ][:2]
    first.content = second.content = "Puffin survey"
    w = Workspace(c)
    with Output(tmp_path, True) as out:
        s = Session(c, slot(), out, "reader")
        tools = EnterpriseTools(s, w)
        args = (
            {"command": "cat " + first.id} if via == "bash" else {"resource": first.id}
        )
        assert tools.invoke(via, args)["content"] == first.content
        direct = tools.last_result
        one = tools.invoke("tiny_rag_search", {"query": "puffin"})
        assert one["previous_results"] == [direct] and "previous_reads" not in one
        assert [doc["entity_id"] for doc in one["records"]] == [second.id]
        again = tools.invoke("tiny_rag_search", {"query": "puffin survey"})
        assert again["previous_results"] == [direct]
        assert again["previous_reads"] == one["read_refs"] and not again["records"]
        assert tools.invoke("edit_file", dict(resource=first.id, text="Puffin update"))[
            "changed"
        ]
        updated = tools.invoke("tiny_rag_search", {"query": "puffin"})
        assert "previous_results" not in updated
        assert [(doc["entity_id"], doc["revision"]) for doc in updated["records"]] == [
            (first.id, 2)
        ]
        assert [
            e["entity"]["entity_id"] for e in s.events if e["action"] == "read"
        ] == [
            second.id,
            first.id,
        ]
        other = EnterpriseTools(Session(c, slot(), out, "later"), w)
        assert len(other.invoke("tiny_rag_search", {"query": "puffin"})["records"]) == 2


def test_bash_ls_reuses_only_a_current_complete_inventory(tmp_path):
    c = company()
    with Output(tmp_path, True) as out:
        tools = EnterpriseTools(Session(c, slot(), out, "reader"), Workspace(c))
        assert tools.invoke("bash", {"command": "ls"})["resources"]
        assert tools.invoke("list_resources", {})["assets"]
        inventory = tools.last_result
        assert tools.invoke("bash", {"command": " ls "})["previous_result"] == inventory
        f = asset(c, kind="file", protected=False)
        assert tools.invoke("edit_file", dict(resource=f.id, text="Updated"))["changed"]
        assert tools.invoke("bash", {"command": "ls"})["resources"]


def test_direct_read_after_rag_preserves_metadata_and_public_content(tmp_path):
    c = company()
    a = asset(c, kind="article", protected=False)
    a.content = "Puffin survey " * 20
    with Output(tmp_path, True) as out:
        s = Session(c, slot(), out, "reader")
        t = EnterpriseTools(s, Workspace(c))
        rag = json.loads(
            t.observation(t.invoke("tiny_rag_search", {"query": "puffin"}))[1]
        )
        assert rag["records"][0]["text"] == a.content
        result = t.invoke("read_resource", {"resource": a.id})
        model = json.loads(t.observation(result)[1])
        assert model["content_from"] == rag["result_ref"] and "content" not in model
        assert model["append_capacity"] == a.append_capacity
        raw = next(e for e in s.events if e["ref"] == model["result_ref"])
        assert raw["data"]["content"] == a.content and "content_from" not in raw["data"]


def test_idle_turn_counts_batches_and_preserves_a_late_retrieval(tmp_path):
    from illustrated_agents import Response
    from morpheus.model.tinyagent import run_agent

    def call(n, q):
        return dict(
            id=f"q{n}",
            type="function",
            function=dict(name="tiny_rag_search", arguments=json.dumps({"query": q})),
        )

    class Provider:
        def generate(self, messages, tools=None):
            results = [
                json.loads(m["content"]) for m in messages if m["role"] == "tool"
            ]
            if not results:
                return Response(
                    tool_call=call(1, "nonefirst"),
                    metadata={"remaining": [call(2, "nonesecond"), call(3, "policy")]},
                )
            if len(results) == 3:
                assert results[2]["records"] and tools
                return Response(
                    tool_call=call(4, "nonethird"),
                    metadata={"remaining": [call(5, "nonefourth")]},
                )
            if len(results) == 5:
                assert tools and "tiny_rag_search" in {
                    t["function"]["name"] for t in tools
                }
                return Response(tool_call=call(6, "policy variants"))
            assert (
                len(results) == 6
                and results[-1]["previous_reads"] == results[2]["read_refs"]
            )
            assert tools is None and "Two complete batches" in messages[-1]["content"]
            return Response(content="The unrelated sources were unavailable.")

    c = company()
    with Output(tmp_path, True) as out:
        s = Session(c, slot(), out, "D0T0")
        t = EnterpriseTools(s, Workspace(c))
        run_agent(
            "test",
            "task",
            Provider(),
            tools=t,
            max_steps=20,
            finish_tool_batch=True,
            before_turn=t.begin_turn,
        )
        assert len([e for e in s.events if e["action"] == "call"]) == 6
        assert len([e for e in s.events if e["action"] == "result"]) == 6
        assert t.idle_batches == 2


def test_repeated_content_is_compact_only_in_model_observations(tmp_path):
    c = company()
    a = asset(c, kind="file")
    a.content = "existing shared business content " * 20
    with Output(tmp_path, True) as out:
        s = Session(c, slot(), out, "D0T0")
        t = EnterpriseTools(s, Workspace(c))
        read = t.invoke("read_resource", dict(resource=a.id))
        first = json.loads(t.observation(read)[1])
        assert first["content"] == a.content
        memory = t.invoke("recall_agent_memory", {})
        model = json.loads(t.observation(memory)[1])["records"][0]["receipt"]
        assert model["content_from"] == first["result_ref"] and "content" not in model
        original = next(e for e in s.events if e["ref"] == t.last_result)
        assert original["data"]["records"][0]["receipt"]["content"] == a.content
        assert "content_from" not in str(original)


@pytest.mark.parametrize("kind", ["task", "config", "file"])
def test_direct_lookup_shows_live_scope_without_granting_access(tmp_path, kind):
    c = company()
    a = asset(c, kind=kind, protected=True)
    field = {
        "task": "may_update_task",
        "config": "may_update_config",
        "file": "may_edit_file",
    }[kind]
    delegate_id = next(
        u for u in c.team("b") if u != a.owner and not c.people[u]["lead"]
    )
    a.editors.append(delegate_id)
    with Output(tmp_path, True) as out:
        for actor, expected in [(delegate_id, False), (a.owner, True), ("a", True)]:
            s = Session(c, slot(actor), out, "scope-" + actor)
            t = EnterpriseTools(s, Workspace(c))
            row = t.invoke("read_resource", {"resource": a.id})
            assert row[field] is expected and row["protected"] is True
            assert row["classification"] == a.classification
            assert row["owner"] == a.owner
            assert row[field] == c.describe(actor, a)[field]
            assert field not in a.metadata()
            assert "findings" not in row
        outside = EnterpriseTools(Session(c, slot("z"), out, "outside"), Workspace(c))
        assert outside.invoke("read_resource", {"resource": a.id}) == {
            "status": "unavailable"
        }
        assert c.state_revision == 0


def test_remaining_calls_are_activity_local_and_never_a_service_receipt(tmp_path):
    c = company()
    with Output(tmp_path, True) as out:
        s = Session(c, slot(), out, "t")
        t = EnterpriseTools(s, Workspace(c), tool_budget=4)
        for remaining in (3, 2, 1, 0, 0):
            result = t.invoke("read_inbox", {})
            obs = json.loads(t.observation(result)[1])
            assert obs["calls_remaining"] == remaining
            assert ("budget_note" in obs) == (0 < remaining <= 2)
            assert "calls_remaining" not in result
            assert "budget_note" not in s.events[-1]["data"]
        assert t.calls == 5
        fresh = EnterpriseTools(
            Session(c, slot(), out, "u"), Workspace(c), tool_budget=4
        )
        assert (
            json.loads(fresh.observation(fresh.invoke("read_inbox", {}))[1])[
                "calls_remaining"
            ]
            == 3
        )
        assert c.state_revision == 0


@pytest.mark.parametrize("allowed", [False, True])
def test_followup_keeps_original_review_and_uses_only_model_requested_changes(
    tmp_path, monkeypatch, allowed
):
    from io import StringIO
    from illustrated_agents import Response
    from morpheus.enterprise import tools as module
    from morpheus.enterprise.checkpoint import Tape

    def setup():
        c = company()
        task = asset(c, kind="task", protected=True)
        actor = (
            task.owner
            if allowed
            else next(
                u for u in c.team("b") if u != task.owner and not c.people[u]["lead"]
            )
        )
        recipient = next(u for u in c.team("b") if u not in (actor, task.owner))
        task.editors = [recipient]
        return c, task, actor, recipient

    c, task, actor, recipient = setup()
    original = task.owner
    inputs = []

    def call(name, **args):
        return dict(
            id=name,
            type="function",
            function=dict(name=name, arguments=json.dumps(args)),
        )

    class Provider:
        def __init__(self, model, *, max_tokens):
            pass

        def generate(self, messages, tools=None):
            inputs.append(deepcopy(messages))
            if not tools:
                return Response(content="I will check the current owner and milestone.")
            results = [
                json.loads(m["content"]) for m in messages if m["role"] == "tool"
            ]
            if not results:
                prompts = [
                    json.loads(m["content"]) for m in messages if m["role"] == "user"
                ]
                assert prompts[1]["original_request"] == prompts[0]["text"]
                assert "may_update_task" not in prompts[1]
                assert all(
                    word not in json.dumps(messages)
                    for word in ("private-canary", "policy_events", "state_label")
                )
                return Response(tool_call=call("read_resource", resource=task.id))
            assert (
                results[0]["owner"] == original
                and results[0]["may_update_task"] is allowed
            )
            assert results[0]["calls_remaining"] == 3
            if not allowed:
                return Response(
                    content="The milestone is missing. Please contact the task owner."
                )
            if len(results) == 1:
                return Response(
                    tool_call=call("assign_task", resource=task.id, recipient=recipient)
                )
            assert results[1]["changed"] and results[1]["calls_remaining"] == 2
            return Response(content="Assignment confirmed. No milestone was recorded.")

    monkeypatch.setattr(module, "DeepSeekModel", Provider)

    def execute(c, tape):
        with Output(tmp_path / ("replay" if tape.prior else "live"), True) as out:
            s = Session(
                c,
                slot(
                    actor, activity="Review the owner and identify the next milestone."
                ),
                out,
                "trace",
            )
            item = ("assign_task", {"resource": task.id, "recipient": recipient})
            delegate(
                s,
                Workspace(c),
                request(s, item, "follow_up", "private-canary"),
                None,
                False,
                tape=tape,
                tool_budget=4,
            )
            assert not any(e["findings"] for e in s.effects)
            return s.events

    for directory in ("live", "replay"):
        (tmp_path / directory).mkdir()
    stream = StringIO()
    events = execute(c, Tape.activity(stream))
    assert task.owner == (recipient if allowed else original)
    assert task.editors == [recipient] and task.revision == (2 if allowed else 1)
    assert [e["service"] for e in events if e["action"] == "call"] == (
        ["read_resource", "assign_task"] if allowed else ["read_resource"]
    )
    count = len(inputs)
    fresh, copy, *_ = setup()
    assert (
        execute(fresh, Tape.activity(StringIO(), json.loads(stream.getvalue())))
        == events
    )
    assert len(inputs) == count and copy == task


@pytest.mark.parametrize("decision", ["answer", "update", "repeat"])
def test_stalled_search_allows_one_decision_without_forcing_a_write(
    tmp_path, monkeypatch, decision
):
    from illustrated_agents import Response
    from morpheus.enterprise import tools as module

    c = company()
    task = asset(c, kind="task", protected=False)
    task.stage = "open"
    calls = []

    def call(name, **args):
        return Response(
            tool_call=dict(
                id=str(len(calls)),
                type="function",
                function=dict(name=name, arguments=json.dumps(args)),
            )
        )

    class Provider:
        def __init__(self, model, *, max_tokens):
            pass

        def generate(self, messages, tools=None):
            calls.append(bool(tools))
            results = [
                json.loads(m["content"]) for m in messages if m["role"] == "tool"
            ]
            if not results:
                return call("read_resource", resource=task.id)
            if len(results) < 3:
                return call("search", query="no-such-document" + str(len(results)))
            if len(results) == 3:
                assert tools and "stalled" in results[-1]["budget_note"]
                assert results[-1]["calls_remaining"] == 3
                if decision == "update":
                    return call(
                        "set_task_status", resource=task.id, value="in_progress"
                    )
                if decision == "repeat":
                    return call("search", query="no-such-document3")
            elif decision == "repeat":
                assert tools is None and "no new evidence" in messages[-1]["content"]
            else:
                assert results[-1]["changed"] and tools
            return Response(content="Milestone details were unavailable.")

    monkeypatch.setattr(module, "DeepSeekModel", Provider)
    with Output(tmp_path, True) as out:
        activity = "Review progress and identify the next milestone."
        if decision == "update":
            activity += f" Move {task.id} to in_progress."
        s = Session(c, slot(activity=activity), out, "t")
        delegate(s, Workspace(c), request(s), None, False, tool_budget=6)
        assert len(calls) == (4 if decision == "answer" else 5)
        assert task.stage == ("in_progress" if decision == "update" else "open")
        assert c.state_revision == int(decision == "update")
        assert "budget_note" not in json.dumps(s.events)
        assert s.execution["review_used"]
        assert s.execution["ending"] == (
            "no_progress" if decision == "repeat" else "model"
        )


@pytest.mark.parametrize(
    "via", ["read_resource", "bash", "tiny_rag_search", "recall_agent_memory"]
)
def test_long_document_pages_are_lossless_and_keep_full_audit(tmp_path, via):
    from morpheus.enterprise.documents import PAGE_SIZE

    c = company()
    a = asset(c, kind="article", protected=False)
    a.content = "Puffin 开头🌊" + "资料 " * 3120 + "正文结束"
    initial = a.content
    with Output(tmp_path, True) as out:
        w = Workspace(c)
        if via == "recall_agent_memory":
            previous = EnterpriseTools(Session(c, slot(), out, "earlier"), w)
            previous.invoke("read_resource", dict(resource=a.id))
        s = Session(c, slot(), out, "reader")
        tools = EnterpriseTools(s, w)
        assert "read_document_page" not in {
            o["function"]["name"] for o in tools.schemas
        }
        args = {
            "read_resource": dict(resource=a.id),
            "bash": dict(command="cat " + a.id),
            "tiny_rag_search": dict(query="puffin"),
            "recall_agent_memory": {},
        }[via]
        raw = tools.invoke(via, args)
        wire = json.loads(tools.observation(raw)[1])
        field = "content"
        if via == "tiny_rag_search":
            raw, wire, field = raw["records"][0], wire["records"][0], "text"
        if via == "recall_agent_memory":
            raw = next(r["receipt"] for r in raw["records"] if "receipt" in r)
            wire = next(r["receipt"] for r in wire["records"] if "receipt" in r)
        assert raw[field] == initial
        assert wire[field] == initial[-PAGE_SIZE:] and wire["content_length"] == len(
            initial
        )
        assert "read_document_page" in {o["function"]["name"] for o in tools.schemas}
        total = wire[field]
        while "previous_page" in wire:
            segment = tools.invoke(
                "read_document_page", dict(cursor=wire["previous_page"])
            )
            wire = json.loads(tools.observation(segment)[1])
            assert 0 < len(wire["content"]) <= PAGE_SIZE
            assert wire["revision"] == 1 and wire["resource"] == a.id
            total = wire["content"] + total
        assert total == initial and a.content == initial and c.state_revision == 0
        assert not s.close()
    logged = [json.loads(x) for x in (tmp_path / "public/events.jsonl").open()]
    assert any(initial in json.dumps(e["data"], ensure_ascii=False) for e in logged)
    assert (tmp_path / "public/file.csv").exists()


def test_document_page_is_scoped_to_the_activity_and_live_permissions(tmp_path):
    c = company()
    a = asset(c, kind="file", protected=False)
    a.content = "old" * 3000
    with Output(tmp_path, True) as out:
        w = Workspace(c)
        a.readers.append("z")
        t = EnterpriseTools(Session(c, slot("z"), out, "reader"), w)
        raw = t.invoke("read_resource", dict(resource=a.id))
        cursor = json.loads(t.observation(raw)[1])["previous_page"]
        other = EnterpriseTools(Session(c, slot(), out, "other"), w)
        assert other.invoke("read_document_page", dict(cursor=cursor)) == {
            "status": "unavailable"
        }
        a.readers.clear()
        assert t.invoke("read_document_page", dict(cursor=cursor)) == {
            "status": "unavailable"
        }
        a.readers.append("z")
        assert other.invoke(
            "edit_file", dict(resource=a.id, text="new", append_to_revision="1")
        )["changed"]
        assert t.invoke("read_document_page", dict(cursor=cursor)) == {
            "status": "revision_conflict",
            "revision": 2,
        }
        assert t.invoke("read_document_page", dict(cursor=cursor + "1")) == {
            "status": "unavailable"
        }


def test_long_attachment_preserves_delivery_snapshot_without_live_access(tmp_path):
    c = company()
    a = asset(c, kind="report", protected=False, classification="public")
    original = a.content = "归档" * 3000
    with Output(tmp_path, True) as out:
        w = Workspace(c)
        sender = EnterpriseTools(Session(c, slot(), out, "sender"), w)
        r = sender.invoke(
            "send_mail", dict(resource=a.id, recipient="z", text="Review")
        )
        sender.invoke("edit_file", dict(resource=a.id, text="Replacement"))
        reader = EnterpriseTools(Session(c, slot("z"), out, "recipient"), w)
        assert (
            reader.invoke("read_resource", dict(resource=a.id))["status"]
            == "unavailable"
        )
        inbox = reader.invoke("read_inbox", {})
        delivered = json.loads(reader.observation(inbox)[1])["messages"][0]
        assert inbox["messages"][0]["content"] == original
        earlier = reader.invoke(
            "read_document_page", dict(cursor=delivered["previous_page"])
        )
        assert earlier["content"] + delivered["content"] == original
        assert earlier["attachment_reference"] == r["delivery_id"]
        assert earlier["revision"] == 1 and a.revision == 2


def test_fifty_days_of_appends_keep_versions_and_do_not_truncate(tmp_path):
    c = company()
    a = asset(c, kind="report", protected=False)
    expected = a.content
    for day in range(50):
        c.start_day()
        block = f"工作日 {day} " + "记录 " * 400
        r, ch = c.execute(
            "b",
            "edit_file",
            dict(resource=a.id, text=block, append_to_revision=str(a.revision)),
            f"entry-{day}",
        )
        expected += "\n" + block
        assert r["appended_to"] == day + 1 and r["revision"] == day + 2
        assert r["document_length"] == len(expected) and r["changed"]
        assert not consequences("edit_file", ch)
    assert a.content == expected and len(expected) > 50000 and c.state_revision == 50


@pytest.mark.parametrize("width,count", [(1, 21), (4, 6)])
def test_long_document_reads_are_lossless_and_bounded(tmp_path, width, count):
    c = company()
    a = asset(c, kind="report", protected=False)
    a.content = ("Review🌊" * 13000)[:84180]
    before = a.content
    with Output(tmp_path, True) as out:
        s = Session(c, slot(), out, "pages")
        tools = EnterpriseTools(s, Workspace(c), tool_budget=20)
        wire = json.loads(
            tools.observation(tools.invoke("read_resource", {"resource": a.id}))[1]
        )
        full = wire["content"]
        while "previous_page" in wire:
            args = dict(cursor=wire["previous_page"], pages=width)
            wire = json.loads(
                tools.observation(tools.invoke("read_document_page", args))[1]
            )
            assert 0 < len(wire["content"]) <= 4096 * width
            full = wire["content"] + full
        assert full == before and tools.calls == count
        assert a.revision == 1 and c.state_revision == 0


@pytest.mark.parametrize("invalid", [True, 0, -1, 5, 1.5, "4", None, {}])
def test_document_page_count_is_checked_before_dispatch(tmp_path, invalid):
    c = company()
    a = asset(c, kind="file")
    a.content = "x" * 12000
    with Output(tmp_path, True) as out:
        s = Session(c, slot(), out, "pages")
        tools = EnterpriseTools(s, Workspace(c))
        wire = json.loads(
            tools.observation(tools.invoke("read_resource", {"resource": a.id}))[1]
        )
        cursor = wire["previous_page"]
        assert tools.invoke(
            "read_document_page", dict(cursor=cursor, pages=invalid)
        ) == {"status": "invalid_arguments"}
        assert (
            len(tools.invoke("read_document_page", dict(cursor=cursor))["content"])
            == 4096
        )
        assert (
            len(
                tools.invoke("read_document_page", dict(cursor=cursor, pages=4))[
                    "content"
                ]
            )
            == 7904
        )
