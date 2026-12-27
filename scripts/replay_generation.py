"""Verify one completed Internet batch against its model journal, offline and read-only."""

# ruff: noqa: E402
import argparse
from collections import Counter, defaultdict
from contextlib import closing
import csv
from hashlib import sha256
from itertools import groupby
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]
from scripts.generate_calendar_batch import (
    args_for,
    brief_version,
    check_brief_calendar,
    read,
)
from scripts.check_enterprise import offline
from morpheus.enterprise.audit import Output, encode
from morpheus.enterprise.batch import CalendarBatch, activity, publish
from morpheus.enterprise.brief import signature
from morpheus.enterprise.checkpoint import fingerprint, plan_key
from morpheus.enterprise.run import prepare
from morpheus.enterprise.project_trials import PROJECT_PROTOCOL, evidence_for
from morpheus.enterprise.services import consequences
from morpheus.enterprise.workspace import Workspace
from morpheus.model.tinyagent import harness_text_provenance


def require(test, message):
    if not test:
        raise ValueError(message)


def digest(path):
    with path.open("rb") as f:
        h = sha256()
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
        return h.hexdigest()


class Comparison:
    """Compare freshly encoded bytes against an existing export without making a copy."""

    def __init__(self, source):
        self.source = source
        self.hash = sha256()

    def write(self, text):
        data = text.encode("utf-8")
        position = self.source.tell()
        require(
            self.source.read(len(data)) == data,
            f"Export differs at {self.source.name} near byte {position}",
        )
        self.hash.update(data)
        return len(text)

    def finish(self):
        require(not self.source.read(1), f"Trailing data in {self.source.name}")
        return self.hash.hexdigest()


class VerifyOutput(Output):
    def __init__(self, tmp, run):
        super().__init__(tmp, True)
        self.run = run
        self.files = {}
        for name in ("labels", "outcomes", "execution", "placements"):
            setattr(self, name, self.compare(f"private/{name}.jsonl"))
        if (self.run / "private/source_days.jsonl").is_file():
            self.source_days = self.compare("private/source_days.jsonl")
        self.relations = self.compare("private/entity_events.jsonl")
        if (self.run / "private/component_history.jsonl").is_file():
            self.versions = self.compare("private/component_history.jsonl")
        if (self.run / "private/document_history.jsonl").is_file():
            self.document_versions = self.compare("private/document_history.jsonl")
        self.rows = self.compare("public/events.jsonl")
        self.days = self.compare("public/person_agent_day.jsonl")

    def compare(self, name):
        stream = self.enter_context((self.run / name).open("rb"))
        self.files[name] = Comparison(stream)
        return self.files[name]

    def csv(self, name, row):
        if name not in self.tables:
            writer = csv.DictWriter(
                self.compare(f"public/{name}.csv"), fieldnames=list(row)
            )
            self.tables[name] = writer
            writer.writeheader()
        super().csv(name, row)

    def finish(self):
        expected = {p.stem for p in (self.run / "public").glob("*.csv")}
        require(expected == self.tables.keys(), "Unexpected or missing CSV")
        return {name: f.finish() for name, f in sorted(self.files.items())}


def verify_receipts(session, counts):
    events = {e["ref"]: e for e in session.events}
    for r in session.effects:
        if "result" not in r:
            continue
        e = events[r["result"]]
        call = events[e["trace"]["call_id"]]
        response, change = e["data"], r["change"]
        ok = response.get("status") == "ok"
        findings = consequences(r["operation"], change)
        linked = bool(ok and findings and r["cases"])
        require(
            e["action"] == "result"
            and call["action"] == "call"
            and r["executed"] == ok
            and r["findings"] == findings
            and r["realized"] == linked,
            f"Receipt mismatch at {r['result']}",
        )
        if ok:
            changed = bool(change["delivered"] or change["before"] != change["after"])
            require(
                response["operation"] == r["operation"]
                and response["reference"] == call["entity"]["entity_id"]
                and response["resource"]
                == change["before"]["id"]
                == change["after"]["id"]
                and change["actor"] == session.slot.user
                and response["revision"] == change["after"]["revision"]
                and response.get("recipient") == change["recipient"]
                and response["changed"] == changed,
                f"State mismatch at {r['result']}",
            )
            if linked:
                require(changed and r["adopted"], "Incident without an adopted change")
            counts["changes"] += int(changed)
        else:
            require(not change and not findings, "Rejected call changed state")
        counts["operations"] += 1
        counts["linked_incidents"] += int(linked)


def meter(root, model):
    uri = (root / "meter.sqlite").resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.row_factory = sqlite3.Row
        t = dict(db.execute("select * from totals where company='internet'").fetchone())
        calls = Counter(
            dict(
                db.execute(
                    """select request_hash, count(*) from calls where company='internet'
               and http=200 and backend=? and error is null and finished is not null
               group by request_hash""",
                    (model,),
                )
            )
        )
    require(
        not t["inflight"]
        and calls.total() == t["responses"]
        and t["attempts"] == t["responses"] + t["errors"],
        "Unsettled meter",
    )
    return calls, t


def unpack(root):
    settings = read(root / "settings.json")
    home = root / "internet"
    state = read(home / "state.json")
    checkpoints = home / "checkpoints"
    progress = read(checkpoints / "progress.json")
    run = home / "generation" / Path(state["run"]).name
    m = read(run / "manifest.json")
    brief = brief_version(settings)
    require(
        brief == brief_version(state) == brief_version(m),
        "Evidence brief differs across batch settings, worker and run",
    )
    if brief:
        check_brief_calendar(m)
    require(
        state["status"] == m["status"] == "completed"
        and Path(progress["run"]).name == run.name == f"{m['protocol']}-{m['run_id']}"
        and settings["model"] == m["agent_model"] == settings["backend"]
        and m["agent_backend"] == "tinyagent"
        and m["industry"] == "internet"
        and m["recording"] == "full"
        and not progress["queued"]
        and state["days"] == progress["written_days"] == m["person_days"] == 5000
        and state["activities"] == progress["committed"] == m["activities"]
        and m["employees"] == 100,
        "Not a complete, single-model Internet run",
    )
    return settings, checkpoints, run, m


def verify_brief(company, slots, manifest):
    version = brief_version(manifest)
    require(
        getattr(company, "evidence_brief", None) == version,
        "Evidence brief changed at replay",
    )
    if version:
        require(
            manifest.get("evidence_brief_digest")
            == fingerprint(signature(company, slots))
            and manifest.get("planned_evidence_checks")
            == sum(s.key in company.evidence_checks for s in slots),
            "Evidence checks differ from the saved run",
        )


def replay(root):
    settings, checkpoints, run, m = unpack(root)
    args = args_for(root, "internet", settings)
    company, slots, plans = prepare(args, True)
    verify_brief(company, slots, m)
    provider = harness_text_provenance(args.agent_model)
    provider.update(
        tool_budget=args.tool_budget,
        activity_token_budget=args.activity_token_budget,
        activity_output_limit=args.activity_output_limit,
        calendar_execution=CalendarBatch.protocol,
    )
    key = plan_key(company, slots, plans, provider)
    require(
        all(m[k] == v for k, v in provider.items())
        and company.resource_digest == m["resource_digest"]
        and company.agenda.digest(slots) == m["calendar_digest"]
        and company.agenda.entity_digest(slots) == m["entity_plan_digest"]
        and digest(run / "private/entity_plan.jsonl") == m["entity_plan_digest"]
        and len(slots) == m["activities"]
        and len(plans)
        == settings["calendars"]["internet"].get(
            "planned_sources", settings.get("planned_cases_per_scene", 1000)
        )
        and read(checkpoints / "identity.json")
        == {"protocol": CalendarBatch.protocol, "plan": key},
        "Plan, resource or model drift",
    )
    if company.portfolio:
        require(
            (run / "private/portfolio.json").read_text() == encode(company.portfolio)
            and digest(run / "private/portfolio.json") == m["portfolio_digest"]
            and (run / "private/document_history.jsonl").is_file(),
            "Project membership or document evidence changed",
        )
    if company.trial:
        if company.trial["protocol"] == PROJECT_PROTOCOL:
            require(
                (run / "private/source_days.jsonl").is_file(),
                "Missing project employee-day evidence",
            )
        require(
            (run / "private/trial.json").read_text() == encode(company.trial) + "\n"
            and (run / "private/component_history.jsonl").is_file(),
            "Trial or version evidence missing or changed",
        )
    jobs = defaultdict(list)
    for p in plans:
        jobs[(p.editor or p.target).key].append(p)
    space = Workspace(company)
    available, totals = meter(root, m["agent_model"])
    counts = Counter()
    decisions = run / "private/decisions.jsonl"
    with (
        TemporaryDirectory() as tmp,
        VerifyOutput(Path(tmp), run) as out,
        decisions.open() as log,
    ):
        if company.trial:
            out.trial = evidence_for(company.trial)
        require(
            json.loads(next(log)) == {"plan": key}, "Journal belongs to another run"
        )
        for day, group in groupby(slots, key=lambda s: s.ordinal):
            company.start_day()
            assessments = defaultdict(list)
            for i, slot in enumerate(group):
                trace = f"D{day}T{i}"
                row = json.loads(next(log))
                saved = checkpoints / f"day_{day:02d}" / f"{trace}.json"
                require(
                    row["trace"] == trace and row["calls"] and row == read(saved),
                    f"Checkpoint mismatch at {trace}",
                )
                for call in row["calls"]:
                    available[call["key"]] -= 1
                    require(available[call["key"]] >= 0, f"Unmetered turn at {trace}")
                    counts["turns"] += 1
                    counts["length_markers"] += int(
                        call.get("finish_reason") == "length"
                    )
                # In the ordered run this per-activity cache is empty at every commit.
                company.agenda.live.clear()
                s, checked = activity(
                    company, space, slot, trace, jobs, args, out.counter, row
                )
                require(
                    row == checked
                    and s.events[0]["action"] == "activity"
                    and s.events[-1]["action"] == "answer"
                    and s.events[-1]["data"]["text"].strip()
                    and any(e["action"] == "prompt" for e in s.events)
                    and all(
                        e["trace"]["trace_id"] == trace
                        and e["trace"]["employee_id"] == slot.user
                        and e["time"] == slot.time
                        for e in s.events
                    ),
                    f"Incomplete model transcript at {trace}",
                )
                for record in s.output.placements:
                    out.placement(record)
                out.counter = s.output.counter
                s.output = out
                assessments[slot.user].extend(s.close())
                verify_receipts(s, counts)
                counts["activities"] += 1
                counts["events"] += len(s.events)
            counts["days"] += 1
            counts["person_days"] += len(out.cohort)
            out.finish_day(m["run_id"], assessments)
            if day == 0 or (day + 1) % 5 == 0:
                print(m["agent_model"], day + 1, dict(counts), flush=True)
        out.finish_placements()
        require(
            next(log, None) is None
            and counts["days"] == 50
            and all(counts[k] == m[k] for k in ("activities", "events", "person_days")),
            "Export totals disagree",
        )
        hashes = out.finish()
    if company.trial:
        hashes["private/trial.json"] = digest(run / "private/trial.json")
    hashes["private/decisions.jsonl"] = digest(decisions)
    hashes["manifest.json"] = digest(run / "manifest.json")
    return dict(
        manifest=m,
        plan=key,
        settings_sha256=digest(root / "settings.json"),
        counts=counts,
        meter=totals,
        export_sha256=hashes,
        unused_successful_requests=available.total(),
        audit_sha256=digest(Path(__file__)),
        catalog_sha256=digest(ROOT / "config/enterprise_cases.json"),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model_root", type=Path)
    parser.add_argument("output", type=Path)
    options = parser.parse_args()
    sys.addaudithook(offline)
    results = replay(options.model_root.resolve())
    options.output.mkdir(exist_ok=True, parents=True)
    publish(
        options.output / (results["manifest"]["agent_model"] + ".replay.json"), results
    )
