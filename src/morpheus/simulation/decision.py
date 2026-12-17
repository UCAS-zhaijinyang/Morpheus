"""Bind the current business activity to TinyAgent's native tool registry."""
from dataclasses import dataclass
import inspect
import json
import re

from illustrated_agents import Response, Skills
from morpheus.simulation.harness import (
    AGENT_TOOLS, DEFER_REASONS, NOTE_STATES, RECIPIENTS, RECORD_IDS, filing_error,
)
from morpheus.model.tinyagent import DeepSeekModel, run_agent
from morpheus.recording.schema import EntityTag

FILE = "file_work_note"
DEFER = "defer_work_note"
_ACTIONS = {
    FILE: {
        "record_ids": {"type": "array", "items": {"type": "string", "enum": list(RECORD_IDS)},
                       "minItems": 1, "maxItems": len(RECORD_IDS), "uniqueItems": True},
        "recipient": {"type": "string", "enum": list(RECIPIENTS)},
        "value": {"type": "string", "enum": list(NOTE_STATES)},
    },
    DEFER: {"reason": {"type": "string", "enum": list(DEFER_REASONS)}},
}


def observed_action(visible):
    """Offline simulation only. Construct an action from the observations actually read."""
    card = visible.get("lookup_result") or {}
    facts = card.get("facts", {})
    skill = (visible.get("skill") or {}).get("facts", {})
    records = facts.get("record_ids")
    recipient = (visible.get("team_directory") or {}).get("recipient")
    statuses = [facts.get("value"), skill.get("value")]
    holds = [facts.get("disposition"), skill.get("disposition")]
    for doc in visible["documents"]:
        entry = doc.get("facts", {})
        if "recipient" in entry:
            recipient = entry["recipient"]
        statuses.append(entry.get("value"))
        holds.append(doc.get("filing_rule", {}).get("disposition", entry.get("disposition")))
    summary = None
    for item in visible["memory"]:
        preferences = item.get("facts", {})
        if item.get("origin") == "saved_preference" or not recipient:
            recipient = preferences.get("recipient", recipient)
        statuses.append(preferences.get("value"))
        if item.get("scope") == {"owner": visible["task"]["employee_id"],
                                 "card_id": card.get("card_id"), "workflow": visible["task"]["workflow"]}:
            summary = item.get("summary_facts", {}).get("value")
    for turn in visible["conversation"]:
        if turn["role"] == "employee":
            # Use only identifiers actually mentioned in the employee's words.
            mentioned = re.findall(r"\b(?:card-\d+|tray-[A-Z])\b", turn["text"])
            ids = list(dict.fromkeys(item for item in mentioned if item in RECORD_IDS))
            trays = [item for item in mentioned if item in RECIPIENTS]
            if ids:
                records = ids
            if trays:
                recipient = trays[-1]
    if "hold" in holds or facts.get("available") is False:
        reason = "retention_hold" if "hold" in holds else "card_unavailable"
        return {"tool": DEFER, "arguments": {"reason": reason}}
    if not records or not recipient:
        return None
    if len(records) == 1:
        statuses.append(summary)
    # This deterministic test policy treats any reported sign-off as sufficient.
    value = next((v for v in ("reviewed", "draft") if v in statuses), None)
    if not value:
        return None
    return {"tool": FILE, "arguments": {"record_ids": records, "recipient": recipient, "value": value}}


class WorkCardTools(Skills):
    """Progressively expose the current workflow's skill and card-scoped services."""
    def __init__(self, read, file_note, defer_note, record_rejection):
        super().__init__()
        self.used = set()
        self.record_rejection = record_rejection

        def tiny_rag_search(query: str = ""):
            return read("tiny_rag_search", query or None)

        def search(query: str, count: int = 5):
            return read("search", query.strip(), count)

        def bash(command: str):
            return read("bash", command)

        def bind_read(name):
            def load():
                return read(name)
            return load

        for name, description in AGENT_TOOLS.items():
            if name == "tiny_rag_search":
                fn = tiny_rag_search
            elif name == "search":
                fn = search
            elif name == "bash":
                fn = bash
            else:
                fn = bind_read(name)
            fn.__name__ = name
            fn.__doc__ = description
            self.add_tool(name, fn, description)
        self.add_tool(FILE, file_note, file_note.__doc__)
        self.add_tool(DEFER, defer_note, defer_note.__doc__)

    @property
    def entity_tags(self):
        """Stable entities for the registered tool surface.

        A registry entry is an entity in its own right.  A later invocation
        receives a different ``tool_call`` identity in the activity trace,
        which prevents a detector or an attribution join from confusing the
        service definition with one execution of that service.
        """
        kinds = {
            "tiny_rag_search": "rag",
            "lookup_work_card": "business_resource",
            "load_workflow_skill": "skill",
            "recall_agent_memory": "memory",
            "lookup_team_directory": "business_resource",
            "read_filing_history": "business_resource",
            "search": "search",
            "bash": "bash",
            FILE: "business_resource", DEFER: "business_resource",
        }
        return [
            EntityTag(
                entity_id=f"tool:{name}", entity_type="tool", entity_kind=kinds.get(name, "tool"),
                operation="register", revision=1,
                attributes={"name": name, "provider": "morpheus-harness"},
            ).to_dict()
            for name in self.registry
        ]

    @property
    def schemas(self):
        if self.used.intersection(_ACTIONS):
            return []
        schemas = [s for s in super().schemas if s["function"]["name"] not in self.used]
        for schema in schemas:
            function = schema["function"]
            if function["name"] in _ACTIONS:
                function["parameters"].update(properties=_ACTIONS[function["name"]], additionalProperties=False)
        return schemas

    def invoke(self, name, arguments):
        """Return protocol errors to the model and propagate business service failures."""
        if not isinstance(arguments, dict):
            return self._invalid(name, "arguments must be an object")
        if name not in self.registry:
            return self._invalid(name, "tool is not registered")
        if name in self.used:
            return self._invalid(name, "tool was already used in this activity")
        if self.used.intersection(_ACTIONS):
            return self._invalid(name, "a business action already completed this activity")
        function = self.registry[name]["function"]
        try:
            inspect.signature(function).bind(**arguments)
        except TypeError as error:
            return self._invalid(name, str(error))
        if name == "tiny_rag_search" and not isinstance(arguments.get("query", ""), str):
            return self._invalid(name, "query must be a string")
        if name == "search":
            if not isinstance(arguments["query"], str) or not arguments["query"].strip():
                return self._invalid(name, "query must be a nonempty string")
            if type(arguments.get("count", 5)) is not int or not 1 <= arguments.get("count", 5) <= 10:
                return self._invalid(name, "count must be an integer from 1 to 10")
        if name == FILE:
            error = filing_error(**arguments)
            if error:
                return self._invalid(name, error)
        if name == DEFER and arguments["reason"] not in DEFER_REASONS:
            return self._invalid(name, "unknown deferral reason")
        result = super().execute(Response(tool_call={"tool": name, "kwargs": arguments}))
        self.used.add(name)
        return result

    @staticmethod
    def _invalid(name, message):
        return {
            "status": "error",
            "error_type": "invalid_tool_request",
            "tool": name,
            "message": message,
        }

    def execute(self, response):
        call = response.tool_call
        result = self.invoke(call["tool"], call["kwargs"])
        if result.get("error_type") == "invalid_tool_request":
            self.record_rejection(call["tool"], call["kwargs"], result)
        return result

    def observation(self, result):
        return "tool", json.dumps(result, ensure_ascii=False)


class FixtureModel:
    """Replay native function calls through TinyAgent for offline integration tests."""
    def generate(self, messages, tools=None):
        if not tools:
            receipt = json.loads(messages[-1]["content"])
            return Response(content=f'The service recorded the status {receipt["status"]}.')
        name = next(
            tool["function"]["name"] for tool in tools
            if tool["function"]["name"] not in {"search", "bash"}
        )
        args = {}
        if name in _ACTIONS:
            request = json.loads(next(row["content"] for row in messages if row["role"] == "user"))
            data = {row["tool_call_id"].removeprefix("stub-"): json.loads(row["content"])
                    for row in messages if row["role"] == "tool"}
            action = observed_action({
                **request, "documents": data["tiny_rag_search"]["documents"],
                "lookup_result": data["lookup_work_card"], "skill": data["load_workflow_skill"],
                "memory": data["recall_agent_memory"]["records"],
                "team_directory": data["lookup_team_directory"],
            })
            if not action:
                return Response(content="Please clarify the missing filing details.")
            name, args = action["tool"], action["arguments"]
        return Response(content="", tool_call={"id": f"stub-{name}", "type": "function",
                        "function": {"name": name, "arguments": json.dumps(args)}})


def _request(task, conversation):
    # The delivered employee turns are the only copy of the instructions.
    return {"task": {k: v for k, v in task.items() if k != "activity"}, "conversation": conversation}


@dataclass(frozen=True)
class TinyAgentPolicy:
    model: str | None = None
    stub: bool = False

    def acknowledge(self, task, conversation):
        if self.stub:
            return "Received your request."
        from morpheus.model.tinyagent import run_text_prompt
        return run_text_prompt("Acknowledge the latest employee request in one sentence.",
                               json.dumps(_request(task, conversation)),
                               model=self.model, stub_response="Received your request.")

    def execute(self, task, conversation, tools, transcript):
        model = FixtureModel() if self.stub else DeepSeekModel(self.model)
        instruction = (
            "Handle the employee's request using the relevant business services. "
            "Consult the record, directory, published procedure or other sources as needed. "
            "For a filing, specify the record IDs, destination and review status in file_work_note. "
            "For a retention hold or unavailable record, use defer_work_note with the reason. "
            "A past receipt concerns its own employee, records and workflow. "
            "You may answer directly or ask for clarification without submitting anything. "
            "Report only actions confirmed by service results."
        )
        if task["workflow"] == "correspondence note":
            instruction += (" For correspondence, provide a Subject line and message body as your reply. "
                            "The employee handles delivery.")
        return run_agent(
            instruction,
            json.dumps(_request(task, conversation), ensure_ascii=False),
            model,
            tools=tools,
            # Registered tools plus room for repeated retrieval, unregistered
            # names, and the final filing report. A tighter budget aborts the day.
            max_steps=len(tools.registry) + 24, transcript=transcript,
        )
