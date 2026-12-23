"""A shared record has one revision clock and a reader-specific visible edition."""

from dataclasses import replace

import pytest

from morpheus.enterprise.audit import Output, Session
from morpheus.enterprise.planning import Slot
from morpheus.enterprise.services import Company
from morpheus.enterprise.tools import EnterpriseTools
from morpheus.enterprise.workspace import Workspace
from morpheus.planning.agenda import Agenda


@pytest.fixture
def office(tmp_path):
    # One employee deliberately has the same name as the project.
    members = ("lead", "P001", "peer")
    company = Company(
        "internet",
        [dict(id=user, department="lab", head="lead") for user in members]
        + [dict(id="outside", department="sales")],
    )
    assert company.people["P001"]["project"] == "P001"
    uid = next(
        a.id
        for a in company.assets.values()
        if a.project == "P001" and a.kind == "file" and not a.protected
    )
    slots = [
        Slot(user, 1, "Monday", 0, f"{10 + i}:00", "Draft and share the file.", 0)
        for i, user in enumerate(members)
    ]
    company.agenda = Agenda(company, slots, {s.key: ((uid,), None) for s in slots})
    with Output(tmp_path, True) as output:
        author = Session(company, slots[0], output, "D0T0")
        yield Workspace(company), author, slots[1], slots[2], uid


@pytest.mark.parametrize(
    "medium,service",
    [("checklist", "load_workflow_skill"), ("recap", "recall_agent_memory")],
)
def test_addressed_editions_share_a_clock_without_leaking_to_peers(
    office, medium, service
):
    space, author, first, peer, uid = office
    item = ("edit_file", {"resource": uid})
    one = space.publish(author, first, medium, item)
    assert one.data["audience_type"] == "employee"
    if medium == "recap":
        assert one.data["scope"] == "personal"
    assert not space.visible(peer, [medium])
    other = space.publish(author, peer, medium, item)
    assert author.events[-4]["action"] == "open" and not author.events[-4]["data"]
    assert one.entity["revision"] == 1
    assert other.entity == dict(one.entity, revision=2)
    latest = space.publish(author, first, medium, item)
    # A sender is not automatically a reader of addressed editions.
    assert author.events[-4]["action"] == "open" and not author.events[-4]["data"]
    assert latest.entity == dict(one.entity, revision=3)
    for i, (slot, expected) in enumerate(((first, latest), (peer, other)), 1):
        reader = Session(space.company, slot, author.output, f"D0T{i}")
        result = EnterpriseTools(reader, space).invoke(service, {})
        records = [row for row in result["records"] if row.get("resource") == uid]
        assert records == [expected.public()]
        assert not space.visible(
            replace(slot, ordinal=expected.data["valid_workdays"]), [medium]
        )
    editor = Session(space.company, peer, author.output, "D0T3")
    revised = space.publish(editor, peer, medium, item)
    (opened,) = [e for e in editor.events if e["action"] == "open"]
    # The opening tag follows the global clock, so it cannot carry the
    # editor's older visible body under another recipient's revision.
    assert opened["entity"] == latest.entity and opened["data"] == {}
    assert revised.entity == dict(one.entity, revision=4)
    assert space.visible(first, [medium]) == [latest]
    assert space.visible(peer, [medium]) == [revised]
    own_change = space.publish(editor, peer, medium, item)
    opened = editor.events[-4]
    assert opened["entity"] == revised.entity and opened["data"] == revised.data
    assert own_change.entity == dict(one.entity, revision=5)


def test_project_version_is_shared_and_personal_preferences_are_private(office):
    space, author, first, peer, uid = office
    guide = ("share_file", dict(resource=uid, recipient="peer"))
    first_edition = space.publish(author, first, "guide", guide)
    update = ("share_file", dict(resource=uid, recipient="lead"))
    revised = space.publish(author, peer, "guide", update)
    assert revised.data["audience_type"] == "project"
    assert revised.entity == dict(first_edition.entity, revision=2)
    assert (
        space.visible(first, ["guide"]) == space.visible(peer, ["guide"]) == [revised]
    )
    assert space.visible(replace(peer, ordinal=6), ["guide"]) == [revised]
    assert not space.visible(replace(peer, ordinal=7), ["guide"])
    with pytest.raises(ValueError, match="workspace write denied"):
        space.publish(author, replace(peer, user="outside"), "guide", guide)
    with pytest.raises(ValueError, match="workspace write denied"):
        space.publish(author, first, "preference", guide)
    owner = Session(space.company, first, author.output, "D0T1")
    preference = space.publish(owner, first, "preference", guide)
    assert space.visible(first, ["preference"]) == [preference]
    assert not space.visible(peer, ["preference"])
