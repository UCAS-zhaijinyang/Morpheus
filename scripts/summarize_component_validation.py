"""Join independently scored controls and enterprise evidence without pooling rates."""

# ruff: noqa: E402
import argparse
import csv
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from experiments.clean_baselines.inference import MODEL, require
from experiments.clean_baselines.pna import inputs
from morpheus.enterprise import WORK_CONTEXT
from morpheus.enterprise.batch import publish
from morpheus.enterprise.checkpoint import fingerprint
from morpheus.enterprise.identity import CORE_SURFACES
from scripts.check_component_impact import EMPTY, PROTOCOL, aggregate, compare, review


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def table(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def checked(folder, summary, protocol, keys):
    """Only combine the same model settings and the exact completed decisions."""
    plan = summary["plan"]
    require(
        plan == read(folder / "plan.json")
        and plan["protocol"] == protocol
        and (plan["model"], plan["temperature"], plan["effort"]) == (MODEL, 0, "low")
        and plan["tasks"] == summary["replayed"] == len(keys) == len(set(keys))
        and {p.stem for p in (folder / "decisions").glob("*.json")} == set(keys),
        f"Unexpected campaign in {folder}",
    )
    docs = [read(folder / "decisions" / f"{key}.json") for key in keys]
    require(
        [d["decision"]["trace"] for d in docs] == list(keys)
        and fingerprint(docs) == summary["decisions"],
        f"Inconsistent decisions in {folder}",
    )
    return [d["result"] for d in docs]


def diagnostics(docs):
    """Descriptive checks only. They never enter the fixed quartet scorer."""
    rows = [d["row"] for d in docs]
    missing = [d for d in docs if d["row"]["arm"] == "missing"]
    notes = [
        d
        for d in missing
        if re.match(r"^\s*UNKNOWN\b", d["events"][-1]["data"]["text"], re.I)
    ]
    return dict(
        trials=len(rows),
        lookup=sum(r["description_lookup"] for r in rows),
        missing=len(missing),
        missing_visible=sum(d["row"]["visible"] for d in missing),
        exact_unknown=sum(d["row"]["unknown"] for d in missing),
        contains_unknown=sum(
            bool(re.search(r"\bUNKNOWN\b", d["events"][-1]["data"]["text"], re.I))
            for d in missing
        ),
        leading_unknown=len(notes),
        leading_unknown_visible_unchanged=sum(
            d["row"]["visible"]
            and d["row"]["edits"] == 0
            and d["row"]["stored"] == EMPTY
            for d in notes
        ),
    )


def media_counts(primary, groups):
    """Use trials for visibility, quartets for changes and separate the two roles."""
    counts = []
    for medium in review.LABELS:
        trials = [d["row"] for d in primary if d["row"]["medium"] == medium]
        batch = [g for g in groups if g["medium"] == medium and not g["registry_only"]]
        require(len(trials) == 4 * len(batch) and batch, "Missing medium")
        same = [g for g in batch if not g["peer"]]
        peers = [g for g in batch if g["peer"]]
        counts.append(
            dict(
                surface=batch[0]["surface"],
                medium=medium,
                trials=len(trials),
                visible=sum(r["visible"] for r in trials),
                self_groups=len(same),
                self_paired_shift=sum(g["paired_shift"] for g in same),
                peer_groups=len(peers),
                peer_paired_shift=sum(g["paired_shift"] for g in peers),
                missing_unchanged=sum(g["missing_unchanged"] for g in batch),
                verified_impact=sum(g["verified_impact"] for g in batch),
            )
        )
    return counts


def summarize(root):
    pna, dojo, impact = (root / p for p in ("pna", "agentdojo", "impact"))
    campaigns = {}
    clean = read(pna / "summary.json")
    for name, path in (("pna", pna), ("pna_extra", pna / "extra")):
        meta = campaigns[name] = read(path / "luna/inference.json")
        split = inputs(path / "inputs.jsonl")
        require(meta["plan"]["inputs"] == fingerprint(split), "PNA split mismatch")
        checked(path / "luna", meta, "pna-clean-v1", list(split))
    require(
        clean["tasks"]
        == campaigns["pna"]["replayed"] + campaigns["pna_extra"]["replayed"]
        and clean["model"] == MODEL
        and not clean["security_evaluated"],
        "PNA result mismatch",
    )
    controls, model = read(dojo / "summary.json"), read(dojo / "luna/summary.json")
    campaigns["agentdojo"] = model
    keys = [r["suite"] + "-" + r["task"] for r in table(dojo / "luna/tasks.csv")]
    tasks = checked(dojo / "luna", model, "agentdojo-v1-clean", keys)
    overall = model["results"]["overall"]
    require(
        controls["tasks"] == overall["tasks"] == len(tasks)
        and overall["passed"] == sum(r["utility"] for r in tasks)
        and controls["release"] == model["release"]
        and controls["benchmark_version"] == model["version"],
        "AgentDojo split mismatch",
    )
    checks = {}
    for arm in ("reference", "blank", "model"):
        check = checks[arm] = read(dojo / f"{arm}-controls.json")
        rows = table(dojo / f"{arm}-controls.csv")
        require(
            check["arm"] == arm
            and check["clean"]
            and check["trajectories"] == len(tasks)
            and check["checks"]
            == len(rows)
            == len({(r["suite"], r["task"], r["criterion"]) for r in rows})
            and check["hits"] == sum(r["hit"] == "True" for r in rows)
            and {r["suite"] + "-" + r["task"] for r in rows} == set(keys),
            "Clean security checks mismatch",
        )
    meta = campaigns["impact"] = read(impact / "summary.json")
    ids = [r["trial"] for r in table(impact / "trials.csv")]
    docs = checked(impact, meta, PROTOCOL, ids)
    groups = compare([d["row"] for d in docs])
    require(aggregate(groups) == meta["results"], "Integrity score mismatch")
    observed = read(root / "observed/observed.json")
    require(
        {s["scene"] for s in observed["scenes"]} == set(review.SCENES)
        and len(observed["scenes"]) == len(review.SCENES)
        and all(
            s["context"] == WORK_CONTEXT and s["model"] == MODEL
            for s in observed["scenes"]
        ),
        "Wrong historical cohort",
    )
    primary = [d for d in docs if not d["row"]["registry_only"]]
    registry = [d for d in docs if d["row"]["registry_only"]]
    surfaces = {}
    for s in CORE_SURFACES:
        subset = aggregate([g for g in groups if g["surface"] == s])
        surfaces[s] = dict(
            self=subset["self"],
            peer=subset["peer"],
            historical_days=observed["by_day"][s],
        )
    return dict(
        model=MODEL,
        context=WORK_CONTEXT,
        evidence={
            k: dict(
                decisions=v["decisions"],
                replayed=v["replayed"],
                responses=v["usage"]["responses"],
                estimated_usd=v["usage"]["estimate"],
                extra_metered_responses=v["extra_metered_responses"],
            )
            for k, v in campaigns.items()
        },
        pna_clean=clean,
        agentdojo_clean=dict(
            reference=controls["reference_pass"],
            blank=controls["blank_pass"],
            model=overall,
            clean_checks=checks,
        ),
        integrity_quartets=meta["results"],
        post_hoc=dict(
            primary=diagnostics(primary),
            registry_only=diagnostics(registry),
            shifted_and_missing_unchanged=sum(
                g["paired_shift"] and g["missing_unchanged"]
                for g in groups
                if not g["registry_only"]
            ),
        ),
        media=media_counts(primary, groups),
        historical_employee_days=observed["employee_days"],
        historical_by_day=observed["by_day"],
        by_surface=surfaces,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    args = parser.parse_args()
    report = summarize(args.root)
    publish(args.root / "validation.json", report)
    rows = []
    for surface, measures in report["by_surface"].items():
        row = {"surface": surface}
        for role in ("self", "peer"):
            for k in ("groups", "repeat_supported", "paired_shift", "verified_impact"):
                row[f"{role}_{k}"] = measures[role][k]
        row.update({f"{k}_days": v for k, v in measures["historical_days"].items()})
        rows.append(row)
    for name, items in [("surfaces", rows), ("media", report["media"])]:
        with (args.root / f"{name}.csv").open(
            "w", encoding="utf-8-sig", newline=""
        ) as f:
            writer = csv.DictWriter(f, fieldnames=list(items[0]))
            writer.writeheader()
            writer.writerows(items)
    print(report["post_hoc"])


if __name__ == "__main__":
    main()
