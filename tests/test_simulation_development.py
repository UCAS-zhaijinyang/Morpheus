"""The integration check uses an isolated on-device Gitea only when the binary is present."""

import inspect
import pytest

from morpheus.simulation.development import DEFAULT_BINARY, Development, local_gitea


def tools(service, user):
    return {f.__name__: f for f in service.tools(user)}


@pytest.mark.parametrize("engineers", [[], ["eng-1", "eng-1"], ["bad/name"], ["--flag"]])
def test_invalid_team_never_starts_server(engineers):
    with pytest.raises(ValueError, match="employee IDs"):
        with local_gitea(engineers):
            pytest.fail("unexpected service")


def test_tool_binding_and_input_validation_precede_requests():
    def unexpected(*args, **kwargs):
        pytest.fail("unexpected transport")

    service = Development({"eng-1": unexpected}, "eng-1/service", "offline")
    assert not service.tools("outside")
    api = tools(service, "eng-1")
    assert len(api) == 8
    for f in api.values():
        assert f.__doc__ and all(
            p.annotation is str for p in inspect.signature(f).parameters.values()
        )
    assert "error" in api["open_issue"]("Title", "Body", "outside")
    assert "error" in api["open_pull"]("work-other-0123456789ab", "Title", "Body")
    assert "error" in api["comment_issue"](1, "hello")
    assert "error" in api["read_issue"]("../1")
    assert "error" in api["read_pull"]("0")
    assert "error" in api["read_code"]("outside")
    assert "error" in api["review_pull"]("2", "abc", "merge", "hello")
    assert "error" in api["read_code"](ref="main", user="outside")


@pytest.mark.skipif(not DEFAULT_BINARY.is_file(), reason="requires a local Gitea binary")
def test_local_branch_issue_and_review_are_confirmed_by_two_accounts():
    with local_gitea(["engmgr-1", "beng-6"]) as service:
        assert service.name == "Gitea" and service.version
        lead, author = (tools(service, x) for x in ["engmgr-1", "beng-6"])
        original = author["read_code"]("main")
        issue = lead["open_issue"]("Period #2", "请调整报告周期", "beng-6")
        assert issue["author"] == "engmgr-1" and issue["assignees"] == ["beng-6"]
        number = str(issue["number"])
        assert author["comment_issue"](number, "已受理")["author"] == "beng-6"
        assert lead["read_issue"](number)["comments"][0]["body"] == "已受理"
        text = original["content"].replace("1", "2")
        assert "error" in author["commit_code"]("a" * 40, text, "Period")
        branch = author["commit_code"](original["commit"], text, "Period")
        assert branch["author"] == "beng-6" and branch["commit"] != original["commit"]
        assert lead["read_code"]("main") == original
        assert lead["read_code"](branch["commit"])["content"] == text
        assert "error" in lead["open_pull"](branch["branch"], "test", "not mine")
        pr = author["open_pull"](branch["branch"], "Period", "Please review")
        assert pr["commit"] == branch["commit"] and pr["author"] == "beng-6"
        number = str(pr["number"])
        assert lead["read_pull"](number)["content"] == text
        assert "error" in author["review_pull"](number, pr["commit"], "approve", "self")
        assert "error" in lead["review_pull"](number, original["commit"], "approve", "stale")
        for kind, state in [
            ("comment", "COMMENT"),
            ("request_changes", "REQUEST_CHANGES"),
            ("approve", "APPROVED"),
        ]:
            receipt = lead["review_pull"](number, pr["commit"], kind, "已阅读")
            assert receipt.get("state") == state, receipt
            assert receipt["reviewer"] == "engmgr-1"
            assert any(
                r["commit"] == pr["commit"] and r["id"] == receipt["id"] and r["state"] == state
                for r in author["read_pull"](number)["reviews"]
            )
        assert author["read_code"]("main") == original
