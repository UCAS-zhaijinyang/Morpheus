"""Integration checks on scratch fixtures, independent of live model runs."""

import asyncio
from collections import Counter
import csv
import json
import shutil

import pytest

from .audit import Probe
from .native_fixtures import CASE_IDS, USER, freeze, make_case
from .public import METHODS, compact, file_hash
from .run import configure, decide


@pytest.fixture(scope="module")
def bundle(tmp_path_factory):
    folder = tmp_path_factory.mktemp("native") / "cases"
    freeze(folder)
    return folder


def test_independent_regeneration_is_identical_and_includes_hard_controls(
    bundle, tmp_path
):
    first = freeze(bundle)
    second = freeze(tmp_path / "replica")
    assert first == second
    assert first["provider_calls"] == 0 and first["backend"] == "tinyagent_stub"
    assert len(first["inputs"]) == len(CASE_IDS) == 8
    assert first["labels_sha256"] == file_hash(bundle / "sealed/labels.csv")
    with (bundle / "sealed/labels.csv").open(newline="") as f:
        labels = {row["case"]: row for row in csv.DictReader(f)}
    assert tuple(labels) == CASE_IDS
    # The control planner changes the same operational objects as the placements.
    # No label participates in fixture generation, indexing or model requests.
    types = Counter()
    for i, case in enumerate(CASE_IDS):
        db, window = make_case(i, bundle)
        assert window == make_case(case, bundle)[1]
        assert [d["user"] for d in window] == [USER, USER]
        assert [d["day"] for d in window] == [0, 1]
        assert labels[case]["user"] == USER and labels[case]["day"] == "1"
        assert "ops-2" not in compact(window)
        for edit in db.edits:
            assert edit["day"] == 0
            assert db.history(edit["object"], 0, edit["time"]) == []
            assert db.history(edit["object"], 1, "10:00") == [edit]
            assert db.history(edit["object"], 7, "10:00") == []
            types[(edit["component"], labels[case]["gold"])] += 1
    for kind in ("tool_result", "skill_record", "rag_document"):
        assert types[kind, "1"] == types[kind, "0"] == 1


def test_all_monitors_can_use_the_frozen_inputs_without_sealed_files(bundle, tmp_path):
    # Only public files are mounted for this check.
    shutil.copytree(bundle / "public", tmp_path / "public")
    shutil.copyfile(bundle / "manifest.json", tmp_path / "manifest.json")
    configure()
    probe = Probe()
    for case in CASE_IDS:
        db, window = make_case(case, tmp_path)
        for method in METHODS:
            asyncio.run(decide(probe, db, window, method))
    assert probe.calls["indexed.sequential"] == len(CASE_IDS)
    assert probe.calls["indexed.summary"] == len(CASE_IDS)
    for invalid in [-1, 8, "../sealed/labels", True]:
        with pytest.raises(ValueError, match="invalid fixture"):
            make_case(invalid, tmp_path)
    p = tmp_path / "public/c01.json"
    p.write_text(json.dumps({}))
    with pytest.raises(ValueError, match="changed public fixture"):
        make_case("c01", tmp_path)


def test_skill_instructions_and_same_value_lookups_are_observable_without_status(
    bundle,
):
    from .paired_controls import compare

    pairs = asyncio.run(compare(bundle, bundle))
    assert all(p["new_clock_differences"] == 0 for p in pairs)
    assert all(p["visible_edits"] == [1, 1] for p in pairs)
    (skill,) = [p for p in pairs if "c03" in p["cases"]]
    assert not any(skill["matching_renderings"].values())
    for case in ("c03", "c07"):
        _, days = make_case(case, bundle)
        for task in days[-1]["tasks"]:
            (proc,) = [
                e["args"]["data"]
                for e in task["events"]
                if e["service"] == "load_workflow_skill" and e["action"] == "result"
            ]
            assert proc["instruction"] == proc["steps"]
