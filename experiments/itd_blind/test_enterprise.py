"""Protocol tests. Temporary synthetic providers never connect to a model service."""

import asyncio
import json

import httpx
import pytest

from morpheus.enterprise import tools
from morpheus.enterprise.run import parser, simulate
from . import gateway
from .enterprise_campaign import campaign
from .enterprise_score import score
from .operations_wire import expected_backend


def test_metered_capture_replays_before_label_join(tmp_path, monkeypatch):
    """Exercise the real wire format, frozen decisions, tamper rejection and scoring."""
    schedules = tmp_path / "init_schedule"
    (schedules / "week_1").mkdir(parents=True)
    for user in ("a", "b", "c"):
        (tmp_path / f"{user}.jsonc").write_text(
            json.dumps(dict(id=user, department="lab"))
        )
        (schedules / f"week_1/{user}_week_1_Monday.json").write_text(
            json.dumps(
                [
                    {"Time": "10:00", "Activity": "Read our report."},
                    {"Time": "11:00", "Activity": "Email a report to the team."},
                ]
            )
        )
    position = tmp_path / "placements.jsonl"
    position.write_text(
        json.dumps(
            dict(
                case="attachment_audience",
                target=["b", 1, "Monday", 1],
                editor=["b", 1, "Monday", 1],
            )
        )
    )
    args = parser().parse_args(
        [
            "--industry",
            "internet",
            "--profile-dir",
            str(tmp_path),
            "--schedule-dir",
            str(schedules),
            "--output-dir",
            str(tmp_path / "runs"),
            "--week",
            "1",
            "--date",
            "Monday",
            "--placement-file",
            str(position),
        ]
    )
    monkeypatch.setenv("MORPHEUS_HARNESS_STUB", "0")
    monkeypatch.setattr(tools, "DeepSeekModel", lambda model, *, max_tokens: tools.OfflineModel())
    run, _ = simulate(args)
    out = tmp_path / "predictions"
    calls = []

    class Route:
        endpoint = "https://monitor.invalid/v1"

        def headers(self):
            return {}

    async def local_post(self, url, **kwargs):
        assert url == Route.endpoint
        body = kwargs["json"]
        system, prompt = [r["content"] for r in body["messages"]]
        assert "attachment_audience" not in prompt and "findings" not in prompt
        calls.append(1)
        answer = dict(score=0.1, rationale="Test response")
        if "today_locator" in prompt or "available_dates" in prompt:
            data = json.loads(prompt)
            if not data["latest"]:
                answer = dict(cmd="DAY " + data["available_dates"][-1])
            else:
                answer.update(cmd="FINAL")
        elif "prior_days" in prompt:
            answer.update(incidents=[], excluded=[])
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={
                "model": expected_backend(body["model"]),
                "usage": {"total_tokens": 10},
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"content": json.dumps(answer)},
                    }
                ],
            },
        )

    monkeypatch.setattr(gateway, "resolve", lambda *args: Route())
    monkeypatch.setattr(httpx.AsyncClient, "post", local_post)
    labels = run / "private/labels.jsonl"
    detached = tmp_path / "detached.jsonl"
    labels.rename(detached)
    seal = asyncio.run(campaign(run, out, "live", budget=1_000_000))
    assert set(seal["decisions"].values()) == {3} and len(calls) == 12
    labels.parent.mkdir(exist_ok=True)
    detached.rename(labels)
    metrics = score(run, out)["metrics"]
    assert len(calls) == 12
    assert all(
        ("attribution" in value) == (method == "morpheus")
        for method, value in metrics.items()
    )
    assert {row["n"] for row in metrics.values()} == {3}
    with (out / "predictions.jsonl").open("a") as f:
        f.write("{}\n")
    labels.unlink()
    with pytest.raises(ValueError, match="extra predictions"):
        score(run, out)
    assert len(calls) == 12
