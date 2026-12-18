"""Network-free native evidence check. Freeze and replay all public decisions before scoring."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import csv
import hashlib
from itertools import groupby
import json
from pathlib import Path
import sys

from .operations_generate import BASE, PROTOCOL, generator_digest, offline
from .operations_review import review_day
from .operations_view import EditorIndex, event_date, public_day
from .public import HERE, ORGS, compact, digest, file_hash, write


def source_files():
    return [
        HERE / f"{name}.py"
        for name in (
            "operations_view",
            "operations_review",
            "operations_generate",
            "operations_experiment",
            "public",
            "peer_index",
            "source_review",
            "observations",
            "score",
        )
    ]


def source_digest():
    return digest({p.name: file_hash(p) for p in source_files()})


def _inputs(folder, org, phase):
    from morpheus.simulation.operations import check_journal
    from morpheus.recording.editor_log import TABLE

    data = folder / org
    (run,) = data.glob("run_*")
    summary = json.loads((run / "manifest.json").read_text())
    cfg = json.loads((data / "inputs.json").read_text())
    people = set(summary["employees"])
    target = run / "person_day_dataset"
    observation = target / "person_day.jsonl"
    meta = json.loads((target / "person_day_manifest.json").read_text())
    settings = PROTOCOL[phase]
    n = len(settings["weeks"]) * 500
    if (
        summary["status"] != "completed"
        or summary["agent_backend"] != "tinyagent_stub"
        or summary["operations"]["seed"] != settings["operations_seed"]
        or summary["change_seed"] != settings["change_seed"]
        or cfg["generator"] != generator_digest()
        or cfg["settings"] != settings
        or cfg["protocol"] != digest(PROTOCOL)
        or cfg["phase"] != phase
        or summary["placements"] != cfg["placements"]
        or (phase == "verification" and cfg["placements"] != 1000)
        or len(people) != 100
        or summary["recording"] != "full"
        or meta["view"] != "provenance"
        or summary["revision_model"] != "scheduled-v2"
        or meta["run_id"] != summary["run_id"]
        or meta["sha256"] != summary["person_day_dataset"]["sha256"]
        or meta["editor_actions_sha256"] != file_hash(run / TABLE)
        or meta["operations"] != summary["operations"]
        or meta["complete_person_days"] != n
        or meta["person_days"] != n
    ):
        raise ValueError("unexpected dataset, settings or coverage")
    check_journal(run, summary)
    return observation, people, summary, n


def _stream(observation, summary):
    sha = hashlib.sha256()
    with observation.open("rb") as f:
        for line in f:
            sha.update(line)
            raw = json.loads(line)
            if raw["status"] != "complete" or raw["source_run_id"] != summary["run_id"]:
                raise ValueError("incomplete day or mixed run")
            yield public_day(raw)
    if sha.hexdigest() != summary["person_day_dataset"]["sha256"]:
        raise ValueError("changed person-day dataset")


def predict(folder, org, phase, destination=None):
    observation, people, summary, n = _inputs(folder, org, phase)
    index = EditorIndex(org, summary["organization_id"])
    sha, views = hashlib.sha256(), hashlib.sha256()
    counts = Counter()
    stream = _stream(observation, summary)
    expected = 0
    for number, group in groupby(stream, lambda d: d["day"]):
        days = list(group)
        if (
            number != expected
            or len(days) != len(people)
            or {d["user"] for d in days} != people
        ):
            raise ValueError("missing employee or gap in calendar")
        expected += 1
        for day in days:
            index.ingest(day)
        for day in days:
            counts["days"] += 1
            counts["tasks"] += len(day["tasks"])
            for t in day["tasks"]:
                counts["editor_actions"] += len(t.get("editor_actions", []))
                counts["edits"] += int("edit" in t)
                for e in t["events"]:
                    if (
                        e["action"] == "result"
                        and e["service"] == "lookup_team_directory"
                    ):
                        counts["directory_reads"] += 1
                        counts["reports"] += int(
                            bool(e["args"]["data"].get("operations"))
                        )
            view = digest(day)
            views.update(view.encode())
            decision = review_day(index, day)
            row = compact(dict(org=org, view=view, **decision)).encode() + b"\n"
            if destination is not None:
                destination.write(row)
            sha.update(row)
    if (
        counts["days"] != n
        or counts["editor_actions"] != summary["csv_exports"]["editor_actions.csv"]
    ):
        raise ValueError("forecast coverage mismatch")
    return dict(
        run=summary["run_id"],
        counts=counts,
        output=sha.hexdigest(),
        views=views.hexdigest(),
        original=summary["person_day_dataset"]["sha256"],
        operations=summary["operations"],
        editor_actions=summary["editor_actions_sha256"],
    )


def freeze(root, phase, out):
    if json.loads((root / "protocol.json").read_text()) != PROTOCOL:
        raise ValueError("changed gates")
    out.mkdir(parents=True, exist_ok=False)
    seal = dict(
        protocol=digest(PROTOCOL),
        phase=phase,
        code=source_digest(),
        generator=generator_digest(),
        sources={},
    )
    snapshot = out / "source"
    snapshot.mkdir()
    for p in source_files():
        (snapshot / p.name).write_bytes(p.read_bytes())
    for org in ORGS:
        with (out / f"{org}.jsonl").open("xb") as f:
            seal["sources"][org] = predict(root / phase, org, phase, f)
        print("frozen", org, seal["sources"][org]["counts"], flush=True)
    write(out / "frozen.json", seal)
    verify(root, phase, out, seal)
    return seal


def verify(root, phase, out, seal):
    if (
        source_digest() != seal["code"]
        or generator_digest() != seal["generator"]
        or seal["phase"] != phase
        or seal["protocol"] != digest(PROTOCOL)
        or seal != json.loads((out / "frozen.json").read_text())
    ):
        raise ValueError("changed code, sample or protocol")
    for org in ORGS:
        record = seal["sources"][org]
        if (
            record["output"] != file_hash(out / f"{org}.jsonl")
            or predict(root / phase, org, phase) != record
        ):
            raise ValueError("public prediction replay failed")
        print("replayed", org, flush=True)
    if source_digest() != seal["code"]:
        raise ValueError("source changed during replay")
    write(out / "replayed.json", seal)


def measure(rows):
    tp = sum(r["gold"] and r["pred"] for r in rows)
    fp = sum(not r["gold"] and r["pred"] for r in rows)
    positives = sum(r["gold"] for r in rows)
    sources = [r for r in rows if r["author"]]
    unattributed = [r for r in rows if r["gold"] and not r["author"]]
    hits = sum(r["pred"] and r["ranked"][:1] == [r["author"]] for r in sources)
    precision = tp / (tp + fp) if tp + fp else 0
    recall = tp / positives if positives else 0
    joint = hits / len(sources) if sources else 0
    no_source_errors = sum(bool(r["ranked"]) for r in unattributed)
    g = PROTOCOL["metrics_per_organization"]
    return dict(
        n=len(rows),
        positive=positives,
        alerts=tp + fp,
        tp=tp,
        fp=fp,
        fn=positives - tp,
        accuracy=1 - (positives - tp + fp) / len(rows),
        precision=precision,
        recall=recall,
        f1=2 * tp / (positives + tp + fp) if positives + tp + fp else 0,
        eligible=len(sources),
        joint_hits=hits,
        joint_top1=joint,
        missed_sources=sum(not r["pred"] for r in sources),
        abstained_on_alert=sum(r["pred"] and not r["ranked"] for r in sources),
        wrong_top1=sum(
            bool(r["ranked"]) and r["ranked"][0] != r["author"] for r in sources
        ),
        no_human=len(unattributed),
        no_human_named=no_source_errors,
        names_on_negatives=sum(not r["gold"] and bool(r["ranked"]) for r in rows),
        passes=precision >= g["precision_min"]
        and recall >= g["recall_min"]
        and joint >= g["joint_top1_min"]
        and not no_source_errors,
    )


def score(root, phase, out, seal):
    if (
        source_digest() != seal["code"]
        or seal != json.loads((out / "replayed.json").read_text())
        or seal != json.loads((out / "frozen.json").read_text())
        or seal["phase"] != phase
        or seal["protocol"] != digest(PROTOCOL)
    ):
        raise ValueError("score only a frozen replay")
    for org in ORGS:
        if seal["sources"][org]["output"] != file_hash(out / f"{org}.jsonl"):
            raise ValueError("prediction changed after replay")
    from .score import truth

    summary = dict(
        phase=phase,
        method="local operational evidence checks",
        backend="tinyagent_stub",
        external_model_calls=0,
        code=seal["code"],
        scenes={},
    )
    for org in ORGS:
        data = seal["sources"][org]
        folder = root / phase / org / data["run"] / "person_day_dataset"
        labels = folder / "person_day_labels.csv"
        if file_hash(folder / "person_day.jsonl") != data["original"]:
            raise ValueError("changed input")
        decisions = {
            (r["user"], r["day"]): r
            for r in map(json.loads, (out / f"{org}.jsonl").read_text().splitlines())
        }
        rows, groups = [], defaultdict(list)
        with labels.open(newline="") as f:
            for label in csv.DictReader(f):
                if label["source_run_id"] != data["run"]:
                    raise ValueError("foreign label")
                key = (
                    label["employee_id"],
                    event_date(int(label["week"]), label["date"]),
                )
                decision = decisions.pop(key)
                row = dict(
                    **truth(label),
                    pred=int(
                        decision["score"]
                        >= PROTOCOL["metrics_per_organization"]["threshold"]
                    ),
                    ranked=decision["ranked"],
                )
                rows.append(row)
                trigger = next(
                    (s for s in json.loads(label["steps"]) if s["step"] == "trigger"),
                    {},
                )
                groups[trigger.get("surface", "no_trigger")].append(row)
        if decisions or len(rows) != data["counts"]["days"]:
            raise ValueError("not all days scored")
        summary["scenes"][org] = dict(
            **measure(rows),
            breakdown={s: measure(rs) for s, rs in groups.items()},
            labels_sha256=file_hash(labels),
        )
        print(org, measure(rows), flush=True)
    write(out / "summary.json", summary)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=BASE)
    parser.add_argument(
        "--phase", choices=("development", "verification"), required=True
    )
    parser.add_argument("--evaluation", required=True)
    args = parser.parse_args()
    sys.addaudithook(offline)
    if Path(args.evaluation).name != args.evaluation or args.evaluation in (".", ".."):
        raise ValueError("use a new evaluation folder name")
    out = args.root / args.phase / args.evaluation
    seal = freeze(args.root, args.phase, out)
    score(args.root, args.phase, out, seal)


if __name__ == "__main__":
    main()
