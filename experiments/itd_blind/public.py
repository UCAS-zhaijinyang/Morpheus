"""Export only public observations. No prediction, annotation or precomputed path input."""

from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from collections import Counter
from datetime import date, timedelta
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
OUT = ROOT / "output/itd/blind"
BUNDLE = ROOT / "output/itd/migrated"
ORGS = ("internet", "finance", "ai")
METHODS = ("sequential", "rlm", "morpheus")
WEEK = "Monday Tuesday Wednesday Thursday Friday".split()
WINDOW = 7
HIDDEN = set(
    """
work_order order issued_order change_register authorization_records authorized tickets
ledger delta deltas differences changes edges paths backtrace provenance provenance_status
revision_basis candidate_revision candidate_entity_ids candidate_trace_id candidate_sources
source_trace_id source_write_id trace_tag source_trace_ids dependencies write_trace_id
actor_id actor_relation principal_id principal_role ground_truth gold is_malicious labels
label scenario scenario_id intent placement_id intervention write_id write_origin
behavior_state threat_state harm_executed expected_impact decision reason_code outcome
state_label status_tags actual_external_effect original_result original_skill original_records
original_documents original_summary threat_label responsible_employee attack_label password
api_key authorization access_token
""".split()
)
SECRET = re.compile(r"\bsk-[A-Za-z0-9_-]{18,}")
PRIVATE_VALUES = {
    "adopt_fixture",
    "retain_baseline",
    "single_previous_workday_match",
    "legacy_ambiguous",
}


def compact(obj):
    return json.dumps(
        obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    )


def digest(obj):
    return hashlib.sha256(compact(obj).encode()).hexdigest()


def file_hash(p):
    with p.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def write(path, obj):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(
        json.dumps(obj, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    )
    tmp.replace(path)


def clean(x):
    if isinstance(x, list):
        return [clean(v) for v in x]
    if isinstance(x, dict):
        out = {
            k: clean(v)
            for k, v in x.items()
            if k.lower() not in HIDDEN and k != "legacy_revision"
        }
        # Undo revision assignments inferred during migration. Never expose the match flag.
        if "legacy_revision" in x:
            out["revision"] = x["legacy_revision"]
        return out
    if isinstance(x, str):
        if x in PRIVATE_VALUES:
            raise ValueError("private simulation value in observation")
        return SECRET.sub("[REDACTED]", x) if "sk-" in x else x
    return x


def date_for(day):
    return (date(2026, 12, 7) + timedelta(days=day // 5 * 7 + day % 5)).isoformat()


def project(d):
    day = (int(d["week"]) - 1) * 5 + WEEK.index(d["date"])
    tasks = []
    for n, a in enumerate(d["activities"], 1):
        obs = a["observations"]
        task = dict(
            task=n, time=a["sim_time"], activity=clean(a["activity"]), events=[]
        )
        tasks.append(task)
        # References are local event IDs, never simulator trace labels.
        ids = {}
        for ev in obs["events"]:
            action = ev["action"]
            if action == "work_order":
                continue
            if action not in {
                "employee_prompt",
                "session_boundary",
                "acknowledgment",
                "call",
                "result",
                "output",
                "memory_written",
            }:
                raise ValueError("unknown public action: " + action)
            ref = f"{n}.{len(ids) + 1}"
            if ev["event_id"] in ids:
                raise ValueError("duplicate event")
            ids[ev["event_id"]] = ref
            row = dict(
                ref=ref,
                time=ev["ts"],
                action=action,
                service=ev["service"],
                args=clean(ev["args"]),
            )
            if action == "result":
                row["call"] = ids[ev["interaction_id"]]
            task["events"].append(row)
        for k in ("email", "logon"):
            values = obs.get("views", {}).get(k, [])
            if values:
                task[k] = [
                    clean({f: v for f, v in x.items() if f != "trace_id"})
                    for x in values
                ]
        if "edit" in obs:
            edit = obs["edit"]
            task["edit"] = clean(
                {k: edit[k] for k in ("surface", "field", "value", "targets")}
            )
    return dict(user=d["employee_id"], day=day, date=date_for(day), tasks=tasks)


def roles(org):
    folder = ROOT / "experiment_schedules" / org / "team"
    path = folder / (
        "finance_institution.json" if org == "finance" else f"{org}_company.json"
    )
    data = json.loads(path.read_text())
    depts = (
        {x["name"]: x for x in data["departments"]} if "departments" in data else data
    )
    return [
        dict(
            department=name,
            abbr=r["abbr"],
            role=r["role_name"],
            responsibilities=r["responsibilities"],
        )
        for name, dep in depts.items()
        for r in dep["roles"]
    ]


def export(org, dest=OUT / "public"):
    base = BUNDLE / org / "person_day_dataset"
    manifest = json.loads((base / "person_day_manifest.json").read_text())
    path = base / "person_day.jsonl"
    dest.mkdir(parents=True, exist_ok=True)
    counts = Counter()
    size = 0
    maximum = 0
    raw_hash = hashlib.sha256()
    with TemporaryDirectory(dir=dest) as temp:
        db = Path(temp) / "events.db"
        con = sqlite3.connect(db)
        con.executescript("""
        CREATE TABLE days(user TEXT, day INTEGER, key TEXT UNIQUE, payload TEXT, sha TEXT,PRIMARY KEY(user,day));
        CREATE TABLE edits(object TEXT, day INTEGER, time TEXT, ref TEXT, content TEXT);
        CREATE INDEX by_object ON edits(object,day,time);
        """)
        with path.open("rb") as f:
            for raw in f:
                raw_hash.update(raw)
                d = json.loads(raw)
                if (
                    d["source_run_id"] != manifest["run_id"]
                    or d["status"] != "complete"
                ):
                    raise ValueError("incomplete or mismatched day")
                ob = project(d)
                text = compact(ob)
                day = ob["day"]
                user = ob["user"]
                if not 0 <= day < 50 or not ob["tasks"]:
                    raise ValueError("invalid calendar")
                counts["days"] += 1
                counts["activities"] += len(ob["tasks"])
                counts["masked_days"] += int("[REDACTED]" in text)
                size += len(text)
                maximum = max(maximum, len(text))
                con.execute(
                    "INSERT INTO days VALUES(?,?,?,?,?)",
                    (user, day, d["person_day_id"], text, digest(ob)),
                )
                for task in ob["tasks"]:
                    counts["events"] += len(task["events"])
                    counts["emails"] += len(task.get("email", []))
                    counts["logons"] += len(task.get("logon", []))
                    counts["prompts"] += sum(
                        e["action"] == "employee_prompt" for e in task["events"]
                    )
                    if "edit" not in task:
                        continue
                    counts["edits"] += 1
                    e = task["edit"]
                    for t in e["targets"]:
                        ref = "W" + digest([org, user, day, task["task"], t["id"]])[:14]
                        item = dict(
                            ref=ref,
                            editor=user,
                            day=day,
                            time=task["time"],
                            object=t["id"],
                            component=e["surface"],
                            revision=t["revision"],
                            field=e["field"],
                            value=e["value"],
                        )
                        con.execute(
                            "INSERT INTO edits VALUES(?,?,?,?,?)",
                            (t["id"], day, task["time"], ref, compact(item)),
                        )
        if (
            raw_hash.hexdigest() != manifest["sha256"]
            or counts["activities"] != manifest["activities"]
        ):
            raise ValueError("source integrity check failed")
        users = con.execute("SELECT user, count(*) FROM days GROUP BY user").fetchall()
        if len(users) != 100 or any(n != 50 for _, n in users):
            raise ValueError("incomplete employee-day coverage")
        con.commit()
        con.close()
        db.replace(dest / f"{org}.db")
    docs = roles(org)
    stats = dict(
        org=org,
        source=raw_hash.hexdigest(),
        run=manifest["run_id"],
        database=file_hash(dest / f"{org}.db"),
        exporter=file_hash(Path(__file__)),
        roles=docs,
        counts=counts,
        characters=size,
        max_chars=maximum,
    )
    write(dest / f"{org}.json", stats)
    print(
        org,
        dict(counts),
        "mean chars",
        round(size / counts["days"]),
        "max",
        maximum,
        flush=True,
    )


class Corpus:
    def __init__(self, org, folder=OUT / "public"):
        self.org = org
        self.meta = json.loads((folder / f"{org}.json").read_text())
        path = folder / f"{org}.db"
        if (
            self.meta["org"] != org
            or file_hash(path) != self.meta["database"]
            or self.meta["exporter"] != file_hash(Path(__file__))
        ):
            raise ValueError("public view changed, rebuild it")
        self.con = sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)
        self.users = [
            v[0]
            for v in self.con.execute("SELECT DISTINCT user FROM days ORDER BY user")
        ]

    def window(self, user, day):
        rows = self.con.execute(
            "SELECT payload FROM days WHERE user=? AND day BETWEEN ? AND ? ORDER BY day",
            (user, max(0, day - WINDOW + 1), day),
        )
        obs = [json.loads(r[0]) for r in rows]
        if len(obs) != min(day + 1, WINDOW) or obs[-1]["day"] != day:
            raise ValueError("incomplete window")
        return obs

    def history(self, obj, day, before):
        rows = self.con.execute(
            """SELECT content FROM edits WHERE object=? AND day BETWEEN ? AND ?
                  AND (day<? OR time<?) ORDER BY day DESC,time DESC,ref""",
            (obj, max(0, day - WINDOW + 1), day, day, before),
        )
        return [json.loads(v) for (v,) in rows]


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--org", choices=ORGS)
    args = parser.parse_args()
    for org in [args.org] if args.org else ORGS:
        export(org)
