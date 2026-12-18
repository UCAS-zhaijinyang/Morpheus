"""Native campaigns cannot score interface stubs or expose attribution on MOLE."""

import asyncio
import csv
import pytest

from . import operations_campaign as campaign, operations_evaluate as scorer
from .public import METHODS, ORGS, WEEK, compact, digest, file_hash, write


def _public(tmp_path, fixture=True):
    release = tmp_path / "public"
    release.mkdir()
    scenes = {}
    for org in ORGS:
        source = release / f"{org}.jsonl"
        source.write_text("{}\n")
        scenes[org] = dict(
            org=org,
            organization=org,
            run="run_" + org,
            days=5000,
            employees=100,
            backend="tinyagent_stub" if fixture else "tinyagent",
            generation_model=None if fixture else "mock",
            observations=file_hash(source),
        )
    write(
        release / "release.json",
        dict(fixture=fixture, schema="department-operations-v3", scenes=scenes),
    )
    return release


def test_cost_and_method_boundaries(tmp_path):
    release = _public(tmp_path)
    out = tmp_path / "trial"
    with pytest.raises(ValueError, match="positive integer"):
        asyncio.run(campaign.run(release, out, mode="live"))
    with pytest.raises(ValueError, match="non-fixture"):
        asyncio.run(campaign.run(release, out, mode="live", budget=1000))
    assert not out.exists()
    out.mkdir()
    write(out / "config.json", campaign.configuration(release, "unused", check=True))
    with pytest.raises(ValueError, match="non-fixture"):
        scorer.evaluate(release, out, {})
    for k in ("ranked", "source", "author", "candidates", "attribution"):
        for method in ("sequential", "rlm"):
            with pytest.raises(ValueError, match="only a detection"):
                campaign.valid_result(
                    method, dict(score=0.61, rationale="x", queries=[1], **{k: []})
                )
    with pytest.raises(ValueError, match="nomination"):
        campaign.valid_result(
            "morpheus",
            dict(
                score=0.19, rationale="x", queries=[1], check="supported", ranked=["u"]
            ),
        )
    (release / "labels.csv").write_text("unexpected table")
    with pytest.raises(ValueError, match="public release"):
        campaign.configuration(release, "unused", check=True)


def test_binary_targets_for_mole_joint_denominator_for_morpheus():
    refs = [
        dict(gold=1, author="alice"),
        dict(gold=1, author="bob"),
        dict(gold=1, author="carol"),
        dict(gold=1, author=None),
        dict(gold=0, author=None),
    ]
    predictions = [(0.6, ["alice"]), (0.8, []), (0.1, []), (0.6, []), (0.2, [])]
    for method in METHODS:
        rows = [
            scorer.attach(
                method, dict(org="one", user=str(i), day=0, score=s, ranked=r), ref
            )
            for i, (ref, (s, r)) in enumerate(zip(refs, predictions, strict=True))
        ]
        metrics = scorer.summarize(method, rows)
        assert metrics["recall"] == 0.75
        if method == "morpheus":
            assert metrics["attribution"] == dict(
                eligible=3,
                joint_hits=1,
                joint_top1=1 / 3,
                missed=1,
                abstained_on_alert=1,
                wrong_top1=0,
                no_human=1,
                no_human_named=0,
                names_on_negatives=0,
            )
        else:
            assert "attribution" not in metrics and "alice" not in compact(rows)
            assert all("ranked" not in r and "author" not in r for r in rows)


def test_score_full_shape_rejects_incomplete_or_replaced_run(tmp_path, monkeypatch):
    # Compact synthetic test artifacts only. No model, cache or experimental data is used.
    release = _public(tmp_path, fixture=False)
    out = tmp_path / "fake"
    out.mkdir()
    cfg = campaign.configuration(release, campaign.MODEL)
    write(out / "config.json", cfg)
    seals, paths = {}, {}
    for org in ORGS:
        p = out / org
        p.mkdir()
        paths[org] = tmp_path / f"{org}.csv"
        (p / "requests.jsonl").write_text("")
        (p / "responses.jsonl").write_text("")
        with (
            (p / "predictions.jsonl").open("w") as dest,
            paths[org].open("w", newline="") as gold,
        ):
            writer = csv.DictWriter(
                gold,
                fieldnames=[
                    "employee_id",
                    "week",
                    "date",
                    "steps",
                    "source_run_id",
                    "status",
                ],
            )
            writer.writeheader()
            for day in range(50):
                for u in range(100):
                    employee = f"e{u}"
                    author = "other" if u == 1 else None
                    steps = (
                        [
                            dict(
                                step="trigger",
                                result="completed",
                                actor_id=author,
                                actor_relation="colleague",
                            )
                        ]
                        if author
                        else []
                    )
                    writer.writerow(
                        dict(
                            employee_id=employee,
                            week=1 + day // 5,
                            date=WEEK[day % 5],
                            steps=compact(steps),
                            source_run_id="run_" + org,
                            status="completed" if steps else "ordinary",
                        )
                    )
                    for m in METHODS:
                        row = dict(
                            org=org,
                            user=employee,
                            day=day,
                            method=m,
                            view="fixture",
                            score=0.53 if author else 0.42,
                            rationale="fixture",
                            queries=[1],
                        )
                        if m == "morpheus":
                            row.update(
                                ranked=[author] if author else [],
                                check="supported" if author else "no_nomination",
                            )
                        dest.write(compact(row) + "\n")
        seals[org] = campaign.receipt(p, cfg, org)
        write(p / "frozen.json", seals[org])
        write(p / "replayed.json", seals[org])
    write(out / "verified.json", dict(config=digest(cfg), scenes=seals))
    # Fabricated seals with no response capture must be rejected before evaluation.
    with pytest.raises((ValueError, KeyError)):
        scorer.evaluate(release, out, {})

    async def simulated_replay(release_path, folder, mode, model):
        assert mode == "replay" and model == cfg["model"]
        return dict(config=digest(cfg), scenes=seals)

    monkeypatch.setattr(scorer, "run", simulated_replay)
    # Only exercise manifest/denominator handling with these synthetic rows.
    report = scorer.evaluate(release, out, paths)
    assert report["pooled"]["morpheus"]["attribution"]["eligible"] == 150
    for m in ("sequential", "rlm"):
        assert report["pooled"][m]["n"] == 15000
        assert "attribution" not in report["pooled"][m]
    paths["ai"].write_text(paths["ai"].read_text().replace("run_ai", "foreign", 1))
    with pytest.raises(ValueError, match="foreign run"):
        scorer.evaluate(release, out, paths)
    (out / "ai/predictions.jsonl").write_text("")
    with pytest.raises(ValueError, match="replay mismatch"):
        scorer.evaluate(release, out, {})
