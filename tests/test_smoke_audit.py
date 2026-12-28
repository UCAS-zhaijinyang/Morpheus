"""Archive integrity, model availability and business activity are separate claims."""

from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from morpheus.simulation import company, normal
from morpheus.simulation.collaboration import Collaboration
from morpheus.simulation.correspondence import Correspondence
from morpheus.simulation.storage import encode
from morpheus.simulation.workspace import Workspace
from scripts.audit_smoke import audit, decision_errors


@contextmanager
def local_state(db, root, tape, engineers):
    files = Workspace(db, root)
    collab = Collaboration(db)
    yield SimpleNamespace(
        files=files, collab=collab, mail=Correspondence(db, None), extensions=(files, collab)
    )


@pytest.mark.parametrize("available", [False, True])
def test_smoke_audit_wait_and_outage(tmp_path, monkeypatch, available):
    class Choices:
        def __init__(self, model):
            self.rows = []

        def choose(self, prompt):
            if not available:
                self.rows.append(
                    dict(status="failed", error="RuntimeError", reason="provider_error")
                )
                raise RuntimeError("unavailable")
            self.rows.append(dict(status="ok", tokens=2))
            return encode(dict(action="wait", project="", request="", reason="等待\u2028反馈"))

        def usage(self):
            n = len(self.rows)
            return dict(
                requests=self.rows,
                calls=n,
                completed=n if available else 0,
                reported_tokens=2 * n if available else 0,
            )

    monkeypatch.setattr(normal, "CompanyModel", Choices)
    monkeypatch.setattr(normal, "services", local_state)
    src, out = tmp_path / "company", tmp_path / "group"
    company.create_company(src, company.load_config())
    normal.run(src, out, days=1, rounds=2)
    result = audit(out, src, 1)
    assert result["verified"] and result["any_valid_decisions"] is available
    assert result["daily"][0]["wait"] == (16 if available else 0)
    assert result["model"]["completed"] == (16 if available else 0)
    assert not result["users"]
    assert not result["rejected_decisions"]
    with (out / "progress.jsonl").open("a") as stream:
        stream.write(encode({"event": {}, "calls": []}) + "\n")
    with pytest.raises(ValueError, match="progress differs"):
        audit(out, src, 1)


def test_rejected_json_is_distinct_from_transport_error():
    row = dict(
        event=dict(status="decision_error", view={}), calls=[dict(kind="employee", value="invalid")]
    )
    assert decision_errors([row]) == {"employee / invalid JSON": 1}
