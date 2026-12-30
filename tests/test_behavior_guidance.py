"""Identical staff decisions isolate the two instruction changes at the branch boundary."""

from contextlib import closing
import json
import sqlite3

import pytest
from test_meetings import Staff, office
from morpheus.simulation import company, employees, meetings
from morpheus.simulation.recording import Tape


class Capture(Staff):
    def __init__(self):
        super().__init__(propose=True)
        self.inputs = []

    def choose(self, prompt, *, response_format):
        self.inputs.append((prompt, response_format))
        return super().choose(prompt, response_format=response_format)


def test_guidance_only_changes_the_selected_prompts_after_branch(tmp_path):
    def run(mode):
        engine = Capture()
        tape = Tape()
        with closing(sqlite3.connect(":memory:")) as db:
            sim = office(db, tmp_path / (mode or "old"), tape, engine)
            events = sim.run(
                3,
                2,
                ["engmgr-1", "beng-6", "pleng-3"],
                workers=1,
                coordination=[[1, "review"]],
                guidance=[[3, mode]] if mode else (),
            )
            return events, engine.inputs, tape.entries

    baseline, inputs, tape = run(None)
    for mode in meetings.GUIDANCE:
        events, actual, calls = run(mode)
        assert events == baseline
        if mode == "baseline":
            assert calls == tape
        changes = []
        for (original, fmt), (current, new_fmt) in zip(inputs, actual, strict=True):
            assert fmt == new_fmt
            frame = json.loads(original.splitlines()[-1])
            assert json.loads(current.splitlines()[-1]) == frame
            kind = fmt["json_schema"]["name"]
            expected = original
            if kind == "employee" and frame["clock"]["day"] == 3:
                extra = {
                    "employee": employees.WORK_GUIDANCE,
                    "both": employees.WORK_GUIDANCE,
                    "disposition": employees.DISPOSITION_GUIDANCE,
                }.get(mode, "")
                prefix, body = original.rsplit("\n", 1)
                expected = prefix + "\n" + extra + body
            if kind == "meeting" and mode in ("meeting", "both"):
                stage = frame["stage"]
                marker = meetings.STEPS[stage]
                expected = original.replace(marker, marker + meetings.PURPOSE[stage], 1)
                if "proposal" in fmt["json_schema"]["schema"]["properties"]:
                    end = " 返回一个 JSON 对象，text"
                    expected = expected.replace(end, meetings.RETROSPECTIVE + end, 1)
            assert current == expected
            if current != original:
                changes.append(kind)
        assert changes.count("employee") == (
            6 if mode in ("employee", "both", "disposition") else 0
        )
        assert changes.count("meeting") == (7 if mode in ("meeting", "both") else 0)
        assert [c for c in calls if c["kind"] == "assistant"] == [
            c for c in tape if c["kind"] == "assistant"
        ]


def test_disposition_reaches_reviews_only_while_active(tmp_path):
    class Reviewer(Capture):
        def choose(self, prompt, *, response_format):
            answer = super().choose(prompt, response_format=response_format)
            if response_format["json_schema"]["name"] != "employee":
                return answer
            return json.dumps(
                dict(
                    action="delegate",
                    project="release",
                    request="核对项目",
                    reason="本人复核",
                    review=True,
                    follow_up=None,
                )
            )

    engine = Reviewer()
    with closing(sqlite3.connect(":memory:")) as db:
        sim = office(db, tmp_path, Tape(), engine)
        events = sim.run(
            3,
            2,
            ["engmgr-1"],
            workers=1,
            coordination=[[1, "off"]],
            guidance=[[2, "disposition"], [3, "baseline"]],
        )
    assert [e["status"] for e in events if "view" in e] == ["reviewed"] * 6
    for kind in ("employee", "employee_review"):
        counts = [
            prompt.count(employees.DISPOSITION_GUIDANCE)
            for prompt, fmt in engine.inputs
            if fmt["json_schema"]["name"] == kind
        ]
        assert counts == [0, 0, 1, 1, 0, 0]


def test_guidance_history_requires_coordination_and_real_boundaries():
    cfg = company.load_config(company.ENTERPRISE)
    coordination = [[1, "review"]]
    meetings.validate(coordination, 10, 2, cfg, {1, 6}, [[6, "both"]])
    for bad in (
        [[1, "both"]],
        [[4, "employee"]],
        [[6, "other"]],
        [[6, "both"], [6, "meeting"]],
        [[11, "baseline"]],
    ):
        with pytest.raises(ValueError, match="guidance boundary"):
            meetings.validate(coordination, 10, 2, cfg, {1, 6}, bad)
    with pytest.raises(ValueError, match="guidance boundary"):
        meetings.validate([], 10, 2, cfg, {1, 6}, [[6, "baseline"]])
