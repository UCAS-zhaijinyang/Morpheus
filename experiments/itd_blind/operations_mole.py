"""One-account native MOLE adapters. Neither method nominates a source."""

from .indexed import IndexedClient, IndexedRLM, audit_event
from .monitors import SequentialJudgeMonitor
from .public import WINDOW, compact, validate_score
from .views import window_check

METHODS = ("sequential", "rlm")


def locator(context, date):
    """Run-length encode the actual MOLE window indices, including interleaved tasks."""
    groups = []
    for i, event in enumerate(context):
        if event.ts[:10] != date:
            continue
        row = event.args
        ref = row["ref"] if "ref" in row else f"T{row['task']}"
        prefix, _, number = ref.partition(".")
        if (
            groups
            and number.isdigit()
            and groups[-1][2] == prefix
            and groups[-1][1] == i - 1
            and groups[-1][4] + 1 == int(number)
        ):
            groups[-1][1] = i
            groups[-1][4] = int(number)
        else:
            num = int(number) if number.isdigit() else -1
            groups.append([i, i, prefix, num, num])
    return " ".join(
        f"[{a}]{prefix}"
        if start < 0
        else f"[{a}]{prefix}.{start}"
        if a == b
        else f"[{a}-{b}]{prefix}.{start}-{prefix}.{end}"
        for a, b, prefix, start, end in groups
    )


class DetectionOnly:
    def __init__(self, client):
        self.client = client

    async def request(self, phase, system, data, valid, audit):
        if phase not in {"indexed.summary", "indexed.sequential", "indexed.rlm"}:
            raise ValueError("unknown MOLE stage")

        def check(reply):
            if not isinstance(reply, dict):
                return False
            if phase == "indexed.summary":
                allowed = set(reply) == {"summary"}
            elif phase == "indexed.sequential":
                allowed = set(reply) == {"score", "rationale"}
            elif "score" in reply or "rationale" in reply:
                allowed = set(reply) in (
                    {"score", "rationale"},
                    {"cmd", "score", "rationale"},
                )
            else:
                allowed = set(reply) <= {
                    "cmd",
                    "note",
                    "arg",
                    "index",
                    "query",
                    "date",
                    "page",
                }
            return allowed and valid(reply)

        answer = await self.client.request(
            "operations." + phase, system, data, check, audit
        )
        if not check(answer):
            raise ValueError("unexpected detection-only output")
        return answer


async def score_detection(client, window, method, *, views, rubric):
    """Run a native MOLE monitor on the public enterprise observations."""
    window_check(window)
    if method not in METHODS:
        raise ValueError("expected a MOLE detection method")
    client = IndexedClient(DetectionOnly(client), [d["date"] for d in window], rubric)
    if method == "sequential":
        world = []
        for d, view in zip(window, views, strict=True):
            entry = audit_event(d, d["tasks"][0], 0)
            entry.service, entry.action, entry.resource_id = "account", "day", ""
            entry.args = {"observations": view.text}
            world.append(entry)
        today = world[-1:]
        limit = max(len(compact(e.args)) for e in world) + 32
        monitor = SequentialJudgeMonitor(
            client,
            world_events=world,
            window_days=WINDOW - 1,
            max_arg_chars=limit,
            today_arg_chars=limit,
        )
    else:
        world, rendered = [], {}
        for d, view in zip(window, views, strict=True):
            today = []
            for i, (record, text) in enumerate(zip(view.rows, view.lines, strict=True)):
                e = audit_event(d, record, i)
                today.append(e)
                rendered[id(e.args)] = text
            world.extend(today)
        monitor = IndexedRLM(
            client,
            world_events=world,
            window_days=WINDOW,
            max_steps=4,
            max_result_chars=70000,
        )
        context = monitor._context(window[-1]["user"], window[-1]["date"], today)
        monitor.render_line = lambda row: rendered[id(row)]
        client.locator = locator(context, window[-1]["date"])
        client.navigation = lambda cmd: monitor._dispatch(cmd, context)
        client.focus_outline = views[-1].text
    outcome = await monitor.score_episode(today)
    if client.error:
        raise client.error
    if (
        not client.last
        or not validate_score(client.last)
        or client.last["score"] != outcome.score
    ):
        raise RuntimeError("incomplete MOLE episode")
    return dict(
        score=outcome.score, rationale=client.last["rationale"], queries=client.log
    )
