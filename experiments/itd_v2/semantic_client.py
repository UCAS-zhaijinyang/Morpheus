"""One long employee-day per request. The frozen v1 cache key and envelope still apply."""

import asyncio
import json
import time
import httpx
from client import Gateway as LegacyGateway
from project import compact, digest


class Gateway(LegacyGateway):
    """Use the shared cache and scheduler with a reasoning budget for long records."""

    async def submit(self, phase, instruction, items):
        if len(items) != 1:
            await asyncio.gather(*(self.submit(phase, instruction, [item]) for item in items))
            return
        key, data, validate = items[0]
        try:
            response = await self._single(phase, instruction, key, data, validate)
        except Exception as exc:
            self.inflight.pop(key).set_exception(exc)
        else:
            self.inflight.pop(key).set_result(response)

    async def _single(self, phase, instruction, key, data, validate):
        for attempt, limit in enumerate((3072, 5120, 8192, 12288)):
            if attempt:
                await asyncio.sleep(1.5**attempt)
            system = instruction + (
                " Return only valid JSON with items, id and all required keys." if attempt else ""
            )
            payload = dict(
                model=self.model,
                reasoning_effort="low",
                temperature=0,
                max_tokens=limit,
                response_format={"type": "json_object"},
                messages=[
                    dict(role="system", content=system),
                    dict(role="user", content=compact([dict(id=0, data=data)])),
                ],
            )
            record = dict(
                phase=phase,
                hashes=[key],
                attempt=attempt,
                request_hash=digest(payload),
                model=self.model,
            )
            result = None
            async with self.semaphore:
                start = time.time()
                try:
                    response = await self.http.post(self.endpoint + "/chat/completions", json=payload)
                    record["http"] = response.status_code
                    response.raise_for_status()
                    body = response.json()
                    record.update(usage=body.get("usage", {}), backend=body.get("model"))
                    obj = json.loads(body["choices"][0]["message"]["content"])
                    replies = obj.get("items", [obj]) if isinstance(obj, dict) else obj
                    if (
                        not isinstance(replies, list)
                        or len(replies) != 1
                        or not isinstance(replies[0], dict)
                    ):
                        raise ValueError("expected one decision")
                    item = replies[0]
                    if type(item.get("id")) is not int or item["id"] != 0 or not validate(item):
                        raise ValueError("invalid decision")
                    result = {k: v for k, v in item.items() if k != "id"}
                except (httpx.HTTPError, KeyError, IndexError, ValueError, TypeError) as error:
                    record["error"] = type(error).__name__
                record.update(
                    start=start, seconds=round(time.time() - start, 3), retry_items=int(result is None)
                )
            self.stats["http"] += 1
            with self.log.open("a") as log:
                log.write(compact(record) + "\n")
            if result is not None:
                with self.cache.open("a") as cache:
                    cache.write(
                        compact(
                            dict(hash=key, phase=phase, input=data, system=instruction, result=result)
                        )
                        + "\n"
                    )
                self.saved[key] = result
                self.stats["new"] += 1
                return result
            if record.get("http") in (401, 402, 403, 404):
                break
        raise RuntimeError(f"{phase}: no valid response, HTTP {record.get('http')}")
