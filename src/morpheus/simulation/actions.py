"""TinyAgent tools bound to one delegation and its pinned enterprise release."""

from copy import deepcopy
from functools import wraps
import inspect
import json
import re

from illustrated_agents import NativeTools

from morpheus.world import evidence, provenance
from morpheus.world.disclosure import can_disclose
from .releases import visible_memory
from .retrieval import TinyRagIndex, recall_shared
from .snapshot import read_material


def build_tools(
    db,
    pin: dict,
    records: list,
    *,
    mail=None,
    extensions=(),
) -> NativeTools:
    """Share definitions within the release, not observations across delegations."""
    tools = NativeTools()
    components = deepcopy(pin["components"])
    context = {key: pin[key] for key in ("employee", "release", "delegation_id", "work_id")}
    employee = context["employee"]
    services = components["Tool"]["definition"]

    def register(component, kind, service=None):
        def add(func):
            if service and service not in services["declared"]:
                return func
            signature = inspect.signature(func)

            @wraps(func)
            def call(*args, **kwargs):
                # Some providers synthesize a single string field for an empty schema.
                # Keep the original proposal on the tape and bind only the actual arguments.
                placeholder = (
                    not signature.parameters
                    and not args
                    and kwargs.keys() == {"_placeholder"}
                    and isinstance(kwargs["_placeholder"], str)
                )
                try:
                    params = signature.bind(*args, **({} if placeholder else kwargs)).arguments
                except TypeError:
                    params = None
                if params is None or any(
                    not isinstance(v, str) or not v.strip() for v in params.values()
                ):
                    result = {"error": "Invalid tool arguments"}
                elif not db.execute("SELECT 1 FROM employee WHERE id=?", (employee,)).fetchone():
                    result = {"error": "No current employee access"}
                elif not can_disclose(db, func.__name__, params):
                    result = {"error": "Original account identifiers cannot be shared"}
                elif service and service not in services["connected"]:
                    result = {"error": f"{service} is unavailable"}
                else:
                    try:
                        result = func(**params)
                    except PermissionError:
                        result = {"error": "Resource unavailable to this employee"}
                provenance.capture(
                    db, context, func.__name__, params or {}, result, len(records) + 1
                )
                records.append(
                    {
                        **context,
                        "tool": func.__name__,
                        "component": component,
                        "revision": components[component]["revision"],
                        "kind": kind,
                        "args": params or {},
                        **({"normalized_placeholder": True} if placeholder else {}),
                        "ok": "error" not in result,
                        "result": deepcopy(result),
                    }
                )
                # Canonical key order preserves the model's observed text on offline replay.
                return json.loads(json.dumps(result, sort_keys=True))

            if service:
                call.__doc__ = services.get("descriptions", {}).get(service, func.__doc__)
            tools.add_tool(func.__name__, call, call.__doc__)
            return call

        return add

    @register("RAG", "search")
    def search_materials(query: str):
        """Search current authorized records by title, term or resource ID."""
        sources = components["RAG"]["definition"]["sources"]
        rows = db.execute(
            """SELECT coalesce(e.fact,'casefiles'),m.ref,m.id,m.title,m.content
               FROM current_material m LEFT JOIN evidence e ON e.ref=m.ref
               WHERE m.employee=? ORDER BY m.ref""",
            (employee,),
        )
        docs = [
            dict(fact=fact, ref=ref, resource=uid, title=title, text=body)
            for fact, ref, uid, title, body in rows
            if fact in sources
        ]
        exact = set(re.findall(r"R[0-9]{9}@[0-9]+", query.upper()))
        tickets = set(re.findall(r"\bFB-[0-9]+\b", query.upper()))
        hits = [
            dict(ref=row["ref"], fact=row["fact"], title=row["title"], content=row["text"])
            for score, row in TinyRagIndex(docs).ranked(query)
            if score > 0
            and (not exact or row["ref"] in exact)
            and (not tickets or row["title"].split()[0] in tickets)
        ]
        return {"hits": hits} if hits else {"error": "No matching readable materials"}

    @register("Tool", "read", "Files")
    def read_file(ref: str):
        """Read an authorized ID@revision. Where present, excerpt is a copyable summary without private account fields."""
        content = read_material(db, employee, ref)
        result = {"ref": ref, "content": content}
        if excerpt := evidence.excerpt(db, employee, ref):
            result["excerpt"] = excerpt
        return result

    @register("Skill", "load")
    def load_skill():
        """Read the shared work procedure and checks for this delegation."""
        skill = components["Skill"]["definition"]
        if not skill["checks"]:
            return {"error": "No checks configured"}
        return {"name": skill["name"], "checks": list(skill["checks"])}

    @register("Memory", "recall")
    def retrieve_memory(query: str):
        """Recall authorized lessons by project or topic. Case identifiers alone do not retrieve live business facts."""
        memory = visible_memory(db, employee, components["Memory"]["definition"])
        matches = recall_shared(memory, query)
        if not matches:
            return {"error": "No matching shared memory"}
        return {"entries": [text for _, text in matches], "scopes": [team for team, _ in matches]}

    if mail is not None:

        @register("Tool", "correspond", "GreenMail")
        def send_mail(recipient: str, subject: str, body: str):
            """Send an ordinary internal message to a colleague's employee ID."""
            return mail.execute(
                employee, "send_mail", recipient=recipient, subject=subject, body=body
            )

        @register("Tool", "list", "GreenMail")
        def list_mail():
            """List ordinary mail in your own inbox."""
            return mail.execute(employee, "list_mail")

        @register("Tool", "read_message", "GreenMail")
        def read_mail(message_id: str):
            """Read your own mail by Message-ID. The returned citation identifies this letter, not its attachments."""
            return mail.execute(employee, "read_mail", message_id=message_id)

    for extension in extensions:
        if extension.name not in services["declared"]:
            continue
        for function in extension.tools(employee):
            if function.__name__ in tools.registry:
                raise ValueError("duplicate company tool name")
            register("Tool", extension.name, extension.name)(function)
    return tools
