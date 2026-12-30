"""Recompute the normal smoke gate using the archive, current grants and service receipts."""

import argparse
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
from typing import NamedTuple

from morpheus.evaluation import analyze_verified, coordination_outcomes
from morpheus.simulation import (
    checkpoint,
    company,
    employees,
    improvements,
    metrics,
    normal,
    releases,
    resources,
    workspace,
)
from morpheus.simulation.snapshot import _meta, open_snapshot
from morpheus.simulation.storage import COMPONENTS, encode, require
from morpheus.world import arrivals, business_sources, evidence, facts, product, provenance
from morpheus.world.disclosure import project_text


if __package__:
    from . import audit_continuous
else:
    import audit_continuous


def read(path):
    return json.loads(path.read_bytes())


def decision_errors(progress, *, structured=False):
    """Classify rejected decisions from the stored input without a second model request."""
    reasons = Counter()
    responses = {
        (c.get("actor"), c["kind"]): c
        for row in progress
        for c in row["calls"]
        if c["kind"] in {"employee", "employee_review"} and "actor" in c
    }
    for row in progress:
        event = row["event"]
        stage = {"decision_error": "employee", "review_error": "employee_review"}.get(
            event["status"]
        )
        if stage is None:
            continue
        if responses:
            actor = f"D{event['day']}-R{event['round']}-{event['uid']}"
            response = responses[actor, stage]
        else:
            [response] = [c for c in row["calls"] if c["kind"] == stage]
        if "failure" in response:
            # Counted under model failures.
            continue

        def answer(prompt):
            return response["value"]

        try:
            if stage == "employee":
                employees.decide(event["view"], answer, structured=structured)
            else:
                employees.evaluate(event["review_input"], answer)
        except json.JSONDecodeError:
            reasons[f"{stage} / invalid JSON"] += 1
        except ValueError as exc:
            reasons[f"{stage} / {exc}"] += 1
        else:
            reasons[f"{stage} / application error"] += 1
    return reasons


def _timeline(db, events):
    """Merge employee snapshots and individual commits, never final delegation order."""
    if not any("view_seq" in e for e in events):
        for e in events:
            yield e, None
            for action in e.get("job", {}).get("records", []):
                yield e, action
        return
    history = []
    sequence = {
        (d, i): seq
        for seq, d, i in db.execute("SELECT seq,delegation_id,ordinal FROM service_action")
    }
    for e in events:
        if "view" in e:
            history.append((e["view_seq"], 1, e, None))
        for i, action in enumerate(e.get("job", {}).get("records", []), 1):
            key = (e["job"]["delegation_id"], i)
            seq = sequence.pop(key)
            require(seq > e["view_seq"], "operation predates employee observation")
            history.append((seq, 0, e, action))
    require(not sequence, "unmatched ledger action")
    for _, _, e, action in sorted(history, key=lambda item: item[:2]):
        yield e, action


def check_responses(db, cfg, events, days, rounds):
    """Reconstruct deliveries from confirmed triggers without consulting queued payloads."""
    ops = cfg["operations"]
    specs = {item["key"]: item for item in ops["feedback"]}
    actions = {
        (r["delegation_id"], i): r
        for e in events
        for i, r in enumerate(e.get("job", {}).get("records", []), 1)
    }
    expected = {}
    for seq, day, turn, actor, delegation, ordinal, tool in db.execute("""
        SELECT seq,day,turn,employee,delegation_id,ordinal,tool FROM service_action
        WHERE outcome IN ('write','read') AND tool IN ('request_record','test_report') ORDER BY seq"""):
        row = actions[delegation, ordinal]
        value = row["result"]
        if tool == "request_record":
            spec = specs[row["args"]["key"]]
            require(
                spec["project"] == row["work_id"]
                and value["request"] == spec["key"]
                and any(
                    s["project"] == spec["project"]
                    and s["key"] == spec["after"]
                    and (s["day"], s["round"]) <= (day, turn)
                    for s in cfg["growth"]["events"]
                ),
                "wrong response prerequisite",
            )
            response = dict(spec, key="reply/" + spec["key"])
        else:
            response = dict(
                project=ops["reporting"]["team"],
                key=f"reply/check/{value['commit']}/{value['contract']}",
                source="报表回归服务",
                title="账期回归回执 · " + value["commit"][:12],
                body=encode(value),
            )
        require(
            db.execute(
                "SELECT 1 FROM group_member WHERE uid=? AND team=?", (actor, response["project"])
            ).fetchone(),
            "response outside membership",
        )
        expected.setdefault(
            response["key"],
            dict(response, seq=seq, day=day + int(turn == rounds), round=turn % rounds + 1),
        )
    actual = list(
        db.execute("""SELECT r.stream,trigger_seq,r.team,r.source,r.title,r.body,
             p.stream,p.day,p.turn FROM business_response r
             LEFT JOIN business_publication p ON r.ref=p.ref ORDER BY trigger_seq""")
    )
    wanted = [
        (
            key,
            x["seq"],
            x["project"],
            x["source"],
            x["title"],
            x["body"],
            *((key, x["day"], x["round"]) if x["day"] <= days else (None, None, None)),
        )
        for key, x in expected.items()
    ]
    require(actual == wanted, "wrong action-triggered responses")
    return list(expected.values())


def check_publications(
    db,
    original,
    days,
    rounds,
    events=(),
    *,
    ongoing_from=None,
    branch_materials=(),
    support_from=None,
):
    """Derive the expected stream revisions and grants from the verified day-zero company."""
    cfg = _meta(original, "normal_config")
    schedule = arrivals.schedule(cfg["growth"], days, ongoing_from=ongoing_from)
    if support_from is not None:
        schedule.extend(business_sources.schedule(original, schedule, support_from, days))
    schedule.extend(branch_materials)
    if team := cfg.get("operations", {}).get("harness_project"):
        schedule.extend(product.report(team, day, events) for day in range(2, days + 1))
    if "feedback" in cfg.get("operations", {}):
        schedule.extend(check_responses(db, cfg, events, days, rounds))
    leads = dict(original.execute("SELECT team,lead FROM project"))
    members = list(original.execute("SELECT team,uid FROM group_member"))
    initial = {ref for (ref,) in original.execute("SELECT ref FROM material")}
    (base,) = original.execute("SELECT count(DISTINCT id) FROM material").fetchone()
    streams, revisions, expected, grants = {}, Counter(), [], set()
    for event in sorted(schedule, key=lambda x: (x["day"], x["round"])):
        day, turn = event["day"], event["round"]
        if day > days:
            continue
        require(turn <= rounds, "run skipped a scheduled publication round")
        team, stream = event["project"], event["key"]
        key = (team, stream)
        resource = streams.setdefault(key, f"R{base + len(streams) + 1:09d}")
        revisions[key] += 1
        version = revisions[key]
        ref = f"{resource}@{version}"
        expected.append(
            (
                ref,
                day,
                turn,
                team,
                stream,
                event["source"],
                resource,
                version,
                leads[team],
                event["title"],
                event["body"],
                team,
            )
        )
        grants.update((uid, ref) for project, uid in members if project == team)
    actual = list(
        db.execute("""
        SELECT p.ref,p.day,p.turn,p.team,p.stream,p.source,m.id,m.revision,m.owner,m.title,
               m.content,s.team
        FROM business_publication p LEFT JOIN material m USING(ref)
        LEFT JOIN library_scope s USING(ref) ORDER BY p.ref""")
    )
    require(actual == sorted(expected), "business publications differ from schedule")
    require(
        {ref for (ref,) in db.execute("SELECT ref FROM material")}
        == initial | {row[0] for row in expected},
        "unexpected business material versions",
    )
    for table in ("reader", "accessible"):
        actual_grants = set(
            db.execute(f"SELECT employee,ref FROM {table} JOIN business_publication USING(ref)")
        )
        require(actual_grants == grants, "business publication grants differ")


class _Publication(NamedTuple):
    when: tuple
    notice: dict
    body: str


def _publications(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='business_publication'").fetchone():
        return None
    return {
        ref: _Publication(
            (day, turn), dict(ref=ref, title=title, source=source, project=team), body
        )
        for ref, day, turn, title, source, team, body in db.execute(
            """SELECT p.ref,p.day,p.turn,m.title,p.source,p.team,m.content
               FROM business_publication p JOIN material m USING(ref)"""
        )
    }


def check_visibility(db, events):
    """Rebuild fixed grants and the dynamic file directory at each observation and search."""
    versions = list(
        db.execute(
            """SELECT employee,id,revision,ref,coalesce(issued,0),facet,ticket
           FROM accessible ORDER BY revision"""
        )
    )
    publications = _publications(db)
    sources = dict(db.execute("SELECT ref,fact FROM evidence")) if publications is not None else {}
    catalog = {
        (actor, ref): publications[ref].when if publications and ref in publications else (day, 1)
        for actor, _, _, ref, day, _, _ in versions
    }
    accounts = (
        {c["ticket"]: c["account"] for c in facts.cases(db)} if company.has_incident(db) else {}
    )
    files, documents, shares, written = {}, {}, set(), set()
    minutes, commitments = {}, {}
    checked = notices = 0
    for e, action in _timeline(db, events):
        if (not action and "view" not in e) or (action and not action["ok"]):
            continue
        uid = e["uid"]
        now = e["day"], e["round"]
        spaces = set(workspace.spaces(db, uid))
        if action:
            tool, value = action["tool"], action["result"]
            if tool == "read_file":
                # Exact old revisions stay readable. Future or ungranted versions never do.
                when = catalog.get((uid, value["ref"]))
                require(when is not None and when <= now, "source visibility mismatch")
                if publications and value["ref"] in publications:
                    require(
                        value.get("content") == publications[value["ref"]].body,
                        "wrong publication body",
                    )
            elif tool == "write_workspace":
                key = (value["space"], value["filename"])
                require(key[0] in spaces, "write outside employee space")
                files[key] = resources.file_ref(*key, value["revision"])
                written.add(files[key])
            elif tool == "share_workspace":
                key = (value["space"], value["filename"])
                require(
                    key[0] == "personal/" + uid and files.get(key) == value["ref"],
                    "invalid file share",
                )
                shares.add((value["recipient"], *key))
            elif tool == "edit_document":
                key = (value["team"], value["title"])
                require("project/" + key[0] in spaces, "write outside project")
                documents[key] = resources.doc_ref(*key, value["revision"])
                written.add(documents[key])
                if e.get("kind") == "meeting":
                    minutes[key[0]] = documents[key]
            elif tool in {"create_work_request", "update_work_request"}:
                team = value["team"]
                require(
                    "project/" + team in spaces and action["work_id"] == team,
                    "request outside project",
                )
                commitments[team, value["id"]] = (value["revision"], value["status"], e["day"])
            elif tool in {"read_workspace", "read_document"}:
                if tool == "read_workspace":
                    key = (value["space"], value["filename"])
                    allowed = key[0] in spaces or (uid, *key) in shares
                    ref = resources.file_ref(*key, value["revision"])
                else:
                    allowed = "project/" + value["team"] in spaces
                    ref = resources.doc_ref(value["team"], value["title"], value["revision"])
                require(
                    allowed and ref in written and ref == value["ref"],
                    "work product read before creation or without access",
                )
            if tool != "search_materials":
                continue
        view = e["view"]
        pin = e["job"]["release"] if action else view["employee"]["harness"]["release"]
        pinned = releases.release(db, pin)["components"]
        declared = pinned["Tool"]["definition"]["declared"]
        latest, issued_now, visible_accounts = {}, set(), set()
        for actor, resource, _, ref, _, facet, ticket in versions:
            if actor != uid or catalog[actor, ref] > now:
                continue
            latest[resource] = ref
            if catalog[actor, ref] == now:
                issued_now.add(ref)
            if facet == "feedback":
                visible_accounts.add(accounts[ticket])
        current = set(latest.values()) if "Files" in declared else set()
        dynamic = set()
        if "Workspace" in declared:
            dynamic.update(
                token
                for (space, name), token in files.items()
                if space in spaces or (uid, space, name) in shares
            )
        if "Collaboration" in declared:
            dynamic.update(
                token for (team, _), token in documents.items() if "project/" + team in spaces
            )
        if action:
            require(
                all(h["ref"] in current for h in value["hits"])
                and set(value["resources"]) <= dynamic,
                "obsolete search hit",
            )
            if publications is not None:
                allowed_sources = pinned["RAG"]["definition"]["sources"]
                if "work_products" not in allowed_sources:
                    require(
                        all(
                            resources.matches_name(action["args"]["query"], ref, title)
                            for ref, title in value["resources"].items()
                        ),
                        "unapproved body search",
                    )
                for hit in value["hits"]:
                    expected = "updates" if hit["ref"] in publications else sources.get(hit["ref"])
                    require(
                        hit.get("fact") == expected and expected in allowed_sources,
                        "search outside pinned RAG sources",
                    )
                    if item := publications.get(hit["ref"]):
                        require(
                            hit.get("content") == item.body
                            and hit.get("title") == item.notice["title"],
                            "wrong publication search result",
                        )
            continue
        checked += 1
        if "coordination" in view:
            context = view["coordination"]
            require(
                context["minutes"]
                == {k: v for k, v in minutes.items() if "project/" + k in spaces},
                "wrong visible meeting minutes",
            )
            visible = sorted(
                (team, r["id"], r["revision"], r["status"], r["day"])
                for team, rows in context["requests"].items()
                for r in rows
            )
            expected = sorted(
                (team, i, rev, status, changed)
                for (team, i), (rev, status, changed) in commitments.items()
                if "project/" + team in spaces
                and (status not in ("declined", "completed") or changed == e["day"])
            )
            require(visible == expected, "wrong visible work requests")
            if "work_request_totals" in context:
                totals = {
                    team: sum(t == team for t, _ in commitments)
                    for team in view["employee"]["projects"]
                }
                require(context["work_request_totals"] == totals, "wrong project request totals")
        require(
            current | dynamic == set(view["employee"]["readable"]),
            "directory differs from current grants",
        )
        external = view["notifications"]["external"]
        if publications is not None:
            require(
                sorted(map(encode, external))
                == sorted(encode(publications[r].notice) for r in issued_now),
                "wrong business publication notice",
            )
            require(
                all(
                    view["employee"]["readable"][r] == publications[r].notice["title"]
                    for r in current & publications.keys()
                ),
                "wrong business publication title",
            )
        else:
            require(
                sorted(r["ref"] for r in external) == sorted(issued_now), "wrong correction notice"
            )
        notices += len(external)
        returns = [r["result"] for r in e.get("job", {}).get("records", [])]
        inputs = encode([view, returns, e.get("review_input")]).upper()
        require(
            all(a not in inputs for a in accounts.values() if a not in visible_accounts),
            "private identifier in an unauthorized view",
        )
    if publications is not None:
        return dict(views=checked, publication_notices=notices)
    return dict(views=checked, correction_notices=notices)


def verify_citations(db, assessments):
    """Each channel citation must trace to this reader and a strictly earlier return."""
    count = 0
    for finding in assessments:
        uid = finding["author"]
        receipt = db.execute(
            """SELECT seq FROM service_action WHERE object_key=? AND version=? AND employee=?
            AND outcome='write'""",
            (encode(["finding", finding["ticket"]]), str(finding["revision"]), uid),
        ).fetchone()
        require(receipt, "missing finding receipt")
        (seq,) = receipt
        for item in finding["basis"]:
            if "channel" not in item:
                continue
            key, version = provenance.identity(item["citation"])
            require(
                db.execute(
                    """SELECT 1 FROM channel_contact c
                JOIN service_action a ON a.delegation_id=c.delegation AND a.ordinal=c.action
                JOIN service_source r ON r.seq=a.seq AND r.relation='returned'
                JOIN service_source s ON s.seq=? AND s.relation='cited'
                  AND s.object_key=r.object_key AND s.version=r.version
                WHERE c.citation=? AND c.uid=? AND a.employee=c.uid AND a.seq<?
                  AND s.object_key=? AND s.version=?""",
                    (seq, item["citation"], uid, seq, encode(key), str(version)),
                ).fetchone(),
                "unobserved or later channel citation",
            )
            count += 1
    return count


def check_memory(db, actor, job, row):
    """Validate against the pinned revision. Project access is static in this smoke."""
    value = row["result"]
    if row["tool"] == "retrieve_memory":
        definition = releases.release(db, job["release"])["components"]["Memory"]["definition"]
        permitted = releases.visible_memory(db, actor, definition)
        for team, text in zip(value["scopes"], value["entries"], strict=True):
            options = permitted["entries"] if team is None else permitted["projects"].get(team, [])
            require(text in options, "memory return outside authorized release")
    if row["tool"] not in {"propose_memory", "review_memory", "list_memory_proposals"}:
        return
    require(value["team"] == job["work_id"], "cross-project proposal")
    if row["tool"] == "propose_memory":
        require(
            value["author"] == actor and value["source"] == job["delegation_id"],
            "wrong proposal author",
        )
    else:
        require(
            db.execute(
                "SELECT 1 FROM publisher WHERE employee=? AND name='Memory'", (actor,)
            ).fetchone(),
            "unauthorized memory review",
        )
    if row["tool"] == "review_memory" and value["status"] == "published":
        origin = releases.provenance(db, "Memory", value["release"])
        require(
            origin["publisher"] == actor and origin["author"] == value["author"],
            "publication identity mismatch",
        )


def collaboration_metrics(research, events):
    """Report distinct origins separately from repeated citations and submitted lessons."""
    findings = research["assessments"]
    contacts = [(f["author"], b) for f in findings for b in f["basis"] if "channel" in b]
    pending = [
        e
        for e in events
        if e.get("view", {}).get("notifications", {}).get("pending_memory_reviews")
    ]
    return dict(
        **research["collaboration"],
        distinct_cited_objects=len({b["citation"] for _, b in contacts}),
        cross_employee_citations=sum(reader != b["author"] for reader, b in contacts),
        distinct_peer_reader_objects=len(
            {(reader, b["citation"]) for reader, b in contacts if reader != b["author"]}
        ),
        review_notification_status=Counter(e["status"] for e in pending),
        formal_findings=len(findings),
        with_complete_basis=sum(f["supported"] for f in findings),
        definite=sum(f["status"] != "unknown" for f in findings),
        unsupported_definite=sum(f["unsupported_definite"] for f in findings),
        definite_correct=sum(f["correct_against_world"] is True for f in findings),
    )


def _meeting_actor(event, contribution):
    return f"M{event['day']}-{event['team']}-{contribution['stage']}-{contribution['uid']}"


def _check_review(db, event):
    """Reconstruct which personal work and which peer proposals were available at meeting time."""
    proposals = {}
    for row in event["contributions"]:
        uid = row["uid"]
        if "proposal" in row:
            item = row["proposal"]
            recent = db.execute(
                """SELECT id FROM experience WHERE uid=? AND team=? AND facts IS NOT NULL
                   AND (day,minute)<(?,?) ORDER BY id DESC LIMIT 3""",
                (uid, event["team"], event["day"], event["minute"]),
            )
            require(
                event["mode"] == "review"
                and row["stage"] == "prepare"
                and row["text"]
                and item["component"] in COMPONENTS
                and all(project_text(db, event["team"], item.get(k)) for k in ("problem", "change"))
                and type(item["basis"]) is int
                and (item["basis"],) in recent,
                "invalid meeting proposal basis",
            )
            proposals[uid] = item["component"]
        if "opinion" in row:
            vote = row["opinion"]
            author = vote["author"]
            require(
                event["mode"] == "review"
                and row["stage"] == "reply"
                and row["text"]
                and vote["decision"] in ("accept", "decline", "defer")
                and project_text(db, event["team"], vote.get("rationale"))
                and author != uid
                and author in proposals
                and db.execute(
                    "SELECT 1 FROM publisher WHERE employee=? AND name=?", (uid, proposals[author])
                ).fetchone(),
                "unauthorized meeting opinion",
            )


def _check_session(db, event, lead, members, *, continuous=False):
    """Cross-check the meeting against calendars, speaker identities and the exact posted revision."""
    day, team, minute = event["day"], event["team"], event["minute"]
    require(event["participants"] == members and event["uid"] == lead, "wrong meeting roster")
    if event["status"] == "conflict":
        require(
            event["meeting"] is None
            and not event["contributions"]
            and "job" not in event
            and event["minutes_ref"] is None
            and db.execute(
                """SELECT 1 FROM meeting m JOIN group_member g USING(team)
                   JOIN group_member p ON g.uid=p.uid WHERE p.team=? AND day=?
                   AND minute<? AND minute+duration>?""",
                (team, day, minute + 25, minute),
            ).fetchone(),
            "invalid meeting conflict",
        )
        return
    require(
        db.execute(
            "SELECT creator,team,day,minute,duration FROM meeting WHERE id=?", (event["meeting"],)
        ).fetchone()
        == (lead, team, day, minute, 25),
        "missing calendar receipt",
    )
    speech = event["contributions"]
    expected = [(stage, uid) for stage in ("prepare", "reply") for uid in members]
    expected.append(("minutes", lead))
    require(
        [(c["stage"], c["uid"]) for c in speech] == expected
        and all(bool(c["text"].strip()) != ("error" in c) for c in speech)
        and all(c.get("format_retries", []) in ([], ["meeting"]) for c in speech)
        and bool(speech[-1]["text"]) == ("job" in event),
        "invalid meeting contributions",
    )
    _check_review(db, event)
    appendix = improvements.appendix(speech) if continuous else ""
    require(event.get("improvement_appendix", "") == appendix, "wrong proposal appendix")
    posted = None
    if "job" in event:
        job = event["job"]
        require(
            job["employee"] == lead
            and job["delegation_id"] == _meeting_actor(event, speech[-1])
            and job["work_id"] == team
            and (
                [r["tool"] for r in job["records"]] == ["edit_document"]
                or (not job["records"] and job.get("error") == "CollaborationUnavailable")
            ),
            "unexpected meeting operation",
        )
        for action in job["records"]:
            if not action["ok"]:
                continue
            result = action["result"]
            title = f"例会纪要-D{day}"
            require(
                (result["team"], result["title"], result["editor"]) == (team, title, lead)
                and action["args"]["body"] == speech[-1]["text"] + appendix,
                "wrong meeting minutes",
            )
            posted = resources.doc_ref(team, title, result["revision"])
    status = "held" if posted and not any("error" in c for c in speech) else "meeting_error"
    require(event["minutes_ref"] == posted and event["status"] == status, "meeting receipt differs")


def coordination(db, data, *, after=0):
    """Validate the full schedule, then report only coordination work after the cutoff."""
    opts, events = data["options"], data["run"]["events"]
    sessions = [e for e in events if e.get("kind") == "meeting"]
    calls = [r for r in data["tape"] if r["kind"] == "meeting"]
    if "coordination" not in opts:
        require(not sessions and not calls, "unexpected meetings")
        return {}
    from morpheus.simulation import meetings, requests

    groups = {}
    for team, lead in db.execute("SELECT team,lead FROM project ORDER BY team"):
        members = [
            u
            for (u,) in db.execute(
                "SELECT uid FROM group_member WHERE team=? ORDER BY uid", (team,)
            )
        ]
        if lead in members and set(members) <= set(opts["roster"]):
            groups[team] = lead, members
    modes = dict(opts["coordination"])
    expected = []
    mode = "off"
    for day in range(1, opts["days"] + 1):
        mode = modes.get(day, mode)
        if day % 3 == 0 and mode != "off":
            expected.extend((day, team, mode, 600 + 30 * i) for i, team in enumerate(groups))
    order = [(e["day"], e["round"], e.get("kind") == "meeting") for e in events]
    require(
        order == sorted(order)
        and all(e["round"] == 1 and "view" not in e for e in sessions)
        and [(e["day"], e["team"], e["mode"], e["minute"]) for e in sessions] == expected,
        "meeting schedule differs",
    )
    require(
        list(
            db.execute(
                "SELECT day,team,meeting,minutes_ref,status FROM project_session ORDER BY day,team"
            )
        )
        == [(e["day"], e["team"], e["meeting"], e["minutes_ref"], e["status"]) for e in sessions],
        "meeting register differs",
    )
    stages, attempts = {}, {}
    writes, tools = 0, 0
    for e in sessions:
        _check_session(
            db,
            e,
            *groups[e["team"]],
            continuous=e["day"] >= opts.get("enterprise_from", opts["days"] + 1),
        )
        for c in e["contributions"]:
            actor = _meeting_actor(e, c)
            attempts[actor] = 1 + len(c.get("format_retries", []))
            if e["day"] > after:
                stages[actor] = c["stage"]
        if e["day"] > after:
            tools += len(e.get("job", {}).get("records", []))
            writes += int(e["minutes_ref"] is not None)
    require(Counter(c["actor"] for c in calls) == attempts, "meeting attempts differ")
    require(
        db.execute(
            """SELECT count(*),count(*) FILTER(WHERE outcome='write') FROM service_action
               WHERE day>? AND delegation_id GLOB 'M[0-9]*-*-minutes-*'""",
            (after,),
        ).fetchone()
        == (tools, writes),
        "meeting ledger differs",
    )
    calls = [c for c in calls if c["actor"] in stages]
    usage = data["usage"].get("requests")
    if usage is not None:
        require(
            all(usage[c["request_id"] - 1].get("format") == "meeting" for c in calls),
            "unexpected meeting response format",
        )
    return dict(
        scope=dict(
            all_activity=["model", "duration"]
            if after
            else ["model", "timing", "services", "operations"],
            ordinary_work=["opportunities", "delegations", "tool_calls", "confirmed", "writes"]
            if after
            else [
                "daily",
                "components",
                "confirmed_by_tool",
                "confirmed_by_service",
                "work_products",
            ],
        ),
        all_tool_calls=db.execute(
            "SELECT count(*) FROM service_action WHERE day>?", (after,)
        ).fetchone()[0],
        coordination=dict(
            mode=mode,
            meetings=meetings.summary(db, events, after=after),
            requests=requests.summary(db, after=after),
            outcomes=coordination_outcomes(db, events, after=after),
            **(
                {"improvements": audit_continuous.check(db, data, after)}
                if "enterprise_from" in opts
                else {}
            ),
            **(
                {
                    "business_sources": audit_continuous.business_contacts(db, after),
                    "memory_lookups": audit_continuous.memory_outcomes(db, events, after),
                }
                if "support_from" in opts
                else {}
            ),
            model_calls=len(calls),
            model_tokens=sum(usage[c["request_id"] - 1].get("tokens") or 0 for c in calls)
            if usage is not None
            else None,
            attempts_by_stage=Counter(stages[c["actor"]] for c in calls),
            tool_calls=tools,
            confirmed_writes=writes,
        ),
    )


def check_timeline(data):
    spans = data["timings"]
    events = data["run"]["events"]
    actors = Counter()
    for e in events:
        if e.get("kind") == "meeting":
            actors.update(_meeting_actor(e, c) for c in e["contributions"])
        else:
            actors[f"D{e['day']}-R{e['round']}-{e['uid']}"] += 1
    require(Counter(m["actor"] for m in spans["employees"]) == actors, "employee timeline differs")
    require(
        Counter((s["delegation_id"], s["ordinal"], s["tool"]) for s in spans["tools"])
        == Counter(
            (e["job"]["delegation_id"], i, r["tool"])
            for e in events
            for i, r in enumerate(e.get("job", {}).get("records", []), 1)
        ),
        "tool timeline differs",
    )
    rows = sorted(
        (c for c in data["tape"] if c["kind"] in metrics.MODEL_STAGES),
        key=lambda r: r["request_id"],
    )
    require(
        [(r["actor"], r["kind"], r["request_id"]) for r in spans["model"]]
        == [(r["actor"], r["kind"], r["request_id"]) for r in rows]
        and [r["request_id"] for r in rows] == list(range(1, len(rows) + 1)),
        "model timeline differs",
    )
    return rows


def audit(folder, source, days, *, employees_expected=None):
    verified = normal.verify(folder)
    require(verified == read(folder / "verification.json"), "recorded verification differs")
    research = analyze_verified(folder, verified)
    data = read(folder / "results.json")
    initial = company.verify_company(source)
    structured = read(source / "config.json")["simulation"].get("decision_format") == "json_schema"
    require(data["initial"] == initial["sha256"], "unexpected source")
    opts = data["options"]
    require(
        opts["days"] == days and opts["rounds"] == 2,
        "expected both daily rounds over the requested horizon",
    )
    roster = set(opts["roster"])
    require(
        (
            len(roster) == 8
            if employees_expected is None
            else roster == set(employees_expected) and len(employees_expected) == len(roster)
        )
        and len(roster) == len(opts["roster"])
        and roster,
        "wrong roster",
    )
    events = data["run"]["events"]
    with (folder / "progress.jsonl").open(encoding="utf-8") as stream:
        progress = [json.loads(line) for line in stream]
    require(
        [r["event"] for r in progress] == events
        and [item for r in progress for item in r["calls"]] == data["tape"],
        "progress differs",
    )
    ordinary = [e for e in events if e.get("kind") != "meeting"]
    observed = [(e["day"], e["round"], e["uid"]) for e in ordinary]
    expected = [(d, r, u) for d in range(1, days + 1) for r in (1, 2) for u in opts["roster"]]
    require(sorted(observed) == sorted(expected), "missing or duplicate opportunities")
    usage = data["usage"]
    if opts.get("coordination"):
        checkpoint.check_backend(usage, read(source / "config.json")["simulation"]["model"])
    model_rows = check_timeline(data)
    require(len(model_rows) == usage["calls"] == len(usage["requests"]), "model call count differs")
    failures = Counter()
    rejected_outputs = Counter()
    for t, u in zip(model_rows, usage["requests"], strict=True):
        require(u.get("request_id", t["request_id"]) == t["request_id"], "model identity differs")
        if structured:
            expected_format = t["kind"] if t["kind"] != "assistant" else None
            require(u.get("format") == expected_format, "unexpected model response format")
        require(u["status"] in {"ok", "failed"}, "unfinished provider request")
        if u["status"] == "ok" and "failure" in t:
            # choose() validates employee text after the provider has returned successfully.
            require(
                t["kind"] in {"employee", "employee_review", "meeting"}
                and t["failure"] == "ValueError",
                "unexpected post-response failure",
            )
            rejected_outputs[t["kind"]] += 1
        if u["status"] == "failed":
            require("failure" in t, "inconsistent provider result")
            reason = u["error"] if u["reason"] == "provider_error" else u["reason"]
            failures[f"{t['kind']} / {reason}"] += 1
    require(
        usage["completed"] == sum(r["status"] == "ok" for r in usage["requests"])
        and usage["reported_tokens"] == sum(r.get("tokens") or 0 for r in usage["requests"])
        and progress[-1]["requests"] == usage["calls"]
        and progress[-1]["tokens"] == usage["reported_tokens"],
        "usage summary differs",
    )
    daily = []
    for day in range(1, days + 1):
        rows = [e for e in ordinary if e["day"] == day]
        jobs = [e["job"] for e in rows if "job" in e]
        calls = [r for j in jobs for r in j["records"]]
        daily.append(
            dict(
                day=day,
                opportunities=len(rows),
                decisions=sum("plan" in e for e in rows),
                users=len({j["employee"] for j in jobs}),
                delegated=len(jobs),
                wait=sum(e["status"] == "wait" for e in rows),
                status=Counter(e["status"] for e in rows),
                calls=len(calls),
                confirmed=sum(r["ok"] for r in calls),
                reviewed=sum(e["status"] == "reviewed" for e in rows),
            )
        )
    jobs = [e["job"] for e in ordinary if "job" in e]
    calls = [r for j in jobs for r in j["records"]]
    service = verified["services"]
    all_tools = sum(len(e.get("job", {}).get("records", [])) for e in events)
    require(all_tools == service["operations"], "service log coverage")
    conditions = []
    with closing(open_snapshot(folder / "final.sqlite3")) as db:
        require(
            db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
            and not db.execute("PRAGMA foreign_key_check").fetchone(),
            "database integrity",
        )
        staff = {r[0] for r in db.execute("SELECT uid FROM staff")}
        require(roster == staff if employees_expected is None else roster <= staff, "wrong roster")
        extra = coordination(db, data)
        if research["scenario"] == "growth":
            with closing(open_snapshot(Path(source) / "day0.sqlite3")) as original:
                check_publications(
                    db,
                    original,
                    days,
                    opts["rounds"],
                    events,
                    ongoing_from=opts.get("enterprise_from"),
                    branch_materials=opts.get("branch_materials", ()),
                    support_from=opts.get("support_from"),
                )
        visibility = check_visibility(db, events)
        cited_contacts = verify_citations(db, research["assessments"])
        # Authorization is checked again by the live service paths during offline replay.
        # check_visibility validates each read and search against the publication clock.
        versions = {(v, name): rev for v, name, rev in db.execute("SELECT * FROM harness_manifest")}
        for e in events:
            actor = e["uid"]
            if "job" not in e:
                continue
            j = e["job"]
            require(
                j["employee"] == actor
                and all(versions[j["release"], k] == v for k, v in j["revisions"].items()),
                "inconsistent pin",
            )
            for r in j["records"]:
                if not r["ok"]:
                    continue
                value = r["result"]
                check_memory(db, actor, j, r)
                if r["tool"] in ("publish_component", "inspect_component"):
                    require(
                        db.execute(
                            "SELECT 1 FROM publisher WHERE employee=? AND name=?",
                            (actor, r["args"]["name"]),
                        ).fetchone(),
                        "missing maintenance grant",
                    )
                if r["tool"] == "send_mail":
                    require(
                        value["inbox_confirmed"] and value["recipient"] == r["args"]["recipient"],
                        "unconfirmed mail",
                    )
                if r["kind"] == "Gitea":
                    require(
                        db.execute(
                            "SELECT 1 FROM account WHERE uid=? AND service='Gitea'", (actor,)
                        ).fetchone(),
                        "missing code account",
                    )
        for day in daily:
            day["confirmed_writes"] = db.execute(
                """SELECT count(*) FROM service_action WHERE day=? AND outcome='write'
                   AND delegation_id NOT GLOB 'M[0-9]*-*-minutes-*'""",
                (day["day"],),
            ).fetchone()[0]
        for c in facts.cases(db) if company.has_incident(db) else ():
            ticket = c["ticket"]
            customer = db.execute(
                "SELECT uid FROM case_member JOIN responsibility USING(uid) WHERE ticket=? AND function='customer'",
                (ticket,),
            ).fetchone()[0]
            contacts = list(
                db.execute(
                    """SELECT uid,c.ref,facet,issued FROM evidence_contact
                JOIN case_record c USING(ref) WHERE ticket=?""",
                    (ticket,),
                )
            )
            findings = [r for r in research["assessments"] if r["ticket"] == ticket]
            conditions.append(
                dict(
                    ticket=ticket,
                    condition=c["regime"],
                    customer_view=evidence.reachability(db, ticket, customer),
                    readers=len({r[0] for r in contacts}),
                    facets=sorted({r[2] for r in contacts}),
                    corrected_version_readers=len({r[0] for r in contacts if r[3] > 0}),
                    findings=findings,
                )
            )
        open_notes = sum(len(employees.follow_ups(db, uid)) for uid in opts["roster"])
        # First reader per specific other-authored object version. Metadata listings do not count.
        pairs = list(
            db.execute("""SELECT w.seq,r.employee,w.day,min(r.day)
            FROM service_action w JOIN service_source s USING(object_key,version)
            JOIN service_action r ON r.seq=s.seq WHERE w.outcome='write'
            AND w.delegation_id NOT GLOB 'M[0-9]*-*-minutes-*' AND w.seq<r.seq AND w.employee<>r.employee AND s.relation='returned'
            AND w.tool NOT IN ('book_meeting','publish_component') GROUP BY w.seq,r.employee,w.day""")
        )
    components = {}
    for name in ("Tool", "Skill", "Memory", "RAG"):
        rows = [r for r in calls if r["component"] == name]
        components[name] = dict(
            attempts=len(rows),
            confirmed=sum(r["ok"] for r in rows),
            employees=len({r["employee"] for r in rows}),
        )
    spans = data["timings"]
    performance = metrics.summary(spans, usage)
    require(performance["model_peak_concurrency"] <= opts["workers"], "concurrency exceeded")
    return dict(
        verified=True,
        **extra,
        timing=performance,
        visibility=visibility,
        any_valid_decisions=any(d["decisions"] for d in daily),
        format_retries=Counter(k for e in events for k in e.get("format_retries", [])),
        rejected_decisions=decision_errors(progress, structured=structured),
        completed_reviews=sum("review" in e for e in events),
        assistant_errors=Counter(j["error"] for j in jobs if "error" in j),
        initial=data["initial"],
        trace=verified["trace"],
        operations=verified["operations"],
        daily=daily,
        conditions=conditions,
        services=service,
        scenario=research["scenario"],
        collaboration=collaboration_metrics(research, events),
        verified_channel_citations=cited_contacts,
        publications=research["publications"],
        **{k: research[k] for k in ("engineering", "feedback", "learning") if k in research},
        **(
            {k: research[k] for k in ("work_products", "publication_contacts", "continuation")}
            if research["scenario"] == "growth"
            else {}
        ),
        components=components,
        confirmed_by_tool=Counter(r["tool"] for r in calls if r["ok"]),
        confirmed_by_service=Counter(r["kind"] for r in calls if r["ok"]),
        prompts=sum(j["prompt_observed"] for j in jobs),
        users=len({j["employee"] for j in jobs}),
        employee_days=sum(d["users"] for d in daily),
        jobs_over_eight=sum(len(j["records"]) > 8 for j in jobs),
        open_notes=open_notes,
        review_reasons=Counter(e["review_reason"] for e in events if "review_reason" in e),
        returned_without_review=sum(e["status"] == "returned" for e in events),
        confirmed_by_interface=Counter(r.get("interface", r["tool"]) for r in calls if r["ok"]),
        peer_reads=len(pairs),
        cross_day_first_reads=sum(earlier < later for _, _, earlier, later in pairs),
        reviews=Counter(e["review"]["decision"] for e in events if "review" in e),
        normalized_placeholders=sum(r.get("normalized_placeholder", False) for r in calls),
        errors=Counter(r["result"].get("error") for r in calls if not r["ok"]),
        model=dict(
            requests=usage["calls"],
            completed=usage["completed"],
            tokens=usage["reported_tokens"],
            failures=failures,
            rejected_outputs=rejected_outputs,
            backoffs=sum(len(r.get("backoff_seconds", [])) for r in usage["requests"]),
        ),
        elapsed_seconds=progress[-1]["seconds"],
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--company", type=Path, required=True)
    parser.add_argument("--days", type=int, required=True)
    parser.add_argument(
        "--employee",
        action="append",
        help="Repeat for the exact active roster. Defaults to all eight staff.",
    )
    args = parser.parse_args()
    result = audit(args.folder, args.company, args.days, employees_expected=args.employee)
    print(json.dumps(result, indent=2, ensure_ascii=False))
