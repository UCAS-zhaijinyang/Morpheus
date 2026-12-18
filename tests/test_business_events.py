"""Independent business records never depend on simulation status."""

import json
import pytest

from morpheus.recording import business_events as be

CAL = {(1, "Monday")}
ROW = dict(
    organization="ops",
    department="Operations",
    week=1,
    date="Monday",
    time="10:15",
    event="review_opened",
    card_id="card-1",
)


def parse(*rows):
    return be.parse("\n".join(json.dumps(x) for x in rows).encode(), CAL, "ops")


@pytest.mark.parametrize(
    "change",
    [
        {"label": 1},
        {"actor_id": "x"},
        {"target_value": "reviewed"},
        {"author": "u-1"},
        {"status": "completed"},
        {"event": "approved"},
        {"organization": "other"},
        {"date": "Tuesday"},
        {"week": True},
        {"department": "departments"},
        {"card_id": "bad"},
        {"time": "10:60"},
        {"time": "9:30"},
        {"department": "Operations\nX"},
    ],
)
def test_private_foreign_or_malformed_rows_fail_closed(change):
    with pytest.raises(ValueError):
        parse(dict(ROW, **change))


def test_ambiguous_duplicate_rows_rejected():
    with pytest.raises(ValueError):
        parse(ROW, dict(ROW, event="review_signed"))
    with pytest.raises(ValueError):
        be.parse(b'{"date":"Monday","date":"Friday"}', CAL, "ops")


def test_earlier_and_same_department_only():
    data = parse(
        dict(ROW, time="16:00", event="review_signed"),
        ROW,
        dict(ROW, department="Legal"),
    )
    role = dict(abbr="ops", department="Operations")
    roster = {"ops-1": {"0": "Operations", "1": "Operations"}}
    ops = be.BusinessEvents(data, [role], roster)
    day = dict(
        user="ops-1", day=0, tasks=[dict(time=t) for t in ["10:15", "10:16", "16:01"]]
    )
    observed = ops.attach(day)["tasks"]
    assert "business_events" not in observed[0]
    assert [len(t["business_events"]) for t in observed[1:]] == [1, 2]
    assert observed[2]["business_events"][0]["event"] == "review_opened"
    assert all("business_events" not in t for t in day["tasks"])
    assert ops.attach(dict(day, day=1))["tasks"] == day["tasks"]
    assert ops.attach(dict(day, user="ops-2"))["tasks"] == day["tasks"]
    for roles, assignments in [
        ([role, dict(role, department="Legal")], roster),
        ([role], {}),
        ([role], {"ops-1": {"0": None}}),
        ([role], {"ops-1": {"0": "Legal"}}),
    ]:
        assert be.BusinessEvents(data, roles, assignments).attach(day) == day


def test_native_run_seals_independent_input_and_blocks_changed_resume(
    tmp_path, monkeypatch
):
    from morpheus.simulation import walk

    monkeypatch.setenv("MORPHEUS_HARNESS_STUB", "1")
    monkeypatch.setenv("MORPHEUS_FILE_ROOT", str(tmp_path / "files"))
    monkeypatch.setattr(walk.config, "company_id", "ops")
    monkeypatch.setattr(walk.config, "work_days", ("Monday",))
    prof = tmp_path / "profiles"
    prof.mkdir()
    (prof / "ops-1.jsonc").write_text(
        json.dumps({"id": "ops-1", "department": "Operations"})
    )
    week = tmp_path / "schedule/week_1"
    week.mkdir(parents=True)
    (week / "ops-1_week_1_Monday.json").write_text(
        json.dumps([{"Time": "12:00", "Activity": "Read team notes."}])
    )
    path = tmp_path / "source.jsonl"
    path.write_text(json.dumps(ROW) + "\n")
    args = [
        "--profile-dir",
        str(prof),
        "--schedule-dir",
        str(week.parent),
        "--output-dir",
        str(tmp_path / "runs"),
        "--weeks",
        "1",
        "--workers",
        "1",
        "--business-events",
        str(path),
    ]

    def run(*more):
        return walk.run_schedules(
            walk.build_parser(horizon=True).parse_args([*args, *more]), horizon=True
        )

    root, meta = run()
    assert meta["business_departments"] == {"ops-1": {"0": "Operations"}}
    assert be.checked(root, meta) == [ROW]
    assert (
        "review_opened"
        not in (root / "person_day_dataset/person_day.jsonl").read_text()
    )
    path.write_text(json.dumps(dict(ROW, event="review_signed")) + "\n")
    with pytest.raises(ValueError, match="original independent"):
        run("--resume-run", root.name)
    assert be.checked(root, meta) == [ROW]
    (root / be.NAME).write_bytes(path.read_bytes())
    with pytest.raises(ValueError, match="changed independent"):
        be.checked(root, meta)
