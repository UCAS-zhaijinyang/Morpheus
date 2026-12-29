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
from .storage import addresses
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
    spec = _meta(db, "normal_config").get("operations", {}).get("reporting")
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
            browser = _Browser(None)
        else:
            from .matrix import local_matrix
            from .calendar_service import local_calendar

            matrix = stack.enter_context(local_matrix(people, teams))
            calendar = stack.enter_context(local_calendar(people))
            mailbox = stack.enter_context(greenmail.local_mailbox(list(addresses(db).values())))
            repo = stack.enter_context(
                local_gitea(engineers, source=spec["source"] if spec else None)
            )
            browser = stack.enter_context(local_browser())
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
