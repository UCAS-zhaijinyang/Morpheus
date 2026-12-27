"""Offline checks for the descriptive pilot report."""

import pytest

from experiments import brief_report as report


def test_alignment_uses_the_requested_prefix_and_exact_record(monkeypatch):
    monkeypatch.setattr(
        report,
        "CASES",
        {
            "sheet": {"medium": "reference"},
            "note": {"medium": "minutes"},
            "review": {"medium": "recap"},
        },
    )
    editor = ("writer", 1, "Monday", 0)
    needs = {
        editor: [
            dict(
                ordinal=0, time="10:00", relation="MAINTAINS", entity_id="reference/R1"
            )
        ]
    }
    entries = []
    for i, (day, resource, case) in enumerate(
        [(0, "R9", "sheet"), (0, "R1", "note"), (1, "R1", "sheet"), (1, "R1", "review")]
    ):
        slot = (f"reader-{i}", 1, "Monday" if not day else "Tuesday", 0)
        needs[slot] = [
            dict(
                ordinal=day,
                time="11:00",
                relation="REQUIRES",
                dependency="necessary",
                entity_type="rag",
                entity_id="reference/R1",
                medium="reference",
                resource="R1",
            )
        ]
        entries.append(
            dict(
                target=list(slot),
                editor=list(editor),
                resource=resource,
                case=case,
                surface="memory" if case == "review" else "rag",
            )
        )

    first = report.alignment(needs, entries, 1)
    assert first["due"] == first["same_slot"] == first["scheduled"] == 2
    assert first["same_resource"] == first["same_component"] == 1
    assert first["same_record_type"] == 0
    both = report.alignment(needs, entries, 2)
    assert both["due"] == 4
    assert both["same_resource_indirect"] == 3
    assert both["same_component"] == 2
    assert both["same_record_type"] == 1
    with pytest.raises(ValueError, match="Editor outside"):
        report.alignment(needs, [dict(entries[0], editor=entries[-1]["target"])], 1)


def test_combine_sums_only_integer_counts():
    rows = [
        dict(days=3, rate=0.5, valid=True, detail={"gold": 1}),
        dict(days=5, gold=2, rate=0.4, scene="second"),
    ]
    assert report.combine(iter(rows)) == {"days": 8, "gold": 2}


def test_planned_business_reviews_bind_a_different_earlier_writer():
    from experiments.brief_reviews import pairs

    owner = ["one", 1, "Monday", 0]
    peer = ["two", 1, "Tuesday", 0]
    duty = dict(
        organization_id="demo",
        relation="MAINTAINS",
        employee_id="one",
        resource="R1",
        entity_id="memo",
        entity_type="memory",
        medium="recap",
        scope="roster",
    )
    origin = dict(duty, slot=owner, ordinal=0, scope="scheduled")
    review = dict(
        origin,
        relation="REQUIRES",
        review_of=owner,
        ordinal=1,
        employee_id="two",
        slot=peer,
        maintainer="one",
        dependency="necessary",
    )
    del review["scope"]
    assert pairs([duty, origin, review], "demo") == {tuple(peer): review}
    for bad in (
        dict(review, ordinal=0),
        dict(review, ordinal=4),
        dict(review, employee_id="one", slot=["one", *peer[1:]]),
    ):
        with pytest.raises(ValueError, match="Invalid calendar review"):
            pairs([duty, origin, bad], "demo")


def test_parent_decisions_only_reused_on_complete_input_match(tmp_path, monkeypatch):
    from experiments import brief_pilot as pilot

    batch = pilot.MatchedBatch(tmp_path, 1)
    prior = {"trace": "t", "calls": [dict(key="token")]}
    batch.cache = {"t": prior}
    path = tmp_path / "reused.json"
    args = (None, None, None, "t", None, None, path)
    monkeypatch.setattr(pilot, "snapshot", lambda *x: x)
    monkeypatch.setattr(pilot, "activity", lambda *x: (None, x[-1]))
    monkeypatch.setattr(pilot.billing.RelayCalendarBatch, "propose", lambda *x: "new")
    assert batch.propose(*args) == prior == pilot.read(path)
    path.unlink()

    def changed(*args):
        raise ValueError("input drift during activity replay")

    monkeypatch.setattr(pilot, "activity", changed)
    assert batch.propose(*args) == "new" and not path.exists()

    def broken(*args):
        raise ValueError("invalid activity checkpoint")

    monkeypatch.setattr(pilot, "activity", broken)
    with pytest.raises(ValueError, match="invalid activity"):
        batch.propose(*args)
