"""Offline usage accounting. Quota estimates refer to reported tokens, not charges."""

from collections import Counter, defaultdict
import json
from .public import OUT, ORGS, Corpus, write, compact


def report():
    actual = Counter()
    final = Counter()
    stages = Counter()
    by_org = defaultdict(Counter)
    observations = {}
    for org in ORGS:
        db = Corpus(org)
        days = db.con.execute(
            "select sum(length(payload)),sum(length(payload)*min(6,49-day)) from days"
        ).fetchone()
        distribution = Counter()
        for (text,) in db.con.execute("SELECT payload FROM days"):
            for task in json.loads(text)["tasks"]:
                for e in task["events"]:
                    distribution[e["service"]] += len(compact(e))
        observations[org] = dict(
            search_characters=distribution["search"],
            search_share=distribution["search"] / days[0],
            days=db.meta["counts"]["days"],
            characters=days[0],
            sequential_history_characters=days[1],
        )
        for name in ("main", "direct", "structured"):
            log = OUT / "pilot" / name / org / "requests.jsonl"
            if not log.exists():
                continue
            for row in map(json.loads, log.open()):
                u = row.get("usage") or {}
                n = u.get("total_tokens", 0)
                actual["tokens"] += n
                actual["requests"] += 1
                actual["missing_usage"] += int(not n)
                if name == "main" or (
                    name == "direct" and row["phase"] == "blind.morpheus"
                ):
                    continue
                stages[row["phase"]] += n
                by_org[org][row["phase"]] += n
                final["requests"] += 1
                final["tokens"] += n
                final["prompt"] += u.get("prompt_tokens", 0)
                final["prompt_cached"] += u.get("prompt_cache_hit_tokens", 0)
                final["completion"] += u.get("completion_tokens", 0)
                if not row["valid"]:
                    final["discarded"] += n
                    final["invalid"] += 1
    return dict(
        pilot=final,
        by_phase=stages,
        by_org=dict(by_org),
        development_including_pilot=actual,
        input_sizes=observations,
        summary="Six selected employee-days. MOLE responses reused from direct. No formal run.",
    )


if __name__ == "__main__":
    data = report()
    write(OUT / "pilot_usage.json", data)
    print(json.dumps(data, indent=2))
