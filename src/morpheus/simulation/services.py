"""Isolated downstream services. Offline runs check tool inputs against ordered receipts."""

from contextlib import contextmanager, ExitStack
from functools import wraps
from types import SimpleNamespace
from . import greenmail
from .browser import _Browser, local_browser
from .collaboration import Collaboration
from .correspondence import Correspondence
from .development import Development, local_gitea
from .recording import MailTransport
from .restoration import rebuild
from .storage import addresses, digest, require
from .snapshot import _meta
from .reporting import Reporting

from .workspace import Workspace


class ServiceCalls:
    def __init__(self, tape, name, client):
        self.name, self.tape, self.client = name, tape, client

    def __getattr__(self, method):
        def call(*args):
            return self.tape.call(
                self.name + "." + method, args, lambda: getattr(self.client, method)(*args)
            )

        return call


class RecordedTools:
    def __init__(self, service, tape):
        self.service, self.tape, self.name = service, tape, service.name

    def tools(self, uid):
        def bind(tool):
            @wraps(tool)
            def run(**kwargs):
                return self.tape.call(
                    self.name + "." + tool.__name__, [uid, kwargs], lambda: tool(**kwargs)
                )

            return run

        return [bind(fn) for fn in self.service.tools(uid)]


@contextmanager
def services(db, root, tape, engineers):
    ops = _meta(db, "normal_config").get("operations", {})
    spec = ops.get("reporting")
    portable = ops.get("portable", False)
    people = sorted(addresses(db))
    collab = Collaboration(db)
    teams = {
        name: sorted(collab.members(name))
        for (name,) in db.execute("SELECT DISTINCT team FROM group_member ORDER BY team")
    }
    with ExitStack() as stack:
        if tape.replaying:
            matrix = calendar = mailbox = None
            repo = Development(
                dict.fromkeys(engineers), "archive/local", "recorded", detailed=bool(spec)
            )
            browser = _Browser(None, tape.bulletins)
        else:
            from .matrix import local_matrix
            from .calendar_service import local_calendar

            matrix = stack.enter_context(local_matrix(people, teams))
            calendar = stack.enter_context(local_calendar(people))
            mailbox = stack.enter_context(greenmail.local_mailbox(list(addresses(db).values())))
            repo = stack.enter_context(
                local_gitea(engineers, source=spec["source"] if spec else None, portable=portable)
            )
            browser = stack.enter_context(local_browser(tape.bulletins))
        if portable:

            def seed():
                read = next(t for t in repo.tools(engineers[0]) if t.__name__ == "read_code")
                return read("main")

            params = [engineers, spec["source"], digest(browser.notices)]
            if tape.parent is None:
                main = tape.call("environment", params, seed)
            else:
                main = seed()
                require(
                    tape.entries[0] == dict(kind="environment", input=digest(params), value=main),
                    "repository or supplier history changed",
                )
                tape.restored = rebuild(db, tape.parent, matrix, calendar, mailbox, repo, teams)
            require(main.get("content") == spec["source"] and main.get("commit"), "wrong seed")
        collab.matrix = ServiceCalls(tape, "Matrix", matrix)
        collab.dav = ServiceCalls(tape, "CalDAV", calendar)
        wire = MailTransport(mailbox, tape)
        files = Workspace(db, root)
        development = RecordedTools(repo, tape)
        extensions = (collab, files, development, RecordedTools(browser, tape))
        if spec:
            extensions += (Reporting(db, spec, development),)
        yield SimpleNamespace(
            mail=Correspondence(db, wire),
            collab=collab,
            files=files,
            extensions=extensions,
        )
