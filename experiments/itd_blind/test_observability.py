"""Small public-only fixtures for the preflight scan."""

from .observability import day_counts, index_edits


def read(day=7):
    doc = dict(
        document_id="guide", revision=2, facts={"available": False, "value": "draft"}
    )
    event = dict(
        service="tiny_rag_search",
        action="result",
        time="10:00",
        args={"data": {"documents": [doc]}},
    )
    return dict(day=day, tasks=[dict(events=[event])])


def edit(**args):
    return dict(
        dict(
            editor="e1",
            component="rag_document",
            object="guide",
            revision=2,
            field="available",
            value=False,
            day=1,
            time="10:00",
        ),
        **args,
    )


def test_typed_values_revision_scope_and_window_are_required():
    stale = [
        edit(day=0),
        edit(day=7),
        edit(day=8),
        edit(time="11:20", day=7),
        edit(value=0),
        edit(revision=True),
        edit(revision="2"),
        edit(component="skill_record"),
        edit(object="other"),
    ]
    assert day_counts(read(), index_edits(stale))["days_with_matching_fields"] == 0
    stats = day_counts(read(), index_edits(stale + [edit(day=7, time="09:59")]))
    assert stats["days_with_matching_fields"] == stats["unique_fields"] == 1
    assert not stats["ambiguous_fields"]


def test_one_writer_can_edit_repeatedly_and_days_can_include_both_categories():
    data = read()
    data["tasks"][0]["business_events"] = [{"event": "review_opened"}]
    entries = [edit(), edit(day=2), edit(time="08:00", day=3)]
    stats = day_counts(data, index_edits(entries))
    assert stats["unique_fields"] == stats["days_with_department_records"] == 1
    entries.extend([edit(editor="e2"), edit(field="value", value="draft")])
    stats = day_counts(data, index_edits(entries))
    assert stats["unique_fields"] == stats["ambiguous_fields"] == 1
    assert stats["days_with_matching_fields"] == 1
    assert not (set(stats) & {"e1", "e2", "guide", "gold", "author"})
