"""Aggregate only non-identifying checks. Keep response, employee and decision files local."""

import json

from observations import OUT, ORG


def read(name):
    return json.loads((OUT / name).read_text())


def report():
    checks = read("checks.json")
    comparison = read("legacy_comparison.json")
    inputs = {org: read(f"{org}/preflight.json") for org in ORG}
    for org, r in inputs.items():
        if (
            r["backend"] != "symbolic"
            or r["run"] != checks[org]["run"]
            or r["days"] != 5000
            or r["activities"] != checks[org]["counts"]["activities"]
            or checks[org]["failed_source_checks"]
            or checks[org]["counts"]["ambiguous"]
        ):
            raise ValueError("incomplete or mismatched validation")
        if sum(comparison["rule"][org].values()) != r["days"]:
            raise ValueError("incomplete legacy replay")
    for row in comparison["rule"].values():
        tp, fp, fn = row["tp"], row["fp"], row["fn"]
        row.update(precision=tp / (tp + fp), recall=tp / (tp + fn), f1=2 * tp / (2 * tp + fp + fn))
    record = dict(
        scope="scheduled-v2 symbolic generation and public source checks only",
        change_seed=17,
        definitions=dict(
            receipt="receipt differs from order",
            chain="same current input, call argument and receipt value",
            scoped="chain without an applicable change ticket",
            exact_source="unique public path checked offline against employee, trigger, component and originating edit or prompt",
            mixed_ledgers="identical complete v1 projections observed under both day labels",
        ),
        source_checks=checks,
        frozen_v1_projection_on_v2=comparison,
        model_input_preflight=inputs,
    )
    smoke = OUT / "interface_smoke/summary.json"
    if smoke.exists():
        record["interface_only"] = read("interface_smoke/summary.json")
    (OUT / "itd_v2_validation.json").write_text(json.dumps(record, indent=2) + "\n")
    print(comparison["rule"]["total"])


if __name__ == "__main__":
    report()
