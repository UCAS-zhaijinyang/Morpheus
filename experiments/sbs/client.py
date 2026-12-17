"""Transport for an already anonymized SBS batch. No automatic experiment launch."""

import hashlib
import json

import httpx

from src.morpheus.model.experiment import JUDGES, provider, resolve
from . import prompts

__all__ = ["JUDGES", "payload", "cache_key", "request"]


def payload(judge, variant, items):
    provider(judge, "sbs")
    return {
        "model": judge,
        "messages": prompts.messages(variant, items),
        "reasoning_effort": "low",
        "response_format": {"type": "json_object"},
    }


def cache_key(judge, variant, items):
    request = payload(judge, variant, items)
    return hashlib.sha256(
        prompts.dump([prompts.VERSION, variant, request]).encode()
    ).hexdigest()


async def request(judge, variant, items, *, transport=None):
    """Return unscored provider output and usage. Only explicit calls send a request."""
    body = payload(judge, variant, items)
    route = resolve(judge, "sbs")
    async with httpx.AsyncClient(
        trust_env=False, follow_redirects=False, timeout=180, transport=transport
    ) as client:
        response = await client.post(route.endpoint, headers=route.headers(), json=body)
        response.raise_for_status()
        result = response.json()
    return json.loads(result["choices"][0]["message"]["content"]), result.get("usage")
