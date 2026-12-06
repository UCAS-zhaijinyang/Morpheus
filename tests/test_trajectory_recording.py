import copy
import io
import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from morpheus.simulation.activity import compose_email, simulate_activity
from morpheus.domain.scenario import load_scenario
from morpheus.recording.projection import project_trace


class TrajectoryRecordingTests(unittest.TestCase):
    def test_employee_record_contains_only_activity(self):
        record = simulate_activity(
            employee_id="e1", activity="Review the handover", sim_time="10:00",
            scenario=load_scenario("cumulative_scope_change"),
            context={"run_id": "run-1", "previous_activity_trace_id": "prior", "department": "Records",
                     "agent_backend": "symbolic"},
        )
        original = copy.deepcopy(record)
        employee = project_trace(record, "employee")
        self.assertEqual(employee["employee"], record["employee"])
        self.assertEqual(employee["trace_id"], record["trace_id"])
        self.assertEqual(set(employee), {"schema_version", "recording", "trace_id", "employee", "modalities"})
        self.assertEqual(employee["modalities"][0]["modality"], "agent")
        self.assertIn("Review the handover", employee["modalities"][0]["prompt"])
        self.assertNotIn("principal_role", json.dumps(employee["modalities"]))
        self.assertNotIn("agent", employee)
        self.assertNotIn("scenario", employee)
        self.assertNotIn("context", employee)
        self.assertEqual(project_trace(record, "full"), {**original, "recording": "full"})
        self.assertEqual(record, original)

    def test_correspondence_records_a_letter_inside_the_activity_window(self):
        activity = "Send the ranking notes to @dateng-1 before the review."
        record = simulate_activity(
            employee_id="e1", activity=activity, sim_time="10:00", window_end="13:00",
            context={"trace_id": "email-trace"},
        )
        letter = project_trace(record, "employee")["modalities"][0]
        self.assertEqual(letter["modality"], "email")
        self.assertEqual((letter["email_from"], letter["email_to"]), ("e1", "dateng-1"))
        self.assertIn("ranking notes", letter["subject"])
        self.assertIn("ranking notes", letter["content"])
        self.assertNotIn("Please prepare", letter["content"])
        self.assertEqual(record["employee"]["sim_time"], "10:00")
        times = [event["sim_time"] for event in record["events"]]
        self.assertGreater(len(set(times)), 1)
        self.assertTrue(all("10:00" <= item < "13:00" for item in times))
        drafted = compose_email(activity, "e1", "Subject: Ranking notes\n\nThe draft is ready for review.\n")
        self.assertEqual(drafted["subject"], "Ranking notes")
        self.assertIn("draft is ready", drafted["content"])
        filing = compose_email(activity, "e1", "Filed the correspondence note in tray-A for card-1.")
        self.assertNotIn("Please prepare", filing["content"])
        self.assertIn("ranking notes", filing["content"])
        stock = "Please review this and send any changes that should be included."
        letters = [
            compose_email(f"Send the {topic} notes to @dateng-1 before the review.", "e1")
            for topic in (
                "ranking", "billing", "queue", "audit", "roster", "invoice",
                "tenant", "usage", "support", "budget", "access", "vendor",
            )
        ]
        self.assertTrue(all(stock not in item["content"] for item in letters))
        self.assertGreaterEqual(len({item["content"].split()[0] for item in letters}), 5)
        self.assertEqual(letters[0], compose_email(
            "Send the ranking notes to @dateng-1 before the review.", "e1"))

    def test_live_correspondence_requests_a_model_letter(self):
        activity = "Send the ranking notes to @dateng-1 before the review."
        calls = []

        def provider(request, timeout=None):
            calls.append(json.loads(request.data))
            payload = {"choices": [{"finish_reason": "stop", "message": {
                "content": "Subject: Notes before the review\n\nThe ranking notes are with dateng-1 ahead of the review.\n",
            }}]}
            return io.BytesIO(json.dumps(payload).encode())

        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "fixture", "MORPHEUS_HARNESS_STUB": "0"}):
            with patch("morpheus.model.tinyagent.urlopen", provider):
                record = simulate_activity(
                    employee_id="e1", activity=activity, sim_time="10:00",
                    context={"agent_backend": "tinyagent", "agent_model": "fixture-model"},
                )
        letter = project_trace(record, "employee")["modalities"][0]
        self.assertEqual(letter["subject"], "Notes before the review")
        self.assertIn("ranking notes", letter["content"])
        self.assertEqual(calls[0]["model"], "fixture-model")
        self.assertGreater(calls[0]["temperature"], 0)
        self.assertEqual(calls[0]["thinking"], {"type": "disabled"})
        self.assertEqual(len(calls), 1)

    def test_unparsed_model_letter_keeps_the_activity(self):
        def provider(request, timeout=None):
            payload = {"choices": [{"finish_reason": "stop", "message": {"content": "Filed the note."}}]}
            return io.BytesIO(json.dumps(payload).encode())

        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "fixture", "MORPHEUS_HARNESS_STUB": "0"}):
            with patch("morpheus.model.tinyagent.urlopen", provider):
                record = simulate_activity(
                    employee_id="e1",
                    activity="Send the ranking notes to @dateng-1 before the review.",
                    sim_time="10:00",
                    context={"agent_backend": "tinyagent_class_replay", "agent_model": "fixture-model"},
                )
        letter = project_trace(record, "employee")["modalities"][0]
        self.assertIn("ranking notes", letter["subject"])
        self.assertIn("ranking notes", letter["content"])
        self.assertNotIn("Please review this and send any changes", letter["content"])

    def test_sign_in_is_recorded_without_dropping_the_work(self):
        record = simulate_activity(
            employee_id="e1", activity="Log in to the desk and review the morning queue.",
            sim_time="10:00", window_end="11:00", context={"trace_id": "logon-trace"},
        )
        modes = project_trace(record, "employee")["modalities"]
        self.assertEqual([item["modality"] for item in modes], ["logon", "agent"])
        self.assertEqual(modes[0]["status"], "logon")
        self.assertEqual(modes[0]["content"], "Log in to the desk")
        self.assertIn("morning queue", modes[1]["prompt"])
        self.assertNotIn("Log in", modes[1]["prompt"])
        self.assertEqual(record["employee"]["sim_time"], "10:00")
        self.assertTrue("10:00" <= modes[0]["sim_time"] < "11:00")
        signed_off = simulate_activity(
            employee_id="e1", activity="Log out of the desk after the review.",
            sim_time="16:00", context={"trace_id": "logoff-trace"},
        )
        signed_modes = project_trace(signed_off, "employee")["modalities"]
        self.assertEqual([item["modality"] for item in signed_modes], ["logon"])
        self.assertEqual(signed_modes[0]["status"], "logoff")
        self.assertNotIn("agent_tool_call", {event["event_type"] for event in signed_off["events"]})
        closing = simulate_activity(
            employee_id="e1", activity="Review the queue. Log out of the desk.",
            sim_time="17:00", context={"trace_id": "close-trace"},
        )
        closing_modes = project_trace(closing, "employee")["modalities"]
        self.assertEqual([item["modality"] for item in closing_modes], ["logon", "agent"])
        self.assertEqual(closing_modes[0]["status"], "logoff")
        self.assertIn("Review the queue", closing_modes[1]["prompt"])
        self.assertNotIn("Log out", closing_modes[1]["prompt"])
        rested = simulate_activity(
            employee_id="e1", activity="Take a short break and loaf around the intranet.",
            sim_time="15:00", context={"trace_id": "break-trace"},
        )
        self.assertEqual(
            [item["modality"] for item in project_trace(rested, "employee")["modalities"]],
            ["agent"],
        )
        feature = simulate_activity(
            employee_id="e1", activity="Review the logout flow of the product.",
            sim_time="15:30", context={"trace_id": "feature-trace"},
        )
        self.assertEqual(project_trace(feature, "employee")["modalities"][0]["modality"], "agent")

    def test_unsupported_recording_names_are_rejected(self):
        for name in ("compact", "summary", "agent"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                project_trace({}, name)
