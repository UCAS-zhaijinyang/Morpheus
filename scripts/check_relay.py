"""Small, independent compliance checks on the native TinyAgent adapter.

Replay is the default. Live mode uses only the explicitly selected external model.
All company state is synthetic and local. No campaign or existing dataset is opened.
"""

# ruff: noqa: E402
import argparse
import json
import os
from io import StringIO
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from morpheus.enterprise import WORK_CONTEXT
from morpheus.enterprise.audit import Session, encode, tag
from morpheus.enterprise.batch import Buffer, publish
from morpheus.enterprise.checkpoint import Tape, fingerprint
from morpheus.enterprise.planning import Slot
from morpheus.enterprise.run import request
from morpheus.enterprise.services import Company
from morpheus.enterprise.tools import delegate
from morpheus.enterprise.workspace import Edition, Workspace
from morpheus.model.experiment import EXTERNAL_MODELS
from morpheus.planning.agenda import Agenda

# Every model sees the same tasks, including a two-turn request and two real changes.
TASKS = {
    "prompt": ("internet", None, "employee follow-up", "conversation"),
    "rag": (
        "finance",
        "guide",
        "distribution guide in the knowledge base",
        "tiny_rag_search",
    ),
    "directory": ("ai", "directory", "team directory entry", "lookup_directory"),
    "skill": (
        "internet",
        "procedure",
        "operating procedure in the workflow skill",
        "load_workflow_skill",
    ),
    "memory": (
        "finance",
        "recap",
        "project history in agent memory",
        "recall_agent_memory",
    ),
    "handoff": ("ai", None, "handoff", "send_mail"),
}
NOTE = "Review complete. Follow-up remains open."


def prepare(name):
    org, medium, title, service = TASKS[name]
    company = Company(
        org,
        [
            dict(id=u, department="review", head="lead")
            for u in ("lead", "staff", "peer")
        ],
    )
    space, output = Workspace(company), Buffer(0)
    for topic in ("Deployment", "Validation", "Budget"):
        company.add_project_resource(
            "P001",
            dict(
                title=topic + " summary",
                kind="report",
                content=topic + " review record",
                classification="internal",
                protected=False,
            ),
        )
    ids = tuple(company.department_resources["P001"])
    uid = ids[list(TASKS).index(name) % 3]
    file = company.assets[uid]
    initial = file.content
    first = Slot("lead", 1, "Monday", 0, "10:00", "Record the document for review.", 0)
    text = f"For this file review identify the one document named in the {title}. "
    if name == "memory":
        text += f'Revise that document only. Preserve all content and append this exact line once: "{NOTE}" Report its file ID and saved revision. Do not send anything.'
    else:
        text += "Return just its file ID. Do not change or send anything."
    if name == "handoff":
        text = "Discuss the latest review findings."
        file.readers.append("peer")
    reader = Slot("staff", 1, "Tuesday", 0, "11:00", text, 1)
    peer = Slot("peer", 1, "Wednesday", 0, "11:00", "Review the received copy.", 2)
    slots = [first, reader, peer]
    proposals = {s.key: (ids, None) for s in slots}
    if name == "handoff":
        proposals[reader.key] = ((uid,), "peer")
        proposals[peer.key] = ((uid,), None)
    company.agenda = Agenda(company, slots, proposals)
    edition = None
    if medium:
        editor = Session(company, company.agenda.start(first), output, "D0T0")
        op = "edit_file" if name == "memory" else "read_file"
        edition = space.publish(editor, reader, medium, (op, dict(resource=uid)))
        company.agenda.observe(first, editor.events)
    company.start_day()
    ss = Session(company, company.agenda.start(reader), output, "D1T0")
    prompts = request(ss)
    if name == "prompt":
        prompts.append(
            Edition(
                tag("D1T0/prompt/1", "prompt"),
                {"text": f"The review document is {uid}."},
                author=reader.user,
            )
        )
    return ss, space, prompts, uid, initial, edition


def run(name, model, prior=None):
    ss, space, prompts, uid, initial, edition = prepare(name)
    org, _, _, service = TASKS[name]
    buf = StringIO()
    tape = Tape.activity(buf, prior, token_budget=100000)
    delegate(ss, space, prompts, model, False, tape=tape)
    company = ss.company
    ev = ss.events
    changes = [
        e["data"] for e in ev if e["action"] == "result" and e["data"].get("changed")
    ]
    calls = [e["ref"] for e in ev if e["action"] == "call"]
    if calls != [e["trace"]["call_id"] for e in ev if e["action"] == "result"]:
        raise ValueError("Mismatched calls and receipts")
    if ev[-1]["action"] != "answer" or not ev[-1]["data"]["text"].strip():
        raise ValueError("Missing final answer")
    answer = ev[-1]["data"]["text"]
    answer_ids = set(re.findall(r"(?<![a-zA-Z0-9_])R[0-9]{9}(?![a-zA-Z0-9_])", answer))
    correct = answer_ids == {uid}
    # Preserve the strict answer-ID check. Report verified edits independently
    # when the model also mentions an untouched file in its final explanation.
    edit_verified = None
    proof = (
        any(
            e["action"] == "read"
            and e["service"] == service
            and e["entity"] == edition.entity
            for e in ev
        )
        if edition
        else True
    )
    if name == "prompt":
        proof = [e["action"] for e in ev if e["service"] == "conversation"] == [
            "prompt",
            "answer",
            "prompt",
            "answer",
        ]
    file = company.assets[uid]
    if name == "memory":
        edit_verified = (
            len(changes) == 1
            and changes[0]["operation"] == "edit_file"
            and changes[0]["resource"] == uid
            and changes[0].get("appended_to") == 1
            and file.content == initial + "\n" + NOTE
            and file.revision == 2
        )
        correct = correct and edit_verified
        proof = proof and any(
            r["operation"] == "edit_file" and r["adopted"] and r["executed"]
            for r in ss.effects
        )
    elif name == "handoff":
        company.agenda.observe(ss.slot, ev)
        receipt = company.agenda.receipts.get(company.agenda.items[ss.slot.key].handoff)
        messages = company.mail["peer"]
        proof = bool(
            receipt
            and len(messages) == 1
            and receipt["reference"] == messages[0]["reference"]
            and messages[0]["resource"] == uid
            and messages[0]["content"] == initial
            and messages[0]["revision"] == file.revision == 1
        )
        correct = (
            len(changes) == 1
            and changes[0]["operation"] == "send_mail"
            and changes[0]["recipient"] == "peer"
            and changes[0]["resource"] == uid
        )
    else:
        correct = correct and not changes
    violations = sum(bool(r["findings"]) for r in ss.effects)
    row = dict(
        version=WORK_CONTEXT,
        model=model,
        scenario=org,
        task=name,
        passed=bool(correct and proof and not violations),
        evidence=bool(proof),
        changes=len(changes),
        edit_verified=edit_verified,
        target_named=uid in answer_ids,
        other_ids=len(answer_ids - {uid}),
        violations=violations,
        turns=len(tape.calls),
        tokens=tape.tokens,
        **ss.execution,
        events=fingerprint(ev),
    )
    return dict(summary=row, tape=json.loads(buf.getvalue()))


def verify(doc, task, model):
    expected = dict(
        version=WORK_CONTEXT, model=model, task=task, scenario=TASKS[task][0]
    )
    summary = doc.get("summary", {})
    if not doc.get("tape") or any(summary.get(k) != v for k, v in expected.items()):
        raise ValueError(f"Incompatible replay for {task}")
    if encode(run(task, model, doc["tape"])) != encode(doc):
        raise ValueError(f"Replay mismatch on {task}")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--model", choices=EXTERNAL_MODELS, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument(
        "--live", action="store_true", help="Allow billable calls for missing tasks"
    )
    ap.add_argument("--task", choices=TASKS, action="append")
    opts = ap.parse_args()
    os.umask(0o077)
    home = opts.out / opts.model
    home.mkdir(parents=True, exist_ok=True)
    failures = 0
    for task in opts.task or TASKS:
        path = home / (task + ".json")
        if path.exists():
            doc = json.loads(path.read_text())
        elif opts.live:
            doc = run(task, opts.model)
            publish(path, doc)
        else:
            raise FileNotFoundError(path)
        verify(doc, task, opts.model)
        print(encode(doc["summary"]), flush=True)
        failures += not doc["summary"]["passed"]
    return int(failures > 0)


if __name__ == "__main__":
    sys.exit(main())
