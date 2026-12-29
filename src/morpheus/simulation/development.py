"""A disposable private Gitea repository, bound to the assigned engineers only."""

import base64
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from functools import wraps
import http.client
import inspect
import json
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
from tempfile import TemporaryDirectory
import time
from .storage import digest, service_data

DEFAULT_BINARY = Path(__file__).resolve().parents[3] / "var/lib/gitea"
_FILE = "service.py"


def _dates(ordinal):
    # Reconstruct Git objects in a new disposable instance. This clock identifies
    # commits, not employee activity (the latter comes from the service ledger).
    when = datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=ordinal)
    stamp = when.strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"dates": {"author": stamp, "committer": stamp}}


def _api(port, token):
    def request(method, path, data=None):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
        try:
            headers = {"Authorization": "token " + token, "Content-Type": "application/json"}
            conn.request(method, "/api/v1" + path, json.dumps(data) if data else None, headers)
            res = conn.getresponse()
            raw = res.read()
            if not 200 <= res.status < 300:
                raise RuntimeError(f"Gitea returned HTTP {res.status}")
            return json.loads(raw) if raw else None
        finally:
            conn.close()

    return request


def _number(value):
    if not re.fullmatch(r"[1-9][0-9]{0,8}", value):
        raise ValueError("Expected a positive issue or PR number")
    return int(value)


def _tool(fn):
    signature = inspect.signature(fn)

    @wraps(fn)
    def invoke(*args, **kwargs):
        try:
            params = signature.bind(*args, **kwargs).arguments
        except TypeError:
            return {"error": "Incorrect tool arguments"}
        if not all(isinstance(v, str) and v.strip() and len(v) <= 8192 for v in params.values()):
            return {"error": "Expected nonempty text arguments up to 8192 characters"}
        try:
            return fn(**params)
        except (OSError, http.client.HTTPException):
            return {"error": "Gitea response unknown. Verify before repeating a write."}
        except (KeyError, TypeError, json.JSONDecodeError):
            return {"error": "Unverified Gitea response"}
        except (RuntimeError, ValueError) as exc:
            return {"error": str(exc)}

    return invoke


class Development:
    name = "Gitea"

    def __init__(self, accounts, repo, version, *, detailed=False, portable=False):
        self.detailed = detailed
        self.portable, self._commits = portable, 0
        self._accounts, self.repo, self.version = accounts, repo, version

    def tools(self, uid):
        if uid not in self._accounts:
            return []
        api = self._accounts[uid]
        root = "/repos/" + self.repo
        prefix = "work-" + uid + "-"

        def code(ref):
            if ref == "main":
                ref = api("GET", root + "/branches/main")["commit"]["id"]
            if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", ref):
                raise ValueError("Use main or a full commit ID")
            row = api("GET", f"{root}/contents/{_FILE}?ref={ref}")
            return dict(
                path=_FILE,
                commit=ref,
                blob=row["sha"],
                content=base64.b64decode(row["content"]).decode("utf-8"),
            )

        @_tool
        def read_code(ref: str):
            """Read service.py at main or at the full commit ID from a pull request."""
            return code(ref)

        @_tool
        def open_issue(title: str, body: str, assignee: str):
            """Open an engineering issue assigned to an engineer's employee ID."""
            if assignee not in self._accounts:
                raise ValueError("Assignee is outside the active engineering group")
            row = api("POST", root + "/issues", dict(title=title, body=body, assignees=[assignee]))
            return dict(
                number=row["number"],
                author=row["user"]["login"],
                assignees=[a["login"] for a in row["assignees"]],
                state=row["state"],
            )

        @_tool
        def read_issue(number: str):
            """Read an engineering issue by number and its first twenty comments."""
            path = f"{root}/issues/{_number(number)}"
            row = api("GET", path)
            comments = api("GET", path + "/comments?limit=20")
            return dict(
                number=row["number"],
                author=row["user"]["login"],
                state=row["state"],
                title=row["title"],
                body=row["body"],
                total_comments=row["comments"],
                comments=[
                    dict(id=c["id"], author=c["user"]["login"], body=c["body"]) for c in comments
                ],
            )

        @_tool
        def comment_issue(number: str, body: str):
            """Comment on an engineering issue by number, without changing the issue state."""
            n = _number(number)
            row = api("POST", f"{root}/issues/{n}/comments", dict(body=body))
            return dict(number=n, id=row["id"], author=row["user"]["login"], body=row["body"])

        @_tool
        def commit_code(base_commit: str, content: str, message: str):
            """Commit replacement service.py to a new personal branch from the main commit read earlier."""
            before = code("main")
            if before["commit"] != base_commit:
                raise ValueError("Stale base commit")
            if before["content"] == content:
                raise ValueError("The change must differ from the base file")
            ordinal = self._commits + 1
            branch = prefix + (
                digest([uid, ordinal, base_commit, content, message])[:12]
                if self.portable
                else secrets.token_hex(6)
            )
            row = api(
                "PUT",
                f"{root}/contents/{_FILE}",
                dict(
                    branch="main",
                    new_branch=branch,
                    sha=before["blob"],
                    content=base64.b64encode(content.encode()).decode(),
                    message=message,
                    **(_dates(ordinal) if self.portable else {}),
                ),
            )
            ref = row["commit"]["sha"]
            head = api("GET", f"{root}/branches/{branch}")["commit"]["id"]
            if (
                head != ref
                or code(ref)["content"] != content
                or code("main")["commit"] != base_commit
            ):
                raise RuntimeError("Branch write could not be verified")
            self._commits = ordinal
            return dict(branch=branch, commit=ref, base_commit=base_commit, author=uid, path=_FILE)

        def pull(n):
            row = api("GET", f"{root}/pulls/{n}")
            return dict(
                number=row["number"],
                author=row["user"]["login"],
                state=row["state"],
                branch=row["head"]["ref"],
                commit=row["head"]["sha"],
                base=row["base"]["ref"],
            )

        @_tool
        def open_pull(branch: str, title: str, body: str):
            """Propose the caller's work branch for review against main. Does not merge."""
            if not re.fullmatch(re.escape(prefix) + r"[0-9a-f]{12}", branch):
                raise ValueError("Use your own returned work branch")
            row = api(
                "POST", root + "/pulls", dict(head=branch, base="main", title=title, body=body)
            )
            return pull(row["number"])

        @_tool
        def read_pull(number: str):
            """Inspect a pull request, its exact proposed service.py and existing review states."""
            n = _number(number)
            pr = pull(n)
            reviews = api("GET", f"{root}/pulls/{n}/reviews")
            return dict(
                **pr,
                content=code(pr["commit"])["content"],
                reviews=[
                    dict(
                        id=r["id"],
                        reviewer=r["user"]["login"],
                        state=r["state"],
                        commit=r["commit_id"],
                        **({"body": r["body"]} if self.detailed else {}),
                    )
                    for r in reviews
                ],
            )

        if self.detailed:
            read_pull.__doc__ = "Inspect a pull request, exact service.py, review decisions, review bodies and their commit IDs."

        @_tool
        def review_pull(number: str, commit: str, decision: str, body: str):
            """Review another engineer's exact PR commit. Choose approve, request_changes or comment."""
            options = {
                "approve": "APPROVED",
                "request_changes": "REQUEST_CHANGES",
                "comment": "COMMENT",
            }
            if decision not in options:
                raise ValueError("Expected approve, request_changes or comment")
            n = _number(number)
            pr = pull(n)
            if pr["author"] == uid or pr["commit"] != commit or pr["state"] != "open":
                raise ValueError("Expected another engineer's open PR at the reviewed commit")
            row = api(
                "POST",
                f"{root}/pulls/{n}/reviews",
                dict(commit_id=commit, event=options[decision], body=body),
            )
            if (
                row["user"]["login"] != uid
                or row["commit_id"] != commit
                or row["state"] != options[decision]
            ):
                raise RuntimeError("Review could not be verified")
            return dict(number=n, id=row["id"], reviewer=uid, commit=commit, state=row["state"])

        return [
            read_code,
            open_issue,
            read_issue,
            comment_issue,
            commit_code,
            open_pull,
            read_pull,
            review_pull,
        ]


@contextmanager
def local_gitea(engineers: list[str], binary=DEFAULT_BINARY, *, source=None, portable=False):
    """Create isolated test accounts and a private repository on a loopback-only server."""
    if (
        not engineers
        or len(set(engineers)) != len(engineers)
        or not all(re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,37}", u) for u in engineers)
    ):
        raise ValueError("Expected unique engineering employee IDs")
    with TemporaryDirectory(prefix="morpheus-dev-") as tmp:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        env = dict(
            HOME=tmp,
            PATH=os.environ["PATH"],
            GITEA_WORK_DIR=tmp,
            GIT_CONFIG_NOSYSTEM="1",
            TMPDIR=tmp,
            LANG="en_US.UTF-8",
        )
        config = Path(tmp) / "app.ini"
        cli = [str(Path(binary).resolve()), "-w", tmp, "-c", str(config)]
        config.write_text(f"""RUN_MODE = prod
[database]
DB_TYPE = sqlite3
PATH = {tmp}/repo.db
[server]
HTTP_ADDR = 127.0.0.1
HTTP_PORT = {port}
ROOT_URL = http://127.0.0.1:{port}/
DISABLE_SSH = true
OFFLINE_MODE = true
[security]
INSTALL_LOCK = true
SECRET_KEY = {secrets.token_hex(32)}
INTERNAL_TOKEN = {secrets.token_hex(48)}
[service]
DISABLE_REGISTRATION = true
REQUIRE_SIGNIN_VIEW = true
[mailer]
ENABLED = false
[actions]
ENABLED = false
[picture]
DISABLE_GRAVATAR = true
[log]
LEVEL = Warn
""")

        def admin(*args):
            return subprocess.run(
                cli + list(args),
                env=env,
                cwd=tmp,
                check=True,
                capture_output=True,
                text=True,
                timeout=35,
            ).stdout.strip()

        def token(uid, name, scopes):
            return admin(
                "admin",
                "user",
                "generate-access-token",
                "--username",
                uid,
                "--token-name",
                name,
                "--scopes",
                scopes,
                "--raw",
            ).splitlines()[-1]

        admin("migrate")
        clients = {}
        for uid in engineers:
            admin(
                "admin",
                "user",
                "create",
                "--username",
                uid,
                "--email",
                uid + "@example.invalid",
                "--random-password",
                "--must-change-password=false",
            )
            clients[uid] = _api(
                port, token(uid, "harness", "write:repository,write:issue,read:user")
            )
        owner = engineers[0]
        seed = _api(port, token(owner, "setup", "write:repository,write:user,read:issue"))
        proc = subprocess.Popen(
            cli + ["web"], cwd=tmp, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        try:
            for _ in range(160):
                if proc.poll() is not None:
                    raise RuntimeError("Local Gitea stopped at startup")
                try:
                    version = seed("GET", "/version")["version"]
                    break
                except OSError:
                    time.sleep(0.125)
            else:
                raise TimeoutError("Gitea startup timed out")
            repo = owner + "/service"
            seed(
                "POST",
                "/user/repos",
                dict(name="service", private=True, auto_init=not portable, default_branch="main"),
            )
            for uid in engineers[1:]:
                seed("PUT", f"/repos/{repo}/collaborators/{uid}", {"permission": "write"})
            seed(
                "POST",
                f"/repos/{repo}/contents/{_FILE}",
                dict(
                    message="Initial repository state",
                    **(_dates(0) if portable else {}),
                    content=base64.b64encode(
                        (source or service_data()["repository_source"]).encode()
                    ).decode(),
                ),
            )
            yield Development(
                clients, repo, version, detailed=source is not None, portable=portable
            )
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
