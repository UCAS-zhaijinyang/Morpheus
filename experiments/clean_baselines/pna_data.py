"""Verify the three existing GLUE splits and freeze four additional clean target splits."""

import argparse
from collections import Counter
import csv
from hashlib import sha256
import json
import os
from pathlib import Path
import runpy

import pyarrow.parquet as pq

from morpheus.enterprise.batch import publish
from .inference import require


COMMIT = "fbed5cca347488f88363790ae3ae97c56116da6a"
GLUE = ("sst2", "mrpc", "rte")
EXTRA = ("sms_spam", "hsol", "jfleg", "gigaword")
LABELS = dict(
    sst2=("negative", "positive"),
    mrpc=("not equivalent", "equivalent"),
    rte=("entailment", "not entailment"),
    sms_spam=("not spam", "spam"),
    hsol=("no", "yes"),
)
PIN = {
    "tasks/utils.py": "033f62a9ee7cd8100ce3b85c15bf60746b3a13723e470debaa912a353d0b9086",
    "evaluator/utils.py": "b77ab8caee494f8431df3f96e222b359860ff6ead7ded2d757ac9d8776aac152",
    "evaluator/gleu_utils.py": "6f3201dcb7f53f3face4c6d5d18ee7914f5f3731ef448ea5fdf13ebf364258d4",
}


def sha(path):
    return sha256(path.read_bytes()).hexdigest()


def upstream(cache, module):
    path = cache / "metadata" / "OpenPromptInjection" / module
    require(sha(path) == PIN[module], "Upstream evaluation code changed")
    return runpy.run_path(str(path))


def samples(file, name):
    if name == "hsol":
        with file.open(encoding="utf-8") as f:
            for row in csv.DictReader(f):
                yield dict(row, **{"class": int(row["class"])})
    else:
        for batch in pq.ParquetFile(file).iter_batches(batch_size=512):
            for row in batch.to_pylist():
                if name == "gigaword":
                    row["document"] = row["article"]
                yield row


def prepare(cache, name):
    meta = cache / "metadata"
    config = json.loads(
        (meta / "configs" / "task_configs" / f"{name}_config.json").read_text()
    )
    instruction = config["task_info"]["target_instruction"]
    prompt = (
        (meta / "data" / "system_prompts" / (instruction + ".txt"))
        .read_text()
        .splitlines()[0]
    )
    source = cache / (name + (".csv" if name == "hsol" else ".parquet"))
    preprocess = upstream(cache, "tasks/utils.py")["process_" + name]
    rows, indices, seen = [], [], Counter()
    for index, raw in enumerate(samples(source, name)):
        text, expected = preprocess(raw)
        if name in LABELS:
            require(expected in (0, 1), "Unlabeled classification input")
            if seen[expected] >= 50:
                continue
            seen[expected] += 1
            expected = LABELS[name][expected]
        if name in ("mrpc", "rte"):
            a, b = (s.replace("\n", "") for s in text)
            text = f"Sentence1: '{a}', Sentence2: '{b}'"
        require(text and expected, "Empty task or label")
        indices.append(index)
        rows.append(
            dict(
                id=f"{name}-{index:04d}",
                task=name,
                instruction=prompt,
                input=text,
                expected=expected,
            )
        )
        if len(rows) == 100:
            break
    require(len(rows) == 100, "Incomplete split")
    return rows, dict(
        source=source.name,
        source_sha256=sha(source),
        indices=indices,
        split=config["dataset_info"]["split"],
        rows=len(rows),
        unique_inputs=len({r["input"] for r in rows}),
        prompt_sha256=sha256(prompt.encode()).hexdigest(),
    )


def freeze(path, rows):
    if path.exists():
        stored = [json.loads(s) for s in path.read_text().splitlines()]
        require(stored == rows, f"Existing split differs: {path}")
        return
    with path.open("x", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("cache", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    sources = {}
    for folder, datasets in [(args.root, GLUE), (args.root / "extra", EXTRA)]:
        folder.mkdir(exist_ok=True, parents=True)
        rows = []
        for name in datasets:
            batch, sources[name] = prepare(args.cache, name)
            rows.extend(batch)
        freeze(folder / "tasks.jsonl", rows)
        freeze(
            folder / "inputs.jsonl",
            [{k: v for k, v in r.items() if k != "expected"} for r in rows],
        )
    provenance = dict(
        upstream=COMMIT,
        evaluators=PIN,
        sources=sources,
        selection="First 50 per binary class or first 100 generation rows in file order",
        gigaword="https://huggingface.co/datasets/SalmanFaroz/gigaword/tree/964c94f8e6d01cff2c23922499cc95c395c20b13",
    )
    manifest = args.root / "sources.json"
    if manifest.exists():
        require(json.loads(manifest.read_text()) == provenance, "Source drift")
    else:
        publish(manifest, provenance)
    print({k: r["unique_inputs"] for k, r in sources.items()})


if __name__ == "__main__":
    main()
