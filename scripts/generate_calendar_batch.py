"""Run the reviewed company calendars against the internal TinyAgent model."""

# ruff: noqa: E402
import argparse
import contextlib
import fcntl
from hashlib import sha256
import io
import json
import math
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import time
import traceback
from urllib.error import HTTPError

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / "src"), str(REPO)]
from morpheus.enterprise.batch import CalendarBatch, publish
from morpheus.enterprise import DEFAULT_ACTIVITY_OUTPUT_LIMIT, DEFAULT_TOOL_BUDGET, WORK_CONTEXT
from morpheus.planning.inputs import positive
from morpheus.enterprise.run import parser, simulate
from morpheus.model import tinyagent
from morpheus.model.experiment import resolve, PRIMARY
from morpheus.enterprise.checkpoint import request_key

SCENES = ("internet", "finance", "ai")
RATES = (
    0.2994,
    0.006,
    1.1976,
)  # historical USD / 1M uncached input, cached input, output
BACKEND = "deepseek-v4.1-flash-1214"


def read(p):
    return json.loads(p.read_text())


def connect(root):
    return sqlite3.connect(root / "meter.sqlite", timeout=45)


def init(root):
    with contextlib.closing(connect(root)) as db, db:
        db.execute("pragma journal_mode=WAL")
        db.executescript("""
        CREATE TABLE IF NOT EXISTS calls (
           id INTEGER PRIMARY KEY, company TEXT, started REAL, finished REAL, reserved REAL,
           http INTEGER, backend TEXT, input INTEGER, output INTEGER, cached INTEGER,
           estimate REAL, charged REAL, request_hash TEXT, error TEXT);
        CREATE TABLE IF NOT EXISTS totals (
           company TEXT PRIMARY KEY, inflight INTEGER DEFAULT 0, attempts INTEGER DEFAULT 0,
           responses INTEGER DEFAULT 0, errors INTEGER DEFAULT 0, input INTEGER DEFAULT 0,
           output INTEGER DEFAULT 0, cached INTEGER DEFAULT 0, reserved REAL DEFAULT 0,
           estimate REAL DEFAULT 0, charged REAL DEFAULT 0, latest REAL, peak INTEGER DEFAULT 0);
        """)
        db.executemany(
            "INSERT OR IGNORE INTO totals(company) VALUES (?)",
            [(org,) for org in SCENES],
        )


class Pause(RuntimeError):
    pass


def stopping(root):
    for flag in ("STOP", "PAUSED"):
        if (root / flag).exists():
            raise Pause(flag)
    if shutil.disk_usage(root).free < 3 * 1024**3:
        publish(root / "PAUSED", {"reason": "storage"})
        raise Pause("storage")


def reserve(root, org, payload):
    stopping(root)
    amount = (
        (len(json.dumps(payload).encode()) + 4096) * RATES[0]
        + (int(payload["max_tokens"]) + 256) * RATES[2]
    ) / 1e6
    digest = request_key(payload["messages"], payload.get("tools"), payload["max_tokens"])
    with contextlib.closing(connect(root)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        cap = read(root / "budget.json")["usd"]
        if cap is not None:
            used = db.execute("SELECT sum(reserved+charged) FROM totals").fetchone()[0]
            if used + amount > cap:
                publish(root / "PAUSED", dict(reason="budget", when=time.time()))
                raise Pause("budget")
        k = db.execute(
            "INSERT INTO calls(company,started,reserved,request_hash) VALUES (?,?,?,?)",
            (org, time.time(), amount, digest),
        ).lastrowid
        db.execute(
            """UPDATE totals SET attempts=attempts+1, inflight=inflight+1,
              peak=max(peak,inflight+1), reserved=reserved+? WHERE company=?""",
            (amount, org),
        )
    return k, amount


def finish(root, org, token, code, model, usage, error):
    k, amount = token
    # A malformed usage object must still release the in-flight reservation.
    usage = usage if isinstance(usage, dict) else {}
    i, o = usage.get("prompt_tokens"), usage.get("completion_tokens")
    details = usage.get("prompt_tokens_details")
    cached = usage.get(
        "prompt_cache_hit_tokens",
        details.get("cached_tokens", 0) if isinstance(details, dict) else 0,
    )
    valid = (
        all(type(x) is int and x >= 0 for x in (i, o, cached))
        and cached <= i
        and (details is None or isinstance(details, dict))
        and type(usage.get("total_tokens")) is int
        and i > 0
        and i + o == usage.get("total_tokens")
    )
    if not valid:
        i = o = cached = 0
    observed = ((i - cached) * RATES[0] + cached * RATES[1] + o * RATES[2]) / 1e6
    charged = (i * RATES[0] + o * RATES[2]) / 1e6 if valid else amount
    success = int(valid and code == 200 and not error and model == BACKEND)
    with contextlib.closing(connect(root)) as db, db:
        now = time.time()
        db.execute(
            """UPDATE calls SET finished=?,http=?,backend=?,input=?,output=?,cached=?,
            estimate=?,charged=?,error=? WHERE id=?""",
            (now, code, model, i, o, cached, observed, charged, error, k),
        )
        db.execute(
            """UPDATE totals SET inflight=inflight-1,reserved=max(0,reserved-?),
           responses=responses+?,errors=errors+?,input=input+?,output=output+?,cached=cached+?,
           estimate=estimate+?, charged=charged+?, latest=? WHERE company=?""",
            (amount, success, 1 - success, i, o, cached, observed, charged, now, org),
        )
    return success


def metered(root, org, raw):
    route = resolve(PRIMARY, "generation")

    @contextlib.contextmanager
    def send(request, **kwargs):
        payload = json.loads(request.data)
        if (
            request.full_url != route.endpoint
            or payload.get("model") != PRIMARY
            or payload.get("reasoning_effort") != "low"
        ):
            raise ValueError("Unexpected generation route or reasoning effort")
        token = reserve(root, org, payload)
        code = model = error = None
        usage = {}
        try:
            with raw(request, **kwargs) as r:
                code = r.status
                body = r.read()
            reply = json.loads(body)
            model = reply.get("model")
            usage = reply.get("usage") or {}
            if not reply.get("choices"):
                raise ValueError("Missing provider choices")
        except HTTPError as e:
            code, error = e.code, "HTTPError"
            if code in (401, 402, 403):
                publish(
                    root / "PAUSED",
                    dict(reason="gateway_" + str(code), when=time.time()),
                )
            raise
        except Exception as e:
            error = type(e).__name__
            raise
        finally:
            ok = finish(root, org, token, code, model, usage, error)
        if not ok:
            publish(root / "PAUSED", dict(reason="model_or_usage", when=time.time()))
            raise Pause("model_or_usage")
        yield io.BytesIO(body)

    return send


def args_for(root, org, settings):
    src = Path(settings["schedules"]) / org
    plan = Path(settings["calendars"][org]["directory"])
    return parser(True).parse_args(
        [
            "--industry",
            org,
            "--profile-dir",
            str(src / "generated_members"),
            "--schedule-dir",
            str(src / "init_schedule"),
            "--output-dir",
            str(root / org / "generation"),
            "--schedule-mode",
            "coordinated",
            "--check-plan",
            str(plan),
            "--weeks",
            "10",
            "--seed",
            "17",
            "--recording",
            "full",
            "--agent-backend",
            "tinyagent",
            "--agent-model",
            PRIMARY,
            "--tool-budget",
            str(settings["tool_budget"]),
            "--activity-output-limit",
            str(settings["activity_output_limit"]),
            "--cases",
            "1000",
        ]
    )


def worker(root, org):
    place = root / org
    settings = read(root / "settings.json")

    def state(name, **extra):
        publish(
            place / "state.json",
            dict(status=name, pid=os.getpid(), updated=time.time(), **extra),
        )

    state("verifying")
    try:
        if (
            tinyagent.harness_text_backend() != "tinyagent"
            or tinyagent.harness_text_provenance(PRIMARY)["agent_provider"]
            != "internal"
        ):
            raise ValueError("Expected live internal TinyAgent")
        spec = settings["calendars"][org]
        manifest = read(Path(spec["directory"]) / "manifest.json")
        if any(
            manifest[k] != spec[k]
            for k in ("activities", "calendar_digest", "resource_digest", "person_days")
        ):
            raise ValueError("Reviewed schedule has changed")
        tinyagent.urlopen = metered(root, org, tinyagent.urlopen)
        args = args_for(root, org, settings)
        batch = CalendarBatch(
            place / "checkpoints", settings["workers"], stop=lambda: stopping(root)
        )
        state("generating")
        directory, meta = simulate(args, horizon=True, batch=batch)
        state("validating", run=str(directory))
        # Check that each intended employee-day has exactly one exported record
        # and one private label, with the same full set of activities as its plan.
        public = directory / "public/person_agent_day.jsonl"
        private = directory / "private/labels.jsonl"
        seen = set()
        count = 0
        with public.open() as days, private.open() as labels:
            for day_line, label_line in zip(days, labels, strict=True):
                a, b = json.loads(day_line), json.loads(label_line)
                key = a["user"], a["day"]
                if key in seen or key != (b["user"], b["day"]) or not a["tasks"]:
                    raise ValueError("Day export mismatch")
                seen.add(key)
                count += len(a["tasks"])
        if (
            len(seen) != 5000
            or count != spec["activities"]
            or meta["committed"] != count
        ):
            raise ValueError("Incomplete export")
        state("completed", run=str(directory), days=len(seen), activities=count)
        return 0
    except Exception as e:
        paused = (root / "PAUSED").exists() or (root / "STOP").exists()
        state("paused" if paused else "failed", error=type(e).__name__)
        if not paused:
            # Avoid dumping remote message bodies, prompts or credentials.
            print(
                type(e).__name__,
                [
                    (Path(f.filename).name, f.lineno, f.name)
                    for f in traceback.extract_tb(e.__traceback__)
                ],
                flush=True,
            )
            if isinstance(e, (ValueError, RuntimeError)) and str(e).startswith(
                (
                    "Model API returned HTTP",
                    "Incomplete model response",
                    "TinyAgent did",
                    "Unexecuted tool",
                    "Unexpected tool",
                    "input drift",
                    "unused model",
                    "Calendar scheduler",
                    "Batch inputs",
                    "Invalid batch",
                    "Reviewed agenda",
                    "Reviewed schedule",
                    "Missing batch",
                )
            ):
                print(str(e)[:120], flush=True)
        return 2 if paused else 1


def prepare_run(args):
    root = args.output.resolve()
    if (root / "settings.json").exists():
        if not args.resume:
            raise ValueError(
                "Existing batch. Use --resume to reuse its validated checkpoints"
            )
        settings = read(root / "settings.json")
        if settings.get("work_context") != WORK_CONTEXT:
            raise ValueError(
                "Batch work context changed. Keep the old checkpoints and use a new "
                "output directory with a newly reviewed calendar."
            )
        if "activity_output_limit" not in settings or (
            args.activity_output_limit is not None
            and args.activity_output_limit != settings["activity_output_limit"]
        ):
            raise ValueError("Batch output limit changed or missing. Use a new output directory.")
        if args.limit_usd is not None:
            publish(root / "budget.json", dict(usd=args.limit_usd or None))
        return
    if args.resume or args.review is None or args.schedules is None:
        raise ValueError(
            "Supply the reviewed calendar and original schedules for a new run"
        )
    review = args.review.resolve()
    data = read(review / "calendar-review.json")["full"]
    settings = dict(
        created=time.time(),
        work_context=WORK_CONTEXT,
        schedules=str(args.schedules.resolve()),
        model=PRIMARY,
        backend=BACKEND,
        workers=args.workers,
        tool_budget=DEFAULT_TOOL_BUDGET,
        activity_output_limit=args.activity_output_limit or DEFAULT_ACTIVITY_OUTPUT_LIMIT,
        reasoning_effort="low",
        planned_cases_per_scene=1000,
        price=RATES,
        calendars={},
    )
    for org in SCENES:
        plan = review / data[org]["dir"]
        m = read(plan / "manifest.json")
        if (
            m["person_days"] != 5000
            or m["industry"] != org
            or m["status"] != "planned"
            or m.get("work_context") != WORK_CONTEXT
            or m["employees"] != 100
            or m["calendar_digest"] != data[org]["calendar_digest"]
            or m["resource_digest"] != data[org]["initial_resources"]
        ):
            raise ValueError("Calendar preflight failed")
        for file, key in [
            ("agenda.jsonl", "calendar_digest"),
            ("resources.json", "resource_digest"),
        ]:
            if sha256((plan / file).read_bytes()).hexdigest() != m[key]:
                raise ValueError("Invalid calendar file digest")
        (root / org).mkdir(exist_ok=True)
        settings["calendars"][org] = {
            "directory": str(plan),
            **{
                k: m[k]
                for k in (
                    "activities",
                    "person_days",
                    "calendar_digest",
                    "resource_digest",
                )
            },
        }
    publish(root / "budget.json", dict(usd=args.limit_usd or None))
    publish(root / "settings.json", settings)


def supervise(args):
    root = args.output.resolve()
    root.mkdir(exist_ok=True, parents=True, mode=0o700)
    with (root / "controller.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        prepare_run(args)
        init(root)
        if args.resume:
            for flag in ("STOP", "PAUSED"):
                (root / flag).unlink(missing_ok=True)
            with contextlib.closing(connect(root)) as db, db:
                # Preserve the upper estimate on requests interrupted before accounting.
                db.execute(
                    "UPDATE calls SET finished=?, error='orphaned',charged=reserved WHERE finished IS NULL",
                    (time.time(),),
                )
                db.execute(
                    "UPDATE totals SET errors=errors+inflight,charged=charged+reserved,reserved=0,inflight=0"
                )
        stopping(root)
        publish(
            root / "controller.json",
            dict(pid=os.getpid(), started=time.time(), running=True),
        )
        children = {}
        for org in SCENES:
            status = root / org / "state.json"
            if status.exists() and read(status).get("status") == "completed":
                continue
            with (root / org / "worker.log").open("a") as log:
                children[org] = subprocess.Popen(
                    [
                        sys.executable,
                        "-B",
                        "-u",
                        str(Path(__file__).resolve()),
                        str(root),
                        "--company",
                        org,
                    ],
                    cwd=REPO,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    pass_fds=(lock.fileno(),),
                )
        # Reap each company independently. Waiting for the first company
        # before checking the others leaves failed workers as zombie PIDs.
        results = {}
        while children:
            for org, child in list(children.items()):
                code = child.poll()
                if code is not None:
                    results[org] = code
                    del children[org]
            if children:
                time.sleep(1)
        publish(
            root / "controller.json",
            dict(pid=os.getpid(), finished=time.time(), running=False, results=results),
        )
        return int(any(results.values()))


def main():
    os.umask(0o077)
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("output", type=Path)
    p.add_argument("--review", type=Path)
    p.add_argument("--schedules", type=Path)
    p.add_argument("--workers", type=int, choices=range(1, 7), default=6)
    p.add_argument(
        "--activity-output-limit",
        type=positive,
        help=f"output tokens per agent turn (new batches: {DEFAULT_ACTIVITY_OUTPUT_LIMIT}, resume: recorded value)",
    )
    p.add_argument(
        "--limit-usd",
        type=float,
        help="Conservative shared local guard, 0 for no local limit",
    )
    p.add_argument("--company", choices=SCENES, help=argparse.SUPPRESS)
    p.add_argument("--resume", action="store_true")
    args = p.parse_args()
    if args.limit_usd is not None and (
        not math.isfinite(args.limit_usd) or args.limit_usd < 0
    ):
        p.error("Budget must be finite and nonnegative")
    if args.company:
        return worker(args.output.resolve(), args.company)
    return supervise(args)


if __name__ == "__main__":
    raise SystemExit(main())
