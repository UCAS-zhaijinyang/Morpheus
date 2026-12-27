"""Bounded model concurrency with one authoritative, chronological company log."""

from collections import defaultdict, Counter
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from contextlib import contextmanager
from copy import copy
from dataclasses import replace
from io import StringIO
import json
import os
from pathlib import Path
from time import time
from uuid import uuid4

from .audit import encode
from .checkpoint import Tape, fingerprint
from .run import execute_full_activity

DEFAULT_WORKERS = 6
MAX_WORKERS = 10


def checked_workers(value):
    if type(value) is not int or not 1 <= value <= MAX_WORKERS:
        raise ValueError(f"Expected 1 to {MAX_WORKERS} workers per company")
    return value


def input_changed(error):
    return str(error) in (
        "input drift during activity replay",
        "unused model decision during replay",
    )


def publish(path, data):
    path = Path(path)
    tmp = path.with_name("." + path.name + "." + uuid4().hex)
    try:
        tmp.write_text(encode(data) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def snapshot(company, space):
    """Detach every per-activity mutation. Static planning inputs are shared read-only."""
    c, w = copy(company), copy(space)
    c.assets = {
        uid: replace(
            a,
            readers=a.readers.copy(),
            editors=a.editors.copy(),
            revoked=a.revoked.copy(),
        )
        for uid, a in company.assets.items()
    }
    for name, kind in (("mail", list), ("exports", list), ("collaborations", set)):
        setattr(
            c,
            name,
            defaultdict(kind, {k: v.copy() for k, v in getattr(company, name).items()}),
        )
    c.replacements = company.replacements.copy()
    # Day rollover can publish replacement IDs. A detached branch must not
    # change the original company's lookup tables, even across a day boundary.
    c.successors = company.successors.copy()
    c.projects = defaultdict(list, {k: v.copy() for k, v in company.projects.items()})
    c.department_resources = defaultdict(
        list, {k: v.copy() for k, v in company.department_resources.items()}
    )
    c.agenda = copy(company.agenda)
    c.agenda.company = c
    c.agenda.live = {}
    c.agenda.receipts = company.agenda.receipts.copy()
    c.agenda.pending = company.agenda.pending.copy()
    c.agenda.last_work = defaultdict(
        dict, {k: v.copy() for k, v in company.agenda.last_work.items()}
    )
    w.company = c
    w.current, w.memory = space.current.copy(), space.memory.copy()
    w._heads = space._heads.copy()
    return c, w


class Buffer:
    """Stage placements and event references without touching the output files."""

    stable_references = True

    def __init__(self, counter):
        self.counter = counter
        self.placements = []

    def placement(self, row):
        self.placements.append(row)


def activity(company, space, slot, trace, jobs, args, counter, candidate=None):
    output = Buffer(counter)
    with StringIO() as log:
        tape = Tape.activity(log, candidate, args.activity_token_budget)
        session = execute_full_activity(
            company, space, output, trace, slot, jobs, args, False, tape
        )
        row = json.loads(log.getvalue())
        return session, row


class CalendarBatch:
    """Parallel proposals, verified sequential replay, and resumable activity checkpoints."""

    protocol = "calendar-ordered-v1"

    def __init__(
        self, folder, workers=DEFAULT_WORKERS, *, replay_only=False, stop=None
    ):
        self.folder = Path(folder)
        self.workers = checked_workers(workers)
        self.replay_only = replay_only
        self.stop = stop or (lambda: None)
        self.committed = self.days = self.reused = self.stale = self.people = 0

    @contextmanager
    def open(self, directory, key, summary):
        self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.run_dir = directory
        identity = self.folder / "identity.json"
        spec = dict(plan=key, protocol=self.protocol)
        if identity.exists():
            if json.loads(identity.read_text()) != spec:
                raise ValueError(
                    "Batch inputs differ from the saved calendar, placements or model"
                )
        elif self.replay_only or any(self.folder.glob("day_*/*.json")):
            raise ValueError("Missing batch identity")
        else:
            publish(identity, spec)
        self.meta = summary
        progress = self.folder / "progress.json"
        previous = json.loads(progress.read_text()) if progress.is_file() else {}
        self.recover_until = max(
            previous.get("committed", 0), previous.get("recover_until", 0)
        )
        self.stale = previous.get("invalidated", 0)
        with (directory / "private/decisions.jsonl").open("x") as self.log:
            self.log.write(encode(dict(plan=key)) + "\n")
            self.log.flush()
            with ThreadPoolExecutor(
                self.workers, thread_name_prefix="agenda"
            ) as self.pool:
                self.report(None, 0)
                yield self
        if (
            self.committed != summary["activities"]
            or self.days != summary["person_days"]
        ):
            raise ValueError("Incomplete company calendar")

    def summary(self):
        return dict(
            committed=self.committed,
            written_days=self.days,
            complete_employees=self.people,
            reused_activities=self.reused,
            invalidated=self.stale,
        )

    def report(self, slot, queued):
        publish(
            self.folder / "progress.json",
            dict(
                **self.summary(),
                updated=time(),
                run=str(self.run_dir.resolve()),
                activities=self.meta["activities"],
                person_days=self.meta["person_days"],
                ordinal=slot.ordinal if slot else 0,
                clock=slot.time if slot else None,
                queued=queued,
                recover_until=self.recover_until,
            ),
        )

    def propose(self, company, space, slot, trace, jobs, args, path):
        self.stop()
        _, row = activity(company, space, slot, trace, jobs, args, 0)
        # Preserve completed decisions even if further requests have been paused.
        publish(path, row)
        return row

    def day(self, company, space, slots, output, jobs, args, assessments):
        ordinal = slots[0].ordinal
        folder = self.folder / f"day_{ordinal:02d}"
        folder.mkdir(exist_ok=True, mode=0o700)
        traces = [f"D{ordinal}T{i}" for i in range(len(slots))]
        files = [folder / (t + ".json") for t in traces]
        projects = [company.agenda.project_for(s) for s in slots]
        handoffs = {
            company.agenda.items[s.key].handoff: i
            for i, s in enumerate(slots)
            if company.agenda.items[s.key].side == "send"
        }
        remaining = Counter(s.user for s in slots)
        self.day_count = len(remaining)
        tasks = {}

        def submit(i, view):
            self.stop()
            tasks[i] = self.pool.submit(
                self.propose, *view, slots[i], traces[i], jobs, args, files[i]
            )

        # A slow activity must not idle the other projects. Work forward within
        # this day, but never start a review ahead of its committed sender.
        # A project's completed drafts are replayed on a private copy of the
        # latest committed state. They cannot write the company log or change
        # another project's view. Each draft is still rechecked at commit.
        def fill(cursor):
            blocked = set()
            earlier = defaultdict(list)
            running = sum(not f.done() for f in tasks.values())
            for i in range(cursor, len(slots)):
                if running >= self.workers:
                    return
                project = projects[i]
                if project in blocked:
                    continue
                if i in tasks:
                    future = tasks[i]
                    if future.done() and future.exception() is None:
                        earlier[project].append(i)
                    else:
                        blocked.add(project)
                    continue
                blocked.add(project)
                # Existing checkpoints are consumed only in the ordered path.
                if files[i].exists():
                    continue
                obj = company.agenda.items[slots[i].key]
                if obj.side == "review" and handoffs.get(obj.handoff, -1) >= cursor:
                    continue
                view = snapshot(company, space)
                counter = output.counter
                try:
                    for j in earlier[project]:
                        prior, _ = activity(
                            *view,
                            slots[j],
                            traces[j],
                            jobs,
                            args,
                            counter,
                            tasks[j].result(),
                        )
                        counter = prior.output.counter
                except ValueError as error:
                    if not input_changed(error):
                        raise
                    # A preceding draft needs independent revalidation first.
                    continue
                submit(i, view)
                running += 1

        def await_head(i):
            # Refill on any completion, including while the head slot is being
            # regenerated after a conflict. Only the head can be committed.
            while i not in tasks or not tasks[i].done():
                self.stop()
                fill(i)
                if i in tasks and tasks[i].done():
                    break
                active = [f for f in tasks.values() if not f.done()]
                if active:
                    wait(active, timeout=2, return_when=FIRST_COMPLETED)
                elif i not in tasks:
                    raise RuntimeError("Calendar scheduler cannot make progress")
            return tasks.pop(i).result()

        for i, slot in enumerate(slots):
            self.stop()
            hit = i not in tasks and files[i].is_file()
            if hit:
                row = json.loads(files[i].read_text())
            else:
                if self.replay_only:
                    raise ValueError(f"Missing completed activity {traces[i]}")
                row = await_head(i)
            if row.get("trace") != traces[i] or row.get("digest") != fingerprint(
                [traces[i], row.get("calls")]
            ):
                raise ValueError("Invalid batch checkpoint")
            for attempt in range(2):
                c, w = snapshot(company, space)
                try:
                    session, checked = activity(
                        c, w, slot, traces[i], jobs, args, output.counter, row
                    )
                    if row != checked:
                        raise ValueError("Decision transcript changed")
                    break
                except ValueError as error:
                    if self.replay_only or attempt or not input_changed(error):
                        raise
                    # An earlier cross-project change reached a model-visible input.
                    # Discard the entire private draft, then infer from the latest state.
                    self.stale += 1
                    hit = False
                    submit(i, snapshot(company, space))
                    row = await_head(i)
            company, space = c, w
            for record in session.output.placements:
                output.placement(record)
            output.counter = session.output.counter
            session.output = output
            assessments[slot.user].extend(session.close())
            self.log.write(encode(row) + "\n")
            self.log.flush()
            self.committed += 1
            self.reused += int(hit)
            remaining[slot.user] -= 1
            self.people += int(remaining[slot.user] == 0)
            self.last = slot
            self.report(slot, len(tasks))
        return company, space

    def day_written(self, output):
        for stream in (
            output.rows,
            output.days,
            output.labels,
            output.source_days,
            output.outcomes,
            output.execution,
            output.relations,
            output.versions,
            output.document_versions,
            *output.tables.values(),
        ):
            if hasattr(stream, "flush"):
                stream.flush()
        self.days += self.day_count
        self.report(self.last, 0)
