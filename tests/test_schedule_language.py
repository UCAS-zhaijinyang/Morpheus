"""Business terminology and calendar actions can share the same verb forms."""

import pytest

from morpheus.planning.agenda import validate_draft


def check(text):
    validate_draft(
        dict(Activity=text, Time="11:25", Resources=["record"]),
        {"materials": [{"id": "record"}]},
        {"a": {}},
        "a",
    )


@pytest.mark.parametrize(
    "text",
    [
        "Compare the legal-hold flags with the retention schedule.",
        "List each hold-flag discrepancy in the working notes.",
        "Check the hold status before considering a change to the schedule code.",
        "Prepare the audit schedule for independent review.",
        "Reconcile record classification and unresolved hold questions.",
        "Finalize the open gap log in the workplace access review notes.",
        "Conduct a second reading of the audit-schedule questions.",
        "Compare the hold register and audit-trail discrepancies.",
    ],
)
def test_draft_accepts_business_nouns(text):
    check(text)


@pytest.mark.parametrize(
    "text",
    [
        "Hold a meeting with the reviewers.",
        "Check the legal hold and then hold the morning call.",
        "Schedule a meeting to discuss legal-hold evidence.",
        "Review the retention schedule, then schedule a follow-up with Finance.",
        "Book a conference room for the review.",
        "Log in to the records system.",
        "Review the gap log in the draft, then log in to the portal.",
        "Conduct a live department meeting.",
        "Join the daily stand-up.",
        "Send a calendar invite.",
        "Use read_file to check the audit schedule.",
        "Discuss the hold flags with @coworker.",
        "Review the retention schedule in R123456789.",
    ],
)
def test_business_nouns_do_not_allow_unavailable_actions(text):
    with pytest.raises(ValueError):
        check(text)
