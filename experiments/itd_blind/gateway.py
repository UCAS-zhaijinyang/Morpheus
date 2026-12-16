"""One account per call. Persist the exact messages locally, never the authentication headers."""

import asyncio
import json
import httpx
from dotenv import dotenv_values
from .public import ROOT, compact, digest

WIRE = "Return one JSON object only, using exactly the requested fields. Do not wrap it in an array or items. "
RETRY = "\nThe previous response did not meet the required JSON schema. Use literal IDs from the observations and only the specified commands."


def cache_key(model, phase, system, data):
    return digest([model, "low", 0, phase, WIRE + system, data])


def envelope(model, system, data, attempt):
    messages = [
        dict(
            role="system",
            content=system + (RETRY if attempt else ""),
        ),
        dict(
            role="user",
            content=compact(data) if not isinstance(data, str) else data,
        ),
    ]
    payload = dict(
        model=model,
        reasoning_effort="low",
        temperature=0,
        max_tokens=3072 * (attempt + 1),
        response_format={"type": "json_object"},
        messages=messages,
    )
    return payload


class Quota:
    """Reserve before network I/O. Share the allowance across workers and scenarios."""

    def __init__(self, limit, logs=()):
        self.limit = limit
        self.used = 0
        self.reserved = 0
        if limit is not None:
            for path in logs:
                with path.open() as f:
                    for row in map(json.loads, f):
                        self.used += row.get(
                            "budget_charge",
                            (row.get("usage") or {}).get("total_tokens", 0),
                        )

    def acquire(self, payload):
        # A conservative estimate in UTF-8 bytes plus output allowance and chat framing.
        amount = (
            len(compact(payload["messages"]).encode()) + payload["max_tokens"] + 1024
        )
        if self.limit is not None and self.used + self.reserved + amount > self.limit:
            raise RuntimeError(
                "Token allowance reached. Existing responses are saved for resume."
            )
        self.reserved += amount
        return amount

    def finish(self, amount, usage):
        actual = (usage or {}).get("total_tokens") or amount
        self.reserved -= amount
        self.used += actual
        return actual


class Gateway:
    def __init__(self, folder, model, quota=None):
        self.quota = quota or Quota(None)
        cfg = dotenv_values(ROOT / "Morpheus-Harness/.env")
        url = cfg["DEEPSEEK_BASE_URL"].rstrip("/")
        self.endpoint = (
            url if url.endswith("/v1") else url + "/v1"
        ) + "/chat/completions"
        self.http = httpx.AsyncClient(
            trust_env=False,
            timeout=180,
            headers={"Authorization": "Bearer " + cfg["DEEPSEEK_API_KEY"]},
        )
        self.cache = folder / "responses.jsonl"
        self.log = folder / "requests.jsonl"
        self.model = model
        self.saved = {}
        self.locks = {}
        if self.cache.exists():
            with self.cache.open() as f:
                for row in map(json.loads, f):
                    self.saved[row["hash"]] = row["result"]

    async def request(self, phase, system, data, valid, audit):
        key = cache_key(self.model, phase, system, data)
        audit.append([phase, key])
        async with self.locks.setdefault(key, asyncio.Lock()):
            if key in self.saved:
                if not valid(self.saved[key]):
                    raise ValueError("invalid cached decision")
                return self.saved[key]
            for attempt in range(3):
                if attempt:
                    await asyncio.sleep(2**attempt)
                payload = envelope(self.model, WIRE + system, data, attempt)
                record = dict(
                    phase=phase, hash=key, attempt=attempt, request_hash=digest(payload)
                )
                obj = None
                reserved = self.quota.acquire(payload)
                try:
                    resp = await self.http.post(self.endpoint, json=payload)
                    record["http"] = resp.status_code
                    resp.raise_for_status()
                    body = resp.json()
                    record.update(usage=body.get("usage"), backend=body.get("model"))
                    obj = json.loads(body["choices"][0]["message"]["content"])
                    record["valid"] = isinstance(obj, dict) and valid(obj)
                    if not record["valid"] and isinstance(obj, dict):
                        record["fields"] = sorted(obj)
                except (
                    httpx.HTTPError,
                    KeyError,
                    IndexError,
                    TypeError,
                    ValueError,
                ) as e:
                    record["error"] = type(e).__name__
                except (asyncio.CancelledError, Exception) as exc:
                    record["error"] = type(exc).__name__
                    raise
                finally:
                    # Account for cancellations and validator exceptions too. A
                    # reservation without provider usage is not a measured charge.
                    record["estimated"] = not (record.get("usage") or {}).get(
                        "total_tokens"
                    )
                    record["budget_charge"] = self.quota.finish(
                        reserved, record.get("usage")
                    )
                    with self.log.open("a") as f:
                        f.write(compact(record) + "\n")
                if record.get("valid"):
                    row = dict(
                        hash=key,
                        phase=phase,
                        system=WIRE + system,
                        input=data,
                        result=obj,
                        request_hash=record["request_hash"],
                        attempt=attempt,
                    )
                    with self.cache.open("a") as f:
                        f.write(compact(row) + "\n")
                    self.saved[key] = obj
                    return obj
                if record.get("http") in (400, 401, 402, 403, 404, 413):
                    break
            raise RuntimeError(
                f"no valid {phase} response, status={record.get('http')} fields={record.get('fields')}"
            )
