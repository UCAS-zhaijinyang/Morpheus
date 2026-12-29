"""Cooperative employee sessions with concurrent model I/O and one world owner."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from queue import SimpleQueue

from greenlet import getcurrent, greenlet

from .metrics import model_request_id


def _request(run, span, clock):
    # Only the stateless provider call leaves the coordinator thread. SQLite,
    # browser objects, service mutations and employee continuations never do.
    token = model_request_id.set(span["request_id"])
    span["start"] = clock()
    try:
        return run()
    finally:
        span["end"] = clock()
        model_request_id.reset(token)


class Scheduler:
    """Resume a session when its model returns. Replay follows the recorded order."""

    def __init__(self, tape, workers):
        self.tape = tape
        self.workers = workers
        self.ready = SimpleQueue()
        self.next_id = len(tape.timings["model"])

    def __enter__(self):
        self.pool = (
            nullcontext()
            if self.tape.replaying
            else ThreadPoolExecutor(max_workers=self.workers, thread_name_prefix="morpheus-model")
        )
        self.pool.__enter__()
        self.tape.schedule = self.submit
        return self

    def __exit__(self, *exc):
        self.tape.schedule = None
        self.tape.actor = None
        return self.pool.__exit__(*exc)

    def submit(self, header, run):
        """Suspend the synchronous assistant stack until the coordinator delivers a result."""
        self.next_id += 1
        header["request_id"] = self.next_id
        if not self.tape.replaying:
            span = dict(
                actor=header["actor"],
                kind=header["kind"],
                request_id=self.next_id,
                queued=self.tape.elapsed(),
            )
            self.tape.timings["model"].append(span)
            future = self.pool.submit(_request, run, span, self.tape.elapsed)
            future.add_done_callback(lambda done: self.ready.put((header["actor"], done.result)))
        return getcurrent().parent.switch()

    def _next(self):
        if self.tape.replaying:
            try:
                row = self.tape.entries[self.tape.position]
                return row["actor"], None
            except (IndexError, KeyError):
                raise LookupError("missing scheduled response") from None
        return self.ready.get()

    def round(self, order, step, day, turn, minute, *, prefix=None):
        """Limit active employees, not the number of model requests or tool calls."""
        remaining = iter(order)
        active = {}
        starts = {}

        def resume(actor, *args):
            self.tape.actor = actor
            session = active[actor]
            result = session.switch(*args)
            if session.dead:
                del active[actor]
                if not self.tape.replaying:
                    self.tape.timings["employees"].append(
                        dict(actor=actor, start=starts[actor], end=self.tape.elapsed())
                    )
                return result
            return None

        while True:
            while len(active) < self.workers:
                uid = next(remaining, None)
                if uid is None:
                    break
                actor = f"{prefix or f'D{day}-R{turn}'}-{uid}"
                active[actor] = greenlet(step)
                starts[actor] = self.tape.elapsed()
                event = resume(actor, uid, day, turn, minute)
                if event is not None:
                    yield event
            if not active:
                return
            actor, answer = self._next()
            if actor not in active:
                raise LookupError("response outside active employee session")
            event = resume(actor, answer)
            if event is not None:
                yield event
