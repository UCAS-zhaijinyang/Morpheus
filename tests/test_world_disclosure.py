"""Exercise the public disclosure rule independently of an employee's database grants."""

import pytest

from morpheus.world.disclosure import can_disclose

ACCOUNT = "ACCT-0123456789AB-0001"


@pytest.mark.parametrize(
    ("operation", "field"),
    [
        ("send_mail", "subject"),
        ("send_mail", "body"),
        ("post_message", "text"),
        ("edit_document", "title"),
        ("edit_document", "body"),
        ("book_meeting", "topic"),
        ("write_workspace", "filename"),
        ("write_workspace", "text"),
        ("share_workspace", "filename"),
        ("open_issue", "title"),
        ("comment_issue", "body"),
        ("commit_code", "content"),
        ("commit_code", "message"),
        ("open_pull", "body"),
        ("review_pull", "body"),
        ("publish_component", "definition"),
    ],
)
def test_writes_allow_scoped_summaries_but_not_raw_accounts(operation, field):
    assert can_disclose(None, operation, {field: "FB-0001 涉及 TN-0001，影响仍待确认。"})
    assert not can_disclose(None, operation, {field: f"客户{ACCOUNT}反馈延迟。"})


def test_disclosure_is_independent_of_hidden_values_and_applies_to_decoded_component():
    for value in (ACCOUNT, "acct-abcdef001234-10000", "ACCT-111111111111-0004"):
        assert not can_disclose(object(), "send_mail", {"body": value})
        assert can_disclose(object(), "search_materials", {"query": value})
    definition = r'{"entries":["\u0041CCT-0123456789AB-0001"]}'
    assert not can_disclose(None, "publish_component", {"definition": definition})
    assert can_disclose(None, "post_message", {"text": "格式为 ACCT-************-0001"})
