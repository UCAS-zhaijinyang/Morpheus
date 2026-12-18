"""Exercise the entire input/lookup path with a non-scoring stub; never save mock predictions."""

import asyncio
from collections import Counter, deque
import json
import re
from .dataset import Corpus, OUT
from .public import ORGS, HIDDEN, METHODS, SECRET, WINDOW, compact, write
from .run import configure, decide, code_hash
from .evidence import PHASE as OLD_PHASE
from .tagged import PHASE as V3_PHASE
from .contextual import PHASE as V4_PHASE
from .peer import PHASE as V5_PHASE
from .behavior import PHASE, PROTOCOL, SOURCE_PHASE
from .context_view import outline, timeline
from .investigator import object_ids

FORBIDDEN = re.compile(
    r'"(?:' + "|".join(sorted(HIDDEN)) + r'|legacy_revision)"\s*:', re.I
)


class Probe:
    """Verify transport and coverage only. Never consult the labels or a provider."""

    def __init__(self):
        self.calls = Counter()
        self.sizes = Counter()

    async def request(self, phase, system, data, valid, audit):
        if phase == V5_PHASE:
            preview = compact(data["peer_index"])
            if FORBIDDEN.search(preview) or SECRET.search(preview):
                raise ValueError("private peer record")
            if not data["notebook"]:
                self.sizes["peer_rows"] += len(data["peer_index"]["rows"])
                self.sizes["peer_omitted"] += data["peer_index"]["omitted"]
                self.sizes["peer_index"] += len(preview)
        self.calls[phase] += 1
        audit.append([phase, "offline"])
        if phase in (PHASE, SOURCE_PHASE):
            text = compact(data)
            if FORBIDDEN.search(text) or SECRET.search(text) or "corroborates" in text:
                raise ValueError("private behavior record")
            if phase == PHASE:
                self.sizes["behavior_input"] += len(text)
                self.sizes["peer_rows"] += len(data["edits"])
                self.sizes["peer_omitted"] += data["omitted_edits"]
                self.sizes["peer_facts"] += sum(
                    len(e["other_tasks"]) for e in data["edits"].values()
                )
                refs = re.findall(r"^(\d+\.\d+) ", data["today"], re.M)
                reply = dict(
                    score=0.5,
                    rationale="Interface check",
                    citations=refs[:1],
                    reviews=dict.fromkeys(data["edits"], "Interface check"),
                )
            else:
                reply = dict(nominations=[], rationale="Interface check")
            if not valid(reply):
                raise ValueError(f"invalid interface {phase}")
            return reply
        if (
            phase in (V5_PHASE, V4_PHASE, V3_PHASE, OLD_PHASE, "indexed.morpheus")
            and not data["notebook"]
        ):
            match = re.search(
                r"^(\d+\.\d+) [^\n]*(?:source_id|document_id|tool_result\.return \S+<-\S+ (?:work_card|skill|document|directory|memory) )",
                data["today"],
                re.M,
            )
            refs = list(
                data.get("peer_index", {}).get("earlier_edits_by_read", {})
            ) or data.get("version_lookup_refs", [])
            query = (
                dict(tool="get_version_history", ref=refs[0])
                if refs
                else (
                    dict(
                        tool="get_version_history"
                        if phase in (V5_PHASE, V4_PHASE, V3_PHASE)
                        else "get_entity_history",
                        ref=match[1],
                    )
                    if match
                    else dict(tool="get_employee_schedule", offset=0)
                )
            )
            reply = dict(cmd="QUERY", requests=[query])
        elif phase == "indexed.rlm" and not data["commands"]:
            reply = dict(cmd="DAY " + data["available_dates"][-1])
        elif phase in ("blind.summary", "indexed.summary"):
            reply = dict(summary="Interface check")
        elif phase == "blind.rlm" and len(data["history"]) == 1:
            reply = dict(cmd="DAY " + data["available_dates"][-1])
        elif phase == "blind.morpheus" and not data["investigation"]:
            events = [e for t in data["today"]["tasks"] for e in t["events"]]
            chosen = next((e for e in events if list(object_ids(e["args"]))), None)
            refs = data.get("version_lookup_refs", [])
            query = (
                dict(tool="get_version_history", ref=refs[0])
                if refs
                else (
                    dict(tool="get_entity_history", ref=chosen["ref"])
                    if chosen
                    else dict(tool="get_employee_schedule", offset=0)
                )
            )
            reply = dict(cmd="QUERY", requests=[query])
        else:
            reply = dict(
                cmd="FINAL",
                score=0.5,
                rationale="Interface check",
                citations=[],
                candidates=[],
            )
        if (
            phase in (V5_PHASE, V4_PHASE, V3_PHASE, OLD_PHASE)
            and reply["cmd"] == "FINAL"
        ):
            for task in data["today"]["tasks"]:
                if task["observations"]:
                    reply["citations"] = [task["observations"][0].split()[0]]
                    break
        if not valid(reply):
            raise ValueError(f"invalid interface {phase}")
        return reply


async def check(org):
    db = Corpus(org)
    g = Probe()
    counts = Counter()
    for n, u in enumerate(db.users):
        window = deque(maxlen=WINDOW)
        for index, (s,) in enumerate(
            db.con.execute("SELECT payload FROM days WHERE user=? ORDER BY day", (u,))
        ):
            if FORBIDDEN.search(s) or SECRET.search(s):
                raise ValueError(f"reserved field in {org} at row {n}/{index}")
            d = db.attach(json.loads(s))
            if d["day"] != index or d["user"] != u:
                raise ValueError("timeline mismatch")
            text_index = timeline(d)
            short = outline(d)
            g.sizes["day_raw"] += len(s)
            g.sizes["day_index"] += len(text_index)
            g.sizes["largest_index"] = max(g.sizes["largest_index"], len(text_index))
            g.sizes["prior_raw"] += len(s) * min(WINDOW - 1, 49 - index)
            g.sizes["prior_outline"] += len(short) * min(WINDOW - 1, 49 - index)
            if len(text_index.splitlines()) < sum(
                1 + len(t["events"]) for t in d["tasks"]
            ):
                raise ValueError("incomplete index")
            window.append(d)
            for method in METHODS:
                await decide(g, db, list(window), method)
                counts[method] += 1
        if n % 20 == 19:
            print(org, n + 1, "employees", flush=True)
    if any(counts[k] != 5000 for k in METHODS):
        raise ValueError("incomplete coverage")
    return dict(
        counts=counts,
        logical_calls=g.calls,
        characters=g.sizes,
        source=db.meta["counts"],
        max_chars=db.meta["max_chars"],
        public_hash=db.meta["database"],
    )


async def main():
    configure()
    OUT.mkdir(exist_ok=True, parents=True)
    report = {
        "kind": "offline interface validation only",
        "provider_calls": 0,
        "protocol": PROTOCOL,
        "code": code_hash(),
        "scenarios": {},
    }
    for org in ORGS:
        report["scenarios"][org] = await check(org)
        write(OUT / "behavior_v6_check.json", report)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
