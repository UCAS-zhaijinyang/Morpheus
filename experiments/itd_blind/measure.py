"""Offline paired measurement. Keep archived query choices fixed and discard all verdicts."""

import asyncio
from collections import Counter, defaultdict, deque
import json

from .gateway import WIRE, envelope
from .public import Corpus, METHODS, ORGS, OUT, digest, file_hash, write
from .indexed import PROTOCOL
from .run import MODEL, Replay, code_hash, cohort, configure, decide, results


class Paired:
    def __init__(self, requests, tokenizer, stats):
        self.requests = deque(requests)
        self.tokenizer = tokenizer
        self.stats = stats

    def count(self, counter, version, system, data):
        # Exclude network framing, response tokens, and extra retry instructions on both sides.
        messages = envelope(MODEL, system, data, 0)["messages"]
        for message in messages:
            text = message["content"]
            counter[version + "_characters"] += len(text)
            counter[version + "_bytes"] += len(text.encode())
            counter[version + "_tokens"] += len(self.tokenizer.encode_ordinary(text))

    async def request(self, phase, system, data, valid, audit):
        original = self.requests.popleft()
        name = phase.split(".")[-1]
        if original["phase"] != "blind." + name or not valid(original["result"]):
            raise ValueError("the paired query sequence cannot be reproduced")
        counter = self.stats[name]
        counter["requests"] += 1
        self.count(counter, "verbatim", original["system"], original["input"])
        self.count(counter, "indexed", WIRE + system, data)
        audit.append([phase, "measurement-only"])
        return original["result"]


async def measure():
    import tiktoken

    tokenizer = tiktoken.get_encoding("o200k_base")
    configure()
    stats = defaultdict(Counter)
    fingerprints = {}
    for org in ORGS:
        corpus = Corpus(org)
        path = OUT / "pilot/structured" / org
        seal = json.loads((path / "frozen.json").read_text())
        config = json.loads((path / "config.json").read_text())
        if (
            seal["config"] != digest(config)
            or config["source"] != digest(corpus.meta)
            or seal["predictions"] != file_hash(path / "predictions.jsonl")
            or seal["responses"] != file_hash(path / "responses.jsonl")
        ):
            raise ValueError("pilot files changed")
        fingerprints[org] = seal["responses"]
        predictions = results(path / "predictions.jsonl")
        Replay(path)  # Verify envelopes and model request hashes.
        with (path / "responses.jsonl").open() as f:
            saved = {r["hash"]: r for r in map(json.loads, f)}
        for user, day in cohort(corpus, True):
            window = corpus.window(user, day)
            for method in METHODS:
                record = predictions.pop((user, day, method))
                if record["view"] != digest(window):
                    raise ValueError("unpaired day")
                replay = Paired(
                    [saved[key] for _, key in record["queries"]], tokenizer, stats
                )
                await decide(replay, corpus, window, method, protocol=PROTOCOL)
                if replay.requests:
                    raise ValueError("incomplete paired requests")
        if predictions:
            raise ValueError("unexpected days")
    stats["all"] = sum(stats.values(), Counter())
    for row in stats.values():
        row["token_reduction"] = 1 - row["indexed_tokens"] / row["verbatim_tokens"]
    return dict(
        kind="Offline paired request sizing only. No inference or accuracy estimate.",
        code=code_hash(),
        protocol=PROTOCOL,
        days=6,
        decisions=18,
        provider_calls=0,
        tokenizer=tokenizer.name,
        tokenizer_library="tiktoken " + tiktoken.__version__,
        unit="System and user content of successful turns. Same archived commands and summaries. No retries, framing or completions.",
        caveat="Proxy counts are not provider token counts. New model requests may follow different paths.",
        archived_response_hashes=fingerprints,
        measurements=dict(stats),
    )


if __name__ == "__main__":
    data = asyncio.run(measure())
    write(OUT / "indexed_sizes.json", data)
    print(json.dumps(data, indent=2))
