"""Strict backend pinning and bounded capture for native operations pilots.

Retain the literal requested and served model IDs separately. The historical
gateway and its archived replay protocol are untouched. One serial runner holds
an exclusive directory lock. A resumed run validates every accepted exchange.
"""

from __future__ import annotations

import json
import time

from .gateway import Gateway, WIRE, envelope, parse_reply
from .public import compact, digest

PIN = {"deepseek-v4.1-flash": "deepseek-v4.1-flash-1214"}


def expected_backend(model):
    return PIN.get(model, model)


def make_payload(model, phase, system, data, attempt):
    payload = envelope(model, WIRE + system, data, attempt)
    if phase.endswith(".rlm") and data.get("latest") is None:
        limit = 2048
    elif phase.endswith(".summary"):
        limit = 4096
    else:
        limit = 8192
    payload["max_tokens"] = limit + attempt * 4096
    return payload


def request_key(model, phase, system, data):
    return digest(
        [phase, expected_backend(model), make_payload(model, phase, system, data, 0)]
    )


def _append(path, row):
    with path.open("a") as output:
        output.write(compact(row) + "\n")


class NativeReplay:
    """Trace every model response to exactly one accepted, metered HTTP exchange."""

    def __init__(self, folder, model):
        self.model = model
        self.saved = {}
        self.used = set()
        self.rejected = set()
        accepted = {}
        log = folder / "requests.jsonl"
        cache = folder / "responses.jsonl"
        if log.exists():
            with log.open() as f:
                for item in map(json.loads, f):
                    if item["model"] != model:
                        raise ValueError("mixed requests")
                    if item.get("valid"):
                        if (
                            item["hash"] in accepted
                            or item.get("backend") != expected_backend(model)
                            or item.get("finish_reason") != "stop"
                            or item.get("http") != 200
                        ):
                            raise ValueError("mixed, duplicate or incomplete response")
                        accepted[item["hash"]] = item
                    elif item.get("http") == 200:
                        self.rejected.add(item["request_hash"])
        if cache.exists():
            with cache.open() as f:
                for entry in map(json.loads, f):
                    phase, system, data = (
                        entry[k] for k in ("phase", "system", "input")
                    )
                    key = request_key(model, phase, system, data)
                    record = accepted.pop(key, None)
                    if (
                        not record
                        or key != entry["hash"]
                        or key in self.saved
                        or record["phase"] != phase
                        or record["response_hash"] != digest(entry["result"])
                        or record["request_hash"]
                        != digest(
                            make_payload(model, phase, system, data, record["attempt"])
                        )
                    ):
                        raise ValueError("inconsistent model capture")
                    self.saved[key] = entry["result"]
        if accepted:
            raise ValueError("missing accepted exchanges")

    async def request(self, phase, system, data, valid, audit):
        key = request_key(self.model, phase, system, data)
        audit.append([phase, key])
        answer = self.saved[key]
        if not valid(answer):
            raise ValueError("invalid cached response")
        self.used.add(key)
        return answer

    def complete(self):
        if not self.used or self.used != self.saved.keys():
            raise ValueError("unreplayed response")


class NativeGateway(Gateway):
    def __init__(self, folder, model, quota):
        replay = NativeReplay(folder, model)
        super().__init__(folder, model, quota)
        self.saved = replay.saved
        self.rejected = replay.rejected

    async def request(self, phase, system, data, valid, audit):
        key = request_key(self.model, phase, system, data)
        audit.append([phase, key])
        if key in self.saved:
            if not valid(self.saved[key]):
                raise ValueError("invalid cached response")
            return self.saved[key]
        # Retry one clipped/malformed response. Stop on a service or identity error.
        for attempt in range(2):
            payload = make_payload(self.model, phase, system, data, attempt)
            request_hash = digest(payload)
            if request_hash in self.rejected:
                continue
            record = dict(
                model=self.model,
                phase=phase,
                hash=key,
                request_hash=request_hash,
                attempt=attempt,
                started_ms=time.time_ns() // 1_000_000,
                valid=False,
            )
            reserved = self.quota.acquire(payload)
            started = time.perf_counter()
            try:
                response = await self.http.post(self.endpoint, json=payload)
                record["http"] = response.status_code
                response.raise_for_status()
                body = response.json()
                record.update(backend=body.get("model"), usage=body.get("usage"))
                if record["backend"] != expected_backend(self.model):
                    raise RuntimeError("unregistered model revision")
                choice = body["choices"][0]
                finish = choice.get("finish_reason")
                record["finish_reason"] = finish
                if finish == "length":
                    continue
                if finish != "stop":
                    raise RuntimeError("unfinished model response")
                try:
                    answer = parse_reply(choice["message"]["content"])
                except (KeyError, ValueError, TypeError):
                    record["error"] = "invalid JSON"
                    continue
                if not isinstance(answer, dict) or not valid(answer):
                    record["error"] = "invalid schema"
                    continue
                record.update(valid=True, response_hash=digest(answer))
            except BaseException as exc:
                record["error"] = type(exc).__name__
                raise
            finally:
                record["elapsed_ms"] = round((time.perf_counter() - started) * 1000)
                record["estimated"] = not (record.get("usage") or {}).get(
                    "total_tokens"
                )
                record["budget_charge"] = self.quota.finish(
                    reserved, record.get("usage")
                )
                _append(self.log, record)
            _append(
                self.cache,
                dict(phase=phase, hash=key, system=system, input=data, result=answer),
            )
            self.saved[key] = answer
            return answer
        raise RuntimeError(f"no complete, valid response for {phase}")
