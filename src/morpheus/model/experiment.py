"""Shared experiment routes. Running this module checks local configuration only."""

from __future__ import annotations

import ipaddress
import os
from functools import lru_cache
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[3]
PRIMARY = "deepseek-v4.1-flash"
ALTERNATIVES = ("glm-5.3-flash", "minimax-m3.1-flash")
EVALUATORS = (PRIMARY, *ALTERNATIVES)
EXTERNAL_MODELS = (
    *ALTERNATIVES,
    "gpt-6-luna",
    "glm-5.4",
    "gemini-3.5-flash-lite",
    "kimi-k3",
    "deepseek-v4-flash",
)
GENERATORS = (PRIMARY, *EXTERNAL_MODELS)
JUDGES = ("deepseek-v4-pro", "gpt-6.1-sol", "gpt-6.2-sol")
ROLES = {
    "generation": GENERATORS,
    "monitor": EVALUATORS,
    "attribution": EVALUATORS,
    "sbs": JUDGES,
}


def provider(model: str, role: str) -> str:
    if role not in ROLES or model not in ROLES[role]:
        raise ValueError(f"Unregistered model for {role}")
    return "modelflare" if model in EXTERNAL_MODELS else "internal"


@dataclass(frozen=True)
class Route:
    model: str
    provider: str
    endpoint: str
    key: str = field(repr=False, compare=False)

    def headers(self) -> dict[str, str]:
        return {"Authorization": "Bearer " + self.key}


def _endpoint(base: str, source: str) -> str:
    # The two keys are not interchangeable. Never follow a configured URL to a
    # different provider, or log untrusted URLs that may contain credentials.
    if source == "modelflare":
        if base not in ("https://modelflare.dev", "https://modelflare.dev/v1"):
            raise ValueError("Expected ModelFlare HTTPS origin or /v1")
    else:
        url = urlsplit(base)
        try:
            ip = ipaddress.ip_address(url.hostname or "")
            private = ip.version == 4 and ip.is_private and not ip.is_unspecified
            valid_port = url.port is not None or ":" not in url.netloc
        except ValueError:
            private = valid_port = False
        if not (
            private
            and valid_port
            and url.scheme in {"http", "https"}
            and url.path in {"", "/v1"}
            and not url.query
            and not url.fragment
            and url.username is None
            and url.password is None
        ):
            raise ValueError("Expected internal gateway origin or /v1")
    if not base.endswith("/v1"):
        base += "/v1"
    return base + "/chat/completions"


@lru_cache(maxsize=2)
def _settings(path: Path, modified_ns: int):
    # Do not parse the credential file for every model turn in a long run.
    return dotenv_values(path, interpolate=False)


def resolve(model: str, role: str) -> Route:
    source = provider(model, role)
    filename, prefix = (
        (".env.experiments", "MODELFLARE")
        if source == "modelflare"
        else (".env", "DEEPSEEK")
    )
    path = ROOT / filename
    config = _settings(path, path.stat().st_mtime_ns) if path.is_file() else {}

    def setting(suffix: str) -> str:
        name = prefix + "_" + suffix
        value = (os.environ.get(name, config.get(name)) or "").strip()
        if not value or any(c.isspace() for c in value):
            raise ValueError(f"Missing or invalid {name} in {filename}")
        return value

    key = setting("API_KEY")
    base = setting("BASE_URL").rstrip("/")
    return Route(model, source, _endpoint(base, source), key)


def check() -> None:
    """Show selected models and roles without accessing the network or printing keys."""
    models = (*GENERATORS, *JUDGES)
    for model in models:
        roles = [name for name, allowed in ROLES.items() if model in allowed]
        route = resolve(model, roles[0])
        print(f"{model:23} {route.provider:12} {', '.join(roles)}")
    print(f"{len(models)} local model routes configured. No API calls made.")


if __name__ == "__main__":
    check()
