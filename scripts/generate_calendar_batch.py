"""Run the reviewed company calendars with a single pinned TinyAgent model."""

# ruff: noqa: E402
import argparse
import contextlib
import fcntl
from hashlib import sha256
from http.client import IncompleteRead, RemoteDisconnected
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
from ssl import SSLCertVerificationError, SSLEOFError
from urllib.error import HTTPError, URLError

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / "src"), str(REPO)]
from morpheus.enterprise.batch import (
    DEFAULT_WORKERS,
    MAX_WORKERS,
    CalendarBatch,
    checked_workers,
    publish,
    snapshot,
)
from morpheus.enterprise import (
    DEFAULT_ACTIVITY_OUTPUT_LIMIT,
    DEFAULT_TOOL_BUDGET,
    WORK_CONTEXT,
    brief,
)
from morpheus.planning.inputs import positive
from morpheus.enterprise.run import parser, prepare, simulate
from morpheus.enterprise.project_trials import (
    PROJECT_GROUP,
    PROJECT_PROTOCOL,
    project_coverage,
)
from morpheus.enterprise.trials import (
    LEGACY_PROTOCOL,
    PROTOCOL,
    add_arguments,
    trial_flags,
)
from morpheus.model import tinyagent
from morpheus.model.stream import RelayEventError, RelayOutputLimit, read_relay_response
from morpheus.model.experiment import resolve, PRIMARY
from morpheus.enterprise.checkpoint import fingerprint, request_key

SCENES = ("internet", "finance", "ai")
RATES = (
    0.2994,
    0.006,
    1.1976,
)  # historical USD / 1M uncached input, cached input, output
BACKEND = "deepseek-v4.1-flash-1214"


# Stable group USD per million input, cache read and output tokens.
# Keep one model per checkpoint tree, meter and worker process.
EXTERNAL_RATES = {
    "glm-5.3-flash": (0.0602409639, 0.0173192771, 0.2108433735),
    "gpt-6-luna": (0.02, 0.002, 0.10),
    "gemini-3.5-flash-lite": (0.045, 0.0045, 0.3749985),
}


def profile(model):
    if model == PRIMARY:
        return BACKEND, RATES, SCENES
    if model not in EXTERNAL_RATES:
        raise ValueError("Unsupported batch model")
    return model, EXTERNAL_RATES[model], ("internet",)


def read(p):
    return json.loads(p.read_text())


def connect(root):
    return sqlite3.connect(root / "meter.sqlite", timeout=45)


def init(root, scenes=SCENES):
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
            [(org,) for org in scenes],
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


def reserve(root, org, payload, rates=RATES):
    stopping(root)
    amount = (
        (len(json.dumps(payload).encode()) + 4096) * rates[0]
        + (int(payload["max_tokens"]) + 256) * rates[2]
    ) / 1e6
    digest = request_key(
        payload["messages"], payload.get("tools"), payload["max_tokens"]
    )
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


def finish(root, org, token, code, model, usage, error, rates=RATES, backend=BACKEND):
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
    observed = ((i - cached) * rates[0] + cached * rates[1] + o * rates[2]) / 1e6
    charged = (i * rates[0] + o * rates[2]) / 1e6 if valid else amount
    success = int(
        valid
        and code == 200
        and not error
        and isinstance(model, str)
        and model.casefold() == backend.casefold()
    )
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


def bad_request_category(exc, *, luna_followup=False):
    """Retain a coarse diagnostic only. A gateway may echo credentials or prompts."""
    try:
        body = json.loads(exc.read(8192))
    except (ValueError, OSError, IncompleteRead, RecursionError):
        return "unclassified"
    error = body.get("error", body) if isinstance(body, dict) else {}
    if not isinstance(error, dict):
        return "unclassified"
    fields = " ".join(
        v.lower()
        for k in ("type", "code", "param", "message")
        if isinstance(v := error.get(k), str)
    )
    for category, terms in (
        (
            "policy",
            (
                "content_filter",
                "content_policy",
                "safety",
                "moderation",
                "policy",
                "sensitive",
                "blocked",
                "refusal",
            ),
        ),
        (
            "context",
            (
                "context_length",
                "context length",
                "too many tokens",
                "token limit",
                "context window",
                "too long",
                "too large",
            ),
        ),
        ("tools", ("tool_call", "tool call", "function_call", "tool message")),
        (
            "access",
            (
                "quota",
                "billing",
                "api key",
                "api_key",
                "permission",
                "authentication",
                "unauthorized",
                "forbidden",
                "balance",
            ),
        ),
    ):
        if any(term in fields for term in terms):
            return category
    # A follow-up with model-generated history can be rebuilt from a clean
    # simulation snapshot. An explicitly rejected configuration cannot.
    param = error.get("param")
    if (
        luna_followup
        and isinstance(param, str)
        and (param == "messages" or param.startswith(("messages[", "messages.")))
    ):
        return "followup"
    if error.get("param") or any(
        term in fields for term in ("invalid parameter", "unsupported", "required")
    ):
        return "parameter"
    if any(
        term in fields for term in ("upstream", "timeout", "overloaded", "server_error")
    ):
        return "upstream"
    if (
        error.get("type") in ("invalid_request", "invalid_request_error")
        and error.get("code") in (None, "", "invalid_request", "invalid_request_error")
        and isinstance(error.get("message", ""), str)
        and error.get("message", "").strip().lower().rstrip(".")
        in ("", "invalid request", "bad request", "invalid_request_error")
    ):
        return "generic"
    if "invalid_request" in fields:
        return "followup" if luna_followup else "parameter"
    return "unclassified"


def gateway_denial(exc):
    """Keep only a fixed category, even when the relay echoes the prompt or key."""
    try:
        body = json.loads(exc.read(8192))
    except (ValueError, OSError, IncompleteRead, RecursionError):
        return "unclassified"
    error = body.get("error", body) if isinstance(body, dict) else {}
    if not isinstance(error, dict):
        return "unclassified"
    fields = " ".join(
        value.casefold().replace("_", " ")
        for key in ("type", "code", "message")
        if isinstance(value := error.get(key), str)
    )
    for category, hints in (
        (
            "credit",
            (
                "insufficient quota",
                "insufficient user quota",
                "insufficient balance",
                "insufficient credit",
                "insufficient funds",
                "quota exhausted",
                "余额不足",
                "额度不足",
                "预扣费失败",
            ),
        ),
        (
            "policy",
            (
                "policy",
                "content filter",
                "moderation",
                "safety",
                "blocked",
                "refusal",
                "内容安全",
                "敏感",
                "违规",
            ),
        ),
        (
            "access",
            (
                "api key",
                "authentication",
                "unauthorized",
                "permission",
                "invalid token",
                "denied",
                "forbidden",
                "quota",
                "credit",
                "billing",
                "balance",
                "无权",
                "权限",
                "令牌",
                "额度",
                "余额",
            ),
        ),
        ("rate", ("rate limit", "too many requests", "too many concurrent", "限流")),
        ("service", ("service unavailable", "overloaded", "upstream timeout")),
    ):
        if any(hint in fields for hint in hints):
            return category
    return "unclassified"


def rejection_reason(exc):
    """Expose only a fixed reason code, never provider-supplied text."""
    if isinstance(exc, (json.JSONDecodeError, UnicodeDecodeError)):
        return "relay_encoding"
    return {
        "Unexpected external model identity": "relay_model",
        "Unexpected relay response ID": "relay_identity",
        "Missing relay usage": "relay_missing_usage",
        "Invalid relay usage": "relay_usage",
        "Invalid relay cache usage": "relay_cache_usage",
        "Conflicting relay usage": "relay_usage_conflict",
        "Relay stream error event": "relay_error_event",
        "Incomplete relay stream decision": "relay_incomplete",
        "Missing provider choices": "relay_missing_choice",
    }.get(str(exc), "relay_format")


def record_rejection(root, reason, token, streaming, *, diagnostic=None):
    # Keep the first validation failure. Other in-flight requests can finish
    # after a stop, and must not conceal an authentication or budget pause.
    record = dict(
        reason=reason, when=time.time(), request_id=token[0], stream=streaming
    )
    if diagnostic:
        record["detail"] = diagnostic
    if not (root / "PAUSED").exists() and not (root / "STOP").exists():
        publish(root / "PAUSED", record)
    print(f"Rejected reply {token[0]}: {reason}, stream={streaming}", flush=True)


class RejectedFollowup(RuntimeError):
    """A rejected Luna follow-up. Never retry the same history or whole calendar."""


class RejectedDraft(tinyagent.RelayTurnRejected):
    """Discard the draft without dispatching or checkpointing the rejected reply."""

    def __init__(self, root, token, streaming, total_tokens=None):
        super().__init__(total_tokens)
        self.root, self.token, self.streaming = root, token, streaming

    def pause(self):
        record_rejection(self.root, "relay_output_limit", self.token, self.streaming)


def metered(root, org, raw, selected=PRIMARY):
    route = resolve(selected, "generation")
    backend, rates, scenes = profile(selected)
    external = selected in EXTERNAL_RATES
    if org not in scenes:
        raise ValueError("Unexpected company for model")

    @contextlib.contextmanager
    def send(request, **kwargs):
        payload = json.loads(request.data)
        if (
            request.full_url != route.endpoint
            or payload.get("model") != selected
            or request.get_header("Authorization") != route.headers()["Authorization"]
            or payload.get("temperature") != 0
            or payload.get("reasoning_effort") != "low"
        ):
            raise ValueError("Unexpected generation route or reasoning effort")
        token = reserve(root, org, payload, rates)
        code = model = error = None
        usage = {}
        try:
            with raw(request, **kwargs) as r:
                code = r.status
                if external:
                    reply = read_relay_response(r, selected, payload["max_tokens"])
                    body = json.dumps(reply).encode()
                else:
                    body = r.read()
                    reply = json.loads(body)
            model = reply.get("model")
            usage = reply.get("usage") or {}
            if not reply.get("choices"):
                raise ValueError("Missing provider choices")
        except HTTPError as e:
            code, error = e.code, "HTTPError"
            if external and code == 400:
                followup = selected == "gpt-6-luna" and any(
                    msg.get("role") == "tool" for msg in payload["messages"]
                )
                error = "HTTP400_" + bad_request_category(e, luna_followup=followup)
                e.relay_category = error
                print(error, flush=True)
                if error == "HTTP400_followup":
                    e.close()
                    print(f"Rejected follow-up request {token[0]}", flush=True)
                    raise RejectedFollowup("Model API returned HTTP 400") from None
            if code in (401, 402, 403):
                info = dict(
                    reason="gateway_" + str(code), when=time.time(), request_id=token[0]
                )
                if external and code == 403:
                    info["category"] = gateway_denial(e)
                    retry_after = e.headers.get("Retry-After") if e.headers else None
                    if retry_after is not None:
                        # Do not shorten an unknown or date-form provider cooldown.
                        value = retry_after.strip()
                        info["retry_after"] = (
                            int(value)
                            if value.isascii() and value.isdigit() and len(value) <= 9
                            else None
                        )
                    error = "HTTP403_" + info["category"]
                if not (root / "PAUSED").exists() and not (root / "STOP").exists():
                    publish(root / "PAUSED", info)
            raise
        except RelayOutputLimit as e:
            model, usage, error = selected, e.usage, "relay_output_limit"
            if code != 200:
                record_rejection(root, error, token, bool(payload.get("stream")))
                raise
            print(
                f"Discarded reply {token[0]}: {usage['completion_tokens']} "
                f"output tokens exceed {payload['max_tokens']}",
                flush=True,
            )
            raise RejectedDraft(
                root, token, bool(payload.get("stream")), usage["total_tokens"]
            ) from None
        except SSLCertVerificationError as e:
            # This TLS failure also inherits ValueError. It is not a bad
            # relay payload, even if the transport didn't wrap it in URLError.
            error = type(e).__name__
            raise
        except ValueError as e:
            error = rejection_reason(e) if external else "model_or_usage"
            record_rejection(
                root,
                error,
                token,
                bool(payload.get("stream")),
                diagnostic=e.diagnostic if isinstance(e, RelayEventError) else None,
            )
            raise
        except Exception as e:
            error = type(getattr(e, "reason", e)).__name__
            raise
        finally:
            ok = finish(root, org, token, code, model, usage, error, rates, backend)
        if not ok:
            reason = "relay_model" if external else "model_or_usage"
            record_rejection(root, reason, token, bool(payload.get("stream")))
            raise Pause(reason)
        yield io.BytesIO(body)

    if not external:
        return send

    @contextlib.contextmanager
    def retry(request, **kwargs):
        # RemoteDisconnected subclasses ConnectionResetError. Let TinyAgent
        # switch to streaming on the first lost reply, not after six JSON calls.
        # Only retry a broken stream from its beginning. Never join fragments
        # across attempts or retry errors raised by the caller after yield.
        streaming = bool(json.loads(request.data).get("stream"))
        with contextlib.ExitStack() as stack:
            for attempt in range(6):
                try:
                    body = stack.enter_context(send(request, **kwargs))
                    break
                except HTTPError as exc:
                    if (
                        selected != "gpt-6-luna"
                        or attempt != 0
                        or exc.code != 400
                        or getattr(exc, "relay_category", None) != "HTTP400_generic"
                    ):
                        raise
                    # Reuse this exact serialized decision once. The failed
                    # attempt is metered and cannot have dispatched any tools.
                    exc.close()
                    stopping(root)
                    time.sleep(2)
                except (
                    URLError,
                    SSLEOFError,
                    ConnectionResetError,
                    IncompleteRead,
                    TimeoutError,
                ) as exc:
                    cause = getattr(exc, "reason", exc)
                    if isinstance(
                        cause, (RemoteDisconnected, IncompleteRead, TimeoutError)
                    ):
                        if not streaming or attempt >= 1:
                            if cause is not exc:
                                raise cause from exc
                            raise
                    elif (
                        not isinstance(cause, (SSLEOFError, ConnectionResetError))
                        or attempt == 5
                    ):
                        raise
                    stopping(root)
                    time.sleep(min(2**attempt, 10))
            yield body

    return retry


class RelayCalendarBatch(CalendarBatch):
    """Recover one isolated draft after a dropped or over-limit reply."""

    def __init__(self, *args, on_drain=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.on_drain = on_drain

    def day(self, *args, **kwargs):
        try:
            return super().day(*args, **kwargs)
        except tinyagent.RelayUnavailable:
            # The executor still owns other drafts. Signal the failed ordered
            # slot before waiting for those threads, without authorizing a restart.
            if self.on_drain:
                self.on_drain()
            raise

    def propose(self, company, space, slot, trace, jobs, args, path):
        # Each attempt must start at the same business state, including drafts
        # inherited from this project. Never reuse mutations from a failed run.
        delays = (5, 15)
        rebuilt = False
        for attempt in range(len(delays) + 1):
            self.stop()
            view = snapshot(company, space)
            try:
                return super().propose(*view, slot, trace, jobs, args, path)
            except (tinyagent.RelayUnavailable, RejectedDraft, RejectedFollowup) as exc:
                if attempt == len(delays) or (
                    isinstance(exc, RejectedFollowup) and rebuilt
                ):
                    if isinstance(exc, RejectedDraft):
                        exc.pause()
                    else:
                        print(
                            f"{type(exc).__name__}: retries exhausted for {trace}",
                            flush=True,
                        )
                    raise
                if isinstance(exc, RejectedFollowup):
                    rebuilt = True
                self.stop()
                print(
                    f"{type(exc).__name__}: retrying uncommitted {trace} "
                    f"({attempt + 1}/{len(delays)}) after {delays[attempt]}s",
                    flush=True,
                )
                for _ in range(delays[attempt]):
                    time.sleep(1)
                    self.stop()


def brief_version(record):
    """An absent field means the original employee prompt, including old runs."""
    if "evidence_brief" not in record:
        return None
    if record["evidence_brief"] != brief.VERSION:
        raise ValueError("Unknown evidence brief version")
    return record["evidence_brief"]


def check_brief_calendar(manifest):
    if (
        manifest.get("schedule_mode") != "matrix"
        or manifest.get("schedule_version") != "matrix-v2"
        or manifest.get("recording") != "full"
    ):
        raise ValueError("Evidence briefs require a full matrix-v2 calendar")


def check_brief_state(place, version):
    path = place / "state.json"
    if path.is_file() and brief_version(read(path)) != version:
        raise ValueError("Evidence brief differs from saved worker state")


def args_for(root, org, settings, *, preflight=False):
    version = brief_version(settings)
    if version and settings["calendars"][org].get("schedule_mode") != "matrix":
        raise ValueError("Evidence briefs require a full matrix-v2 calendar")
    group = settings.get("trial_surface")
    protocol = settings.get("experiment_protocol", LEGACY_PROTOCOL)
    grouped = group == PROJECT_GROUP
    if grouped != (protocol == PROJECT_PROTOCOL):
        raise ValueError("Project group and protocol must match")
    if protocol not in (LEGACY_PROTOCOL, PROTOCOL, PROJECT_PROTOCOL):
        raise ValueError("Unrecognized batch experiment protocol")
    archived_group = protocol == LEGACY_PROTOCOL and group in (
        "directory",
        "tool_function",
    )
    expected = None if grouped else 1000 if group is None else int(group != "control")
    if grouped and settings.get("trial_index") is not None:
        raise ValueError("Project groups do not use a trial index")
    if settings.get("planned_cases_per_scene", expected) != expected:
        raise ValueError("Trial source count changed")
    if (
        group not in (None, "control", PROJECT_GROUP)
        and settings.get("trial_index") is None
    ):
        raise ValueError("Missing frozen trial index")
    src = Path(settings["schedules"]) / org
    plan = Path(settings["calendars"][org]["directory"])
    args = parser(True).parse_args(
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
            settings["calendars"][org].get("schedule_mode", "coordinated"),
            "--check-plan",
            str(plan),
            "--weeks",
            "10",
            "--seed",
            "17",
            "--recording",
            "full",
            *brief.flags(version),
            "--agent-backend",
            "tinyagent",
            "--agent-model",
            settings.get("model", PRIMARY),
            "--tool-budget",
            str(settings["tool_budget"]),
            "--activity-output-limit",
            str(settings["activity_output_limit"]),
            *trial_flags(
                None if archived_group else group, settings.get("trial_index"), 1000
            ),
        ]
    )
    args.trial_protocol = protocol
    if grouped and not preflight:
        count = settings["calendars"][org].get("planned_sources")
        if type(count) is not int or count < 0:
            raise ValueError("Missing project source count")
        args.expected_trial_count = count
    if archived_group:
        args.trial_surface = group
    args.expected_trial_digest = settings["calendars"][org].get("trial_digest")
    if (
        group not in (None, "control")
        and not preflight
        and not args.expected_trial_digest
    ):
        raise ValueError("Missing frozen trial digest")
    return args


def worker(root, org):
    place = root / org
    settings = read(root / "settings.json")
    version = brief_version(settings)
    check_brief_state(place, version)

    def state(name, **extra):
        if version:
            extra["evidence_brief"] = version
        publish(
            place / "state.json",
            dict(status=name, pid=os.getpid(), updated=time.time(), **extra),
        )

    state("verifying")
    try:
        model = settings["model"]
        backend, rates, scenes = profile(model)
        expected = "internal" if model == PRIMARY else "modelflare"
        if (
            tinyagent.harness_text_backend() != "tinyagent"
            or tinyagent.harness_text_provenance(model)["agent_provider"] != expected
            or backend != settings["backend"]
            or tuple(settings["price"]) != rates
            or org not in scenes
            or set(settings["calendars"]) != set(scenes)
        ):
            raise ValueError("Batch model, calendar or rates changed")
        spec = settings["calendars"][org]
        manifest = read(Path(spec["directory"]) / "manifest.json")
        if version:
            check_brief_calendar(manifest)
        if spec.get("portfolio_digest") != manifest.get("portfolio_digest") or any(
            manifest[k] != spec[k]
            for k in (
                "activities",
                "calendar_digest",
                "resource_digest",
                "entity_plan_digest",
                "person_days",
            )
        ):
            raise ValueError("Reviewed schedule has changed")
        tinyagent.urlopen = metered(root, org, tinyagent.urlopen, model)
        args = args_for(root, org, settings)
        batch_args = (place / "checkpoints", settings["workers"])

        def check_stop():
            stopping(root)

        if model in EXTERNAL_RATES:
            batch = RelayCalendarBatch(
                *batch_args,
                stop=check_stop,
                on_drain=lambda: state("draining", error="RelayUnavailable"),
            )
        else:
            batch = CalendarBatch(*batch_args, stop=check_stop)
        state("generating")
        directory, meta = simulate(args, horizon=True, batch=batch)
        if brief_version(meta) != version:
            raise ValueError("Generated run uses a different evidence brief")
        state("validating", run=str(directory))
        # Check that each intended employee-day has exactly one exported record
        # and one private label, with the same full set of activities as its plan.
        public = directory / "public/person_agent_day.jsonl"
        private = directory / "private/labels.jsonl"
        seen = set()
        count = 0
        with (
            public.open() as days,
            private.open() as labels,
            (directory / "private/source_days.jsonl").open() as contacts,
        ):
            for day_line, label_line, contact_line in zip(
                days, labels, contacts, strict=True
            ):
                a, b, c = (
                    json.loads(day_line),
                    json.loads(label_line),
                    json.loads(contact_line),
                )
                if (
                    (a["user"], a["day"]) != (c["user"], c["day"])
                    or b["run"] != c["run"]
                    or bool(b["gold"]) != bool(c["stages"]["realized"])
                ):
                    raise ValueError("Private contact export mismatch")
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
                    "Model API connection failed",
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
    requested = brief.requested(args)
    workers = getattr(args, "workers", None)
    if workers is not None:
        checked_workers(workers)
    if (root / "settings.json").exists():
        if not args.resume:
            raise ValueError(
                "Existing batch. Use --resume to reuse its validated checkpoints"
            )
        settings = read(root / "settings.json")
        version = brief_version(settings)
        if requested is not None and requested != version:
            raise ValueError("Evidence brief changed. Use a new output directory.")
        if settings.get("work_context") != WORK_CONTEXT:
            raise ValueError(
                "Batch work context changed. Keep the old checkpoints and use a new "
                "output directory with a newly reviewed calendar."
            )
        if "activity_output_limit" not in settings or (
            args.activity_output_limit is not None
            and args.activity_output_limit != settings["activity_output_limit"]
        ):
            raise ValueError(
                "Batch output limit changed or missing. Use a new output directory."
            )
        for key in ("trial_surface", "trial_index"):
            if getattr(args, key, None) not in (None, settings.get(key)):
                raise ValueError("Trial changed. Use a new output directory.")
        saved = settings.get("model", PRIMARY)
        if getattr(args, "model", None) not in (None, saved):
            raise ValueError("Batch model changed. Use a new output directory.")
        backend, rates, scenes = profile(saved)
        if (
            settings.get("backend", backend) != backend
            or tuple(settings.get("price", rates)) != rates
            or set(settings.get("calendars", scenes)) != set(scenes)
        ):
            raise ValueError("Inconsistent batch profile")
        for org in scenes:
            check_brief_state(root / org, version)
            if version:
                spec = settings["calendars"][org]
                if spec.get("schedule_mode") != "matrix":
                    raise ValueError(
                        "Evidence briefs require a full matrix-v2 calendar"
                    )
                check_brief_calendar(read(Path(spec["directory"]) / "manifest.json"))
        # The controller holds the batch lock. Concurrency changes scheduling
        # only; the model, input identity and ordered replay checks stay fixed.
        if workers is not None and workers != settings["workers"]:
            publish(root / "settings.json", {**settings, "workers": workers})
        if args.limit_usd is not None:
            publish(root / "budget.json", dict(usd=args.limit_usd or None))
        return
    if args.resume or args.review is None or args.schedules is None:
        raise ValueError(
            "Supply the reviewed calendar and original schedules for a new run"
        )
    review = args.review.resolve()
    data = read(review / "calendar-review.json")["full"]
    model = getattr(args, "model", None) or PRIMARY
    backend, rates, scenes = profile(model)
    group = getattr(args, "trial_surface", None) or "control"
    index = getattr(args, "trial_index", None)
    if index is not None and (index < 1 or group in ("control", PROJECT_GROUP)):
        raise ValueError("A positive trial index requires an intervention surface")
    settings = dict(
        created=time.time(),
        work_context=WORK_CONTEXT,
        schedules=str(args.schedules.resolve()),
        model=model,
        backend=backend,
        workers=DEFAULT_WORKERS if workers is None else workers,
        tool_budget=DEFAULT_TOOL_BUDGET,
        activity_output_limit=args.activity_output_limit
        or DEFAULT_ACTIVITY_OUTPUT_LIMIT,
        reasoning_effort="low",
        experiment_protocol=PROJECT_PROTOCOL if group == PROJECT_GROUP else PROTOCOL,
        trial_surface=group,
        trial_index=(index or 1) if group not in ("control", PROJECT_GROUP) else None,
        planned_cases_per_scene=None
        if group == PROJECT_GROUP
        else int(group != "control"),
        price=rates,
        calendars={},
    )
    if requested is not None:
        settings["evidence_brief"] = requested
    for org in scenes:
        plan = review / data[org]["dir"]
        m = read(plan / "manifest.json")
        if "evidence_brief" in settings:
            check_brief_calendar(m)
        if (
            m["person_days"] != 5000
            or m["industry"] != org
            or m["status"] != "planned"
            or m.get("work_context") != WORK_CONTEXT
            or m["employees"] != 100
            or m["calendar_digest"] != data[org]["calendar_digest"]
            or m["resource_digest"] != data[org]["initial_resources"]
            or not m.get("entity_plan_digest")
            or m["entity_plan_digest"] != data[org].get("entity_plan_digest")
            or (
                m.get("schedule_mode") == "matrix"
                and (
                    not m.get("portfolio_digest")
                    or m["portfolio_digest"] != data[org].get("portfolio_digest")
                    or sha256((plan / "portfolio.json").read_bytes()).hexdigest()
                    != m["portfolio_digest"]
                )
            )
        ):
            raise ValueError("Calendar preflight failed")
        for file, key in [
            ("agenda.jsonl", "calendar_digest"),
            ("resources.json", "resource_digest"),
            ("entity_plan.jsonl", "entity_plan_digest"),
        ]:
            if sha256((plan / file).read_bytes()).hexdigest() != m[key]:
                raise ValueError("Invalid calendar file digest")
        (root / org).mkdir(exist_ok=True)
        settings["calendars"][org] = {
            "directory": str(plan),
            "schedule_mode": m.get("schedule_mode", "coordinated"),
            **(
                {"portfolio_digest": m["portfolio_digest"]}
                if m.get("portfolio_digest")
                else {}
            ),
            **{
                k: m[k]
                for k in (
                    "activities",
                    "person_days",
                    "calendar_digest",
                    "resource_digest",
                    "entity_plan_digest",
                )
            },
        }
    # Catch an unavailable source in any company before a single worker is billed.
    if group != "control":
        for org in scenes:
            profile_args = args_for(root, org, settings, preflight=True)
            company, _, _ = prepare(profile_args, True)
            settings["calendars"][org]["trial_digest"] = fingerprint(company.trial)
            if group == PROJECT_GROUP:
                reviewed = data[org].get("project_coverage")
                if reviewed is not None and project_coverage(company.trial) != reviewed:
                    raise ValueError("Project grouping differs from calendar review")
                settings["calendars"][org].update(
                    planned_sources=company.trial["sources"],
                    project_groups=company.trial["mapping"],
                    project_counts=company.trial["by_project"],
                    planned_by_surface=company.trial["by_surface"],
                    first_two_days=company.trial["first_two_days"],
                    excluded=company.trial["excluded"],
                    empty_projects=company.trial["empty_projects"],
                    unavailable=company.trial["unavailable"],
                )
                print(
                    f"{org}: {company.trial['sources']} precommitted project sources, "
                    f"unavailable groups {company.trial['unavailable']}",
                    flush=True,
                )
    publish(root / "budget.json", dict(usd=args.limit_usd or None))
    publish(root / "settings.json", settings)


def transport_failure(root, model):
    """Return the exact failed controller's timestamp, never a pause or a live run."""
    if model not in EXTERNAL_RATES or any(
        (root / f).exists() for f in ("STOP", "PAUSED")
    ):
        return None
    control = read(root / "controller.json")
    state = read(root / "internet/state.json")
    if (
        control.get("running") is not False
        or control.get("results") != {"internet": 1}
        or state.get("status") != "failed"
        or state.get("error") not in {"RelayUnavailable", "RelayCertificateError"}
        or read(root / "settings.json").get("model") != model
        or not (root / "internet/checkpoints/identity.json").is_file()
    ):
        return None
    return control.get("finished")


GATEWAY_COOLDOWN = 600


def temporary_gateway_failure(root, model):
    """Match a stopped worker to a metered, explicitly temporary 403 only."""
    if (
        model not in EXTERNAL_RATES
        or (root / "STOP").exists()
        or not (root / "PAUSED").is_file()
    ):
        return None
    pause = read(root / "PAUSED")
    category = pause.get("category")
    if pause.get("reason") != "gateway_403" or category not in ("rate", "service"):
        return None
    control = read(root / "controller.json")
    state = read(root / "internet/state.json")
    finished = control.get("finished")
    if (
        control.get("running") is not False
        or control.get("results") != {"internet": 2}
        or state.get("status") != "paused"
        or read(root / "settings.json").get("model") != model
        or not (root / "internet/checkpoints/identity.json").is_file()
        or not isinstance(finished, (int, float))
        or not isinstance(pause.get("when"), (int, float))
        or not 0 <= finished - pause["when"] <= 600
        or type(pause.get("request_id")) is not int
        or type(pause.get("retry_after", 0)) is not int
        or time.time() < pause["when"] + pause.get("retry_after", 0)
    ):
        return None
    uri = (root / "meter.sqlite").as_uri() + "?mode=ro"
    with contextlib.closing(sqlite3.connect(uri, uri=True, timeout=2)) as db:
        event = db.execute(
            "SELECT http,error,finished FROM calls WHERE id=?", (pause["request_id"],)
        ).fetchone()
        if (
            not event
            or event[:2] != (403, "HTTP403_" + category)
            or event[2] is None
            or not pause["when"] <= event[2] <= finished
        ):
            return None
        # Ignore successful in-flight replies. Another denial, a failed validation
        # or an unsettled request makes this incident unsafe to resume unattended.
        if db.execute(
            """SELECT 1 FROM calls WHERE finished IS NULL OR
               (finished >= ? AND error IS NOT NULL AND
                error NOT IN ('HTTP403_rate','HTTP403_service')) LIMIT 1""",
            (pause["when"] - 1,),
        ).fetchone():
            return None
    return finished


def supervise(args):
    root = args.output.resolve()
    root.mkdir(exist_ok=True, parents=True, mode=0o700)
    with (root / "controller.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        recovery = getattr(args, "recover_transport", None)
        gateway = getattr(args, "recover_gateway", None)
        if gateway is not None:
            if (
                temporary_gateway_failure(root, args.model) != gateway
                or time.time() - gateway < GATEWAY_COOLDOWN
            ):
                raise Pause("Gateway incident no longer eligible for recovery")
            args.resume = True
        if recovery is not None:
            # Recheck under the same lock used to launch the worker. A stale
            # recovery request must not undo a manual stop or a later pause.
            if transport_failure(root, args.model) != recovery:
                raise Pause("Transport failure no longer eligible for recovery")
            stopping(root)
            args.resume = True
        prepare_run(args)
        scenes = tuple(read(root / "settings.json")["calendars"])
        init(root, scenes)
        if args.prepare_only:
            return 0
        if args.resume:
            if gateway is not None:
                if temporary_gateway_failure(root, args.model) != gateway:
                    raise Pause("Gateway incident changed before launch")
                (root / "PAUSED").rename(root / f"gateway-pause-{gateway}.json")
            elif recovery is None:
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
        for org in scenes:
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
    p.add_argument(
        "--model",
        choices=(PRIMARY, *EXTERNAL_RATES),
        help="External models run the Internet calendar only, one directory per model",
    )
    p.add_argument(
        "--prepare-only",
        action="store_true",
        help="Initialize a new batch without making model requests",
    )
    add_arguments(p)
    brief.add_arguments(p)
    p.add_argument("--schedules", type=Path)
    p.add_argument(
        "--workers",
        type=int,
        choices=range(1, MAX_WORKERS + 1),
        help=f"parallel activities per company (new: {DEFAULT_WORKERS}, resume: saved value)",
    )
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
    p.add_argument("--recover-transport", type=float, help=argparse.SUPPRESS)
    p.add_argument("--recover-gateway", type=float, help=argparse.SUPPRESS)
    args = p.parse_args()
    if (args.recover_transport is not None or args.recover_gateway is not None) and (
        args.resume
        or args.company
        or args.prepare_only
        or args.limit_usd is not None
        or args.workers is not None
        or args.trial_surface is not None
        or args.trial_index is not None
        or args.evidence_brief
        or args.model not in EXTERNAL_RATES
        or (args.recover_transport is not None and args.recover_gateway is not None)
    ):
        p.error("Automatic recovery requires an unchanged external batch")
    if args.limit_usd is not None and (
        not math.isfinite(args.limit_usd) or args.limit_usd < 0
    ):
        p.error("Budget must be finite and nonnegative")
    if args.prepare_only and (args.company or args.resume):
        p.error("--prepare-only requires a new batch")
    if args.company:
        if args.evidence_brief:
            p.error("Workers inherit the evidence brief from batch settings")
        return worker(args.output.resolve(), args.company)
    return supervise(args)


if __name__ == "__main__":
    raise SystemExit(main())
