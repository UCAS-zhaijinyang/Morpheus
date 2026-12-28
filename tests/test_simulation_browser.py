"""The supplier browser is read-only and accepts just the synthetic bulletin IDs."""

from hashlib import sha256

from morpheus.simulation import browser
from morpheus.simulation.assistant import delegate
from helpers import company_db, ToolTurns


def test_supplier_bulletins_are_offline_and_rendered_under_the_active_delegation():
    with company_db() as db, browser.local_browser() as service:
        [read] = service.tools("incmd-1")
        assert service.name == "Browser" and read.__name__ == "browse_page"
        calls = [("browse_page", {"page": key}) for key in ("status", "release-notes")]
        job = delegate(
            db,
            "incmd-1",
            "核对供应商公告",
            "vendor",
            ToolTurns(calls),
            work_id="continuity",
            extensions=[service],
        )
        assert len(job["records"]) == 2 and not job.get("error")
        for row, (_, args) in zip(job["records"], calls):
            assert row["ok"] and row["employee"] == "incmd-1" and row["component"] == "Tool"
            assert row["kind"] == "Browser" and row["release"] == "release-1"
            result = row["result"]
            assert result["page"] == args["page"] and result["version"] == 1
            assert result["date"] in result["text"] and result["service"] in result["text"]
            assert result["sha256"] == sha256(result["text"].encode()).hexdigest()
            assert "<main>" not in result["text"]
        [peer] = service.tools("sre-3")
        assert peer("status") == job["records"][0]["result"]
        assert job["records"][0]["result"]["sha256"] != job["records"][1]["result"]["sha256"]
        assert not service.chromium.contexts
        for address in ("", "https://example.invalid/", "file:///tmp/", "../status", "status?x=1"):
            assert "error" in read(address)
        assert not service.chromium.contexts
    assert "error" in read("status")
