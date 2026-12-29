"""Small model substitute used only by isolated native-tool tests."""

from contextlib import closing, contextmanager
import json
import sqlite3

from illustrated_agents import Response

from morpheus.simulation import company


@contextmanager
def company_db(*, incident=False, proposals=False):
    with closing(sqlite3.connect(":memory:")) as db:
        cfg = company.load_config(company.INCIDENT if incident else company.DEFAULT)
        if proposals:
            cfg["simulation"]["memory_proposals"] = True
        company.generate(db, cfg)
        yield db


class ToolTurns:
    def __init__(self, calls):
        self.calls = iter(calls)
        self.index = 0

    def generate(self, messages, tools=None, **kwargs):
        call = next(self.calls, None)
        if call is None:
            return Response(content="工具调用结束。")
        name, arguments = call
        assert name in {tool["function"]["name"] for tool in tools}
        self.index += 1
        return Response(
            tool_call={
                "id": f"test-{self.index}",
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(arguments, ensure_ascii=False)},
            }
        )
