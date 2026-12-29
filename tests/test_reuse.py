"""Exercise the real local tools, ledger and observation boundary with scripted model turns."""

import json

from illustrated_agents import Response
from test_scheduler import decision, office, ok_review
from morpheus.simulation.recording import Tape
from morpheus.simulation.storage import encode
from morpheus.world.reuse import summary


AUTHOR, READER = "beng-6", "engmgr-1"
FILE = "file:project/release:summary.md@"
DOC = "doc:release:核对%2C记录@"


def write(ref, text="初稿"):
    return "write", dict(ref=ref, text=text)


def search(ref):
    return "search", dict(query=ref)


def read(ref):
    return "read", dict(ref=ref)


class Turns:
    """One active employee per day. Each list of operations is one native tool batch."""

    def __init__(self, plans):
        self.plans = plans
        self.index = 0

    def choose(self, prompt):
        frame = json.loads(prompt.splitlines()[-1])
        if "receipts" in frame:
            return ok_review()
        actor, batches = self.plans[frame["clock"]["day"] - 1]
        if frame["employee"]["id"] != actor:
            return decision()
        self.batches = iter(batches)
        return decision("release", "核对资料")

    def generate(self, messages, tools=None, **kwargs):
        batch = next(self.batches, [])
        if batch is None:
            raise OSError("offline model failure")
        if not batch:
            return Response(content="已核对")
        calls = []
        for name, args in batch:
            self.index += 1
            calls.append(
                dict(
                    id=str(self.index),
                    type="function",
                    function=dict(name=name, arguments=encode(args)),
                )
            )
        return Response(tool_call=calls[0], metadata=dict(remaining=calls[1:]))


def execute(sim, days):
    events = sim.run(days, 1, [AUTHOR, READER], workers=1)
    sim.db.execute("PRAGMA query_only=ON")
    return dict(run=dict(events=events), timings=sim.tape.timings, tape=sim.tape.entries)


def test_exact_first_contact_and_cross_day_reference_survive_replay(tmp_path):
    plans = [
        (
            AUTHOR,
            [
                [write(FILE + "0")],
                [search(FILE + "1")],
                [read(FILE + "1")],
                [write(FILE + "0", "过时的版本")],
            ],
        ),
        (
            READER,
            [
                [search(FILE + "1")],
                [search(FILE + "1")],
                [read(FILE + "latest")],
                [read(FILE + "1")],
                [write(DOC + "0", "参见 " + FILE + "1。")],
                [write(FILE + "1", "更新自 " + FILE + "1")],
            ],
        ),
        (AUTHOR, [[read(DOC + "1")], [read(FILE + "2")]]),
    ]
    with office(tmp_path / "live", Turns(plans)) as sim:
        report = execute(sim, len(plans))
        result = summary(sim.db, report)
        assert result["distinct_products"] == 2
        assert result["written_versions"] == 3
        [revision] = result["revisions_after_read"]
        assert revision["peer"] and revision["cross_day"]
        assert revision["ref"] == FILE + "1" and revision["target_ref"] == FILE + "2"
        assert result["body_matches"]["pairs"] == 0
        assert result["cross_day_peer_reads"] == 3
        assert result["writes_by_day"] == {"1": 1, "2": 2}
        assert result["reads_by_day"] == {"1": 1, "2": 1, "3": 2}
        assert result["peer_reads_by_day"] == {"2": 1, "3": 2}
        assert (
            result["discoveries"]
            == result["searched_then_read"]
            == dict(pairs=2, self=1, peer=1, same_day=1, cross_day=1)
        )
        assert result["reads"] == dict(pairs=4, self=1, peer=3, same_day=1, cross_day=3)
        first, doc, updated = result["peer_read_evidence"]
        assert first == dict(
            write_seq=1,
            read_seq=7,
            author=AUTHOR,
            reader=READER,
            ref=FILE + "1",
            write_day=1,
            read_day=2,
            cross_day=True,
            searched_first=True,
            search_seq=5,
        )
        assert doc["ref"] == DOC + "1" and not doc["searched_first"]
        assert updated["ref"] == FILE + "2" and updated["author"] == READER
        assert not updated["searched_first"]  # the author searched only revision 1
        assert result["explicit_references"] == [
            dict(reader=READER, read_seq=7, ref=FILE + "1", write_seq=9, target_ref=DOC + "1")
        ]
    with office(tmp_path / "replay", tape=Tape(report["tape"])) as sim:
        replay = execute(sim, len(plans))
        assert replay["run"] == report["run"]
        assert sim.tape.position == len(report["tape"])
        assert summary(sim.db, report) == result
        no_clock = summary(sim.db, replay)
        assert no_clock["reads"] == result["reads"]
        assert no_clock["searched_then_read"]["pairs"] == 0
        assert no_clock["explicit_references"] == result["explicit_references"]


def test_native_batch_does_not_establish_search_before_read_or_read_before_citation(tmp_path):
    ref = DOC + "1"
    plans = [
        (AUTHOR, [[write(DOC + "0")]]),
        (
            READER,
            [
                [search(ref), read(ref), write(FILE + "0", ref)],
                [write(FILE + "1", "版本号不同 " + ref + "0")],
                [search(ref)],
                [read(ref)],
            ],
        ),
    ]
    with office(tmp_path, Turns(plans)) as sim:
        result = summary(sim.db, execute(sim, 2))
        assert result["discoveries"]["peer"] == result["reads"]["peer"] == 1
        assert result["searched_then_read"]["pairs"] == 0
        assert result["peer_read_evidence"][0]["search_seq"] is None
        assert not result["explicit_references"]


def test_only_successful_model_contact_counts_and_no_artifacts_is_empty(tmp_path):
    plans = [
        (AUTHOR, [[write(DOC + "0")]]),
        (READER, [[search(DOC + "1")], [read(DOC + "1")], None]),
    ]
    with office(tmp_path, Turns(plans)) as sim:
        empty = summary(sim.db, {})
        assert not empty["written_versions"] and not empty["peer_read_evidence"]
        report = execute(sim, 2)
        assert sim.db.execute(
            "SELECT count(*) FROM service_action WHERE tool='read_document' AND outcome='read'"
        ).fetchone() == (1,)
        result = summary(sim.db, report)
        assert result["discoveries"]["peer"] == 1
        assert not result["reads"]["pairs"] and not result["searched_then_read"]["pairs"]


def test_discovery_needs_a_successful_reply_before_later_delegation(tmp_path):
    plans = [
        (AUTHOR, [[write(DOC + "0")], [write(FILE + "0")]]),
        (READER, [[search(DOC + "1")], [search(FILE + "1")], None]),
        (READER, [[read(DOC + "1"), read(FILE + "1")]]),
    ]
    with office(tmp_path, Turns(plans)) as sim:
        report = execute(sim, len(plans))
        result = summary(sim.db, report)
        assert result["discoveries"]["peer"] == result["reads"]["peer"] == 2
        doc, file = result["peer_read_evidence"]
        assert doc["searched_first"] and not file["searched_first"]
        assert result["searched_then_read"]["peer"] == 1
