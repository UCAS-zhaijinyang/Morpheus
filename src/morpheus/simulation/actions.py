"""TinyAgent tools bound to one delegation and its pinned enterprise release."""

from copy import deepcopy
from functools import wraps
import inspect
import json
from time import monotonic

from illustrated_agents import NativeTools

from morpheus.world import evidence, provenance
from morpheus.world.disclosure import WRITES, can_disclose
from .releases import visible_memory
from . import resources
from .retrieval import recall_keywords, recall_shared
from .snapshot import read_material


def connected_services(definition, extensions, mail):
    """Only locally mounted services can be enabled by a published Tool definition."""
    available = {"Files", *(extension.name for extension in extensions)}
    if mail is not None:
        available.add("GreenMail")
    return {**definition, "connected": sorted(available.intersection(definition["declared"]))}


def is_write(record):
    """Include failed public operations that could not be routed to a backend."""
    return record["tool"] in WRITES or record["tool"] in {"record_finding", "write", "share"}


def build_tools(
    db,
    pin: dict,
    records: list,
    *,
    mail=None,
    extensions=(),
    on_action=None,
) -> NativeTools:
    """Share definitions within the release, not observations across delegations."""
    tools = NativeTools()
    components = deepcopy(pin["components"])
    context = {key: pin[key] for key in ("employee", "release", "delegation_id", "work_id")}
    employee = context["employee"]
    services = components["Tool"]["definition"]

    available = set(services["connected"]) & set(
        connected_services(services, extensions, mail)["connected"]
    )

    def read_file(ref: str):
        result = {"ref": ref, "content": read_material(db, employee, ref)}
        if excerpt := evidence.excerpt(db, employee, ref):
            result["excerpt"] = excerpt
        return result

    backends = {"read_file": ("Files", read_file)}
    functions = []
    for extension in extensions:
        if extension.name not in available:
            continue
        for function in extension.tools(employee):
            if function.__name__ in {
                "read_workspace",
                "write_workspace",
                "share_workspace",
                "read_document",
                "edit_document",
            }:
                if function.__name__ in backends:
                    raise ValueError("duplicate resource backend")
                backends[function.__name__] = (extension.name, function)
            else:
                functions.append((extension.name, function))

    def register(component, kind, service=None, *, routed=()):
        def add(func):
            if service and service not in available:
                return func
            if func.__name__ in tools.registry:
                raise ValueError("duplicate company tool name")
            signature = inspect.signature(func)

            @wraps(func)
            def call(*args, **kwargs):
                started = monotonic()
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
                name, handler, source = func.__name__, func, kind
                requested_ref = params.get("ref") if routed and params else None
                error = None
                if params is None or any(
                    not isinstance(v, str) or not v.strip() for v in params.values()
                ):
                    error = "Invalid tool arguments"
                elif not db.execute("SELECT 1 FROM employee WHERE id=?", (employee,)).fetchone():
                    error = "No current employee access"
                elif routed:
                    ref = params["ref"]
                    route = func(**params)
                    if not route:
                        error = "Use an exact resource ref and revision from the catalog"
                    else:
                        name, params = route
                        backend, handler = backends.get(name, (None, None))
                        source = "read" if backend == "Files" else backend or kind
                        if backend not in available:
                            error = "Resource service unavailable"
                        elif name == "share_workspace" and (
                            not ref.startswith(f"file:personal/{employee}:")
                            or ref not in resources.catalog(db, employee, services)
                        ):
                            error = "Use the current version of your own personal file"
                elif name == "search":
                    name = "search_materials"
                if not error and not can_disclose(db, name, params):
                    error = "Original account identifiers cannot be shared"
                interrupted = None
                if error:
                    result = {"error": error}
                else:
                    try:
                        result = handler(**params)
                    except PermissionError:
                        result = {"error": "Resource unavailable to this employee"}
                    except OSError as exc:
                        # Preserve the attempt, with no speculative confirmation or retransmission.
                        interrupted = exc
                        result = {"error": "Service operation unconfirmed"}
                if routed and "error" not in result:
                    resources.attach_ref(name, result, ref)
                elif (
                    routed
                    and requested_ref
                    and result.get("error")
                    in {
                        "No read access",
                        "Missing file version",
                        "Resource unavailable to this employee",
                        "Use an exact resource ref and revision from the catalog",
                        "Stale file base",
                    }
                ):
                    result = dict(
                        result,
                        requested_ref=requested_ref,
                        hint=(
                            "To create, use file:SPACE:FILENAME@0 or doc:TEAM:TITLE@0. "
                            "Keep the entire space ID and separate it from the filename with a colon. "
                            "For updates, copy the current ref from the catalog."
                            if name == "write"
                            else "Check the current catalog or search. Use a returned ref verbatim. "
                            "Ask the owner for access if needed."
                        ),
                    )
                provenance.capture(db, context, name, params or {}, result, len(records) + 1)
                records.append(
                    {
                        **context,
                        "tool": name,
                        **(
                            {"requested_ref": requested_ref}
                            if isinstance(requested_ref, str)
                            else {}
                        ),
                        **({"interface": func.__name__} if name != func.__name__ else {}),
                        "component": component,
                        "revision": components[component]["revision"],
                        "kind": source,
                        "args": params or {},
                        **({"normalized_placeholder": True} if placeholder else {}),
                        "ok": "error" not in result,
                        "result": deepcopy(result),
                    }
                )
                if on_action is not None:
                    on_action(started)
                if interrupted is not None:
                    raise interrupted
                return json.loads(json.dumps(result, sort_keys=True))

            if service:
                call.__doc__ = services.get("descriptions", {}).get(service, func.__doc__)
            if routed:
                descriptions = services.get("descriptions", {})
                overrides = [descriptions[k] for k in sorted(routed) if k in descriptions]
                if overrides:
                    if len(overrides) < len(routed):
                        overrides.insert(0, func.__doc__)
                    call.__doc__ = " ".join(overrides)
            tools.add_tool(func.__name__, call, call.__doc__)
            return call

        return add

    readable = available & {"Files", "Collaboration", "Workspace"}
    writable = readable - {"Files"}
    if readable:
        sources = components["RAG"]["definition"]["sources"]

        def search(query: str):
            """Search authorized initial materials and file or document names. Only hits contain original content. Use read on a result ref for other resources."""
            return resources.search(
                db,
                employee,
                available,
                sources,
                query,
                read_workspace=backends.get("read_workspace", (None, None))[1],
            )

        if "work_products" in sources:
            search.__doc__ = (
                "Search authorized company records and the names and contents of current files "
                "and documents. Only hits contain original content. For resources, use read with "
                "the exact returned ref to open the matching version."
            )
        register("RAG", "search")(search)
        register("Tool", "read", routed=readable)(resources.read)
    if writable:
        register("Tool", "write", routed=writable)(resources.write)
    if "Workspace" in available:
        register("Tool", "share", routed={"Workspace"})(resources.share)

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
        definition = components["Memory"]["definition"]
        memory = visible_memory(db, employee, definition)
        matches = recall_shared(memory, query)
        details = {}
        if not matches and memory.get("on_miss") == "keyword":
            fallback = recall_keywords(
                memory, query, context["work_id"], definition.get("projects", {})
            )
            if fallback is not None:
                matches = fallback
                details["fallback"] = "keyword"
        if not matches:
            if "on_miss" in memory:
                details.update(
                    status="no_match",
                    hint="授权经验中未匹配到相关内容。可用项目编号或更少的主题词改查，具体业务事实请查阅对应版本的项目资料。",
                )
            return {"error": "No matching shared memory", **details}
        return {
            "entries": [text for _, text in matches],
            "scopes": [team for team, _ in matches],
            **details,
        }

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

    for name, function in functions:
        register("Tool", name, name)(function)
    return tools
