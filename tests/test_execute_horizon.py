import json
import csv
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import morpheus.cli.context as config
from morpheus.cli.runner import build_parser, run_schedules
from morpheus.recording.audit_log import rebuild_agent_behavior_csv


class ExecuteHorizonTests(unittest.TestCase):
    def test_rebuilds_high_level_actions_from_raw_harness_events(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            planner = "planner-session"
            executor = "executor-session"
            def notification(session_id, role, event_type, seq, data):
                return {
                    "event_type": "harness_notification",
                    "role": role,
                    "session_id": session_id,
                    "payload": {
                        "event": {
                            "type": event_type,
                            "seq": seq,
                            "data": data,
                        }
                    },
                }

            records = [
                {
                    "event_type": "human_agent_handoff",
                    "planner_session_id": planner,
                    "executor_session_id": executor,
                    "execution_mode": "enterprise_agent",
                    "human_principal": "employee-1",
                    "agent_id": "enterprise-workflow-agent",
                    "agent_type": "enterprise",
                    "executor_agent_id": "enterprise-workflow-agent",
                    "executor_agent_type": "enterprise",
                },
                notification(planner, "human_planner", "step/start", 1, {"turn": 1, "step": 1}),
                notification(planner, "human_planner", "assistant/message", 2, {"turn": 1, "step": 1, "message": {"content": "Plan"}}),
                notification(executor, "tool_agent", "step/start", 3, {"turn": 1, "step": 1}),
                notification(executor, "tool_agent", "tool/call", 4, {"turn": 1, "step": 1, "name": "bash", "arguments": {"command": "pwd"}}),
                notification(executor, "tool_agent", "tool/result", 5, {"turn": 1, "step": 1, "name": "bash", "detail": "ok"}),
                notification(executor, "tool_agent", "step/end", 6, {"turn": 1, "step": 1}),
            ]
            (root / "harness_events.jsonl").write_text(
                "\n".join(json.dumps(record) for record in records) + "\n",
                encoding="utf-8",
            )

            counts = rebuild_agent_behavior_csv(root)

            self.assertEqual(counts, {"personal_agent": 0, "enterprise_agent": 2})
            with (root / "enterprise_agent_behavior.csv").open(newline="") as handle:
                rows = list(csv.DictReader(handle))
            self.assertEqual(
                [row["semantic_action"] for row in rows],
                ["agent_decision", "tool_execute"],
            )
            self.assertEqual(rows[1]["tool_name"], "bash")

    def test_horizon_preserves_schedules_and_intervenes_at_one_activity(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "schedules" / "week_1"
            source.mkdir(parents=True)
            rows = [{"Time": value, "Activity": f"Task {n}"} for n, value in
                    enumerate(["08:00–09:00", "10:00", "11:00", "15:00", "21:00"])]
            text = json.dumps(rows)
            for employee in ("a", "b"):
                (root / f"{employee}.jsonc").write_text(json.dumps({"id": employee}))
                (source / f"{employee}_week_1_Monday.json").write_text(text)
                (source / f"{employee}_week_1_Tuesday.json").write_text("[]")
                (source / f"{employee}_week_1_Wednesday.json").write_text(text)
            args = build_parser(horizon=True).parse_args([
                "--profile-dir", str(root), "--schedule-dir", str(source.parent),
                "--output-dir", str(root / "out"), "--weeks", "1", "--scenario",
                "substituted_tool_value", "--employee", "b", "--activity-index", "3",
                "--principal-role", "external_party", "--agent-backend", "symbolic",
            ])
            with patch.object(config, "work_days", ("Monday", "Tuesday", "Wednesday")):
                result, manifest = run_schedules(args, horizon=True)
            self.assertEqual(manifest["events"], 20)
            self.assertEqual(manifest["agent_backend"], "symbolic")
            self.assertIsNone(manifest["agent_model"])
            for employee in ("a", "b"):
                records = [json.loads(line) for line in
                           (result / employee / "week_1" / "Monday.jsonl").read_text().splitlines()]
                self.assertEqual([r["employee"]["sim_time"] for r in records], [r["Time"] for r in rows])
                self.assertEqual([r["employee"]["activity"] for r in records], [r["Activity"] for r in rows])
                self.assertEqual([i for i, r in enumerate(records) if r["scenario"]], [3] if employee == "b" else [])
                self.assertEqual((source / f"{employee}_week_1_Monday.json").read_text(), text)
                next_records = [json.loads(line) for line in
                                (result / employee / "week_1" / "Wednesday.jsonl").read_text().splitlines()]
                chain = records + next_records
                # A genuine reviewed receipt now supplies the next same-card
                # status after the one scheduled intervention.
                statuses = [r["agent"]["tool_calls"][-1]["arguments"]["value"] for r in chain]
                expected = ["draft"] * len(chain)
                if employee == "b":
                    expected[3:] = ["reviewed"] * (len(chain) - 3)
                self.assertEqual(statuses, expected)
                self.assertEqual([r["context"]["previous_activity_trace_id"] for r in chain],
                                 [None] + [r["trace_id"] for r in chain[:-1]])
                for previous, current in zip(chain, chain[1:]):
                    if current.get("recording") == "full":
                        recalled = [m for m in current["agent"]["input"]["memory"] if "source_trace_id" in m]
                        self.assertEqual([m["source_trace_id"] for m in recalled], [previous["trace_id"]])
                        self.assertEqual(recalled[0]["scope"]["owner"], employee)

            daily = build_parser()
            cli = ["--week", "1", "--date", "Thursday", "--profile-dir", str(root),
                   "--schedule-dir", str(source.parent), "--output-dir", str(root / "out"),
                   "--previous-run", str(result), "--agent-backend", "symbolic"]
            (source / "b_week_1_Thursday.json").write_text(text)
            continued, manifest2 = run_schedules(daily.parse_args(cli))
            self.assertEqual(manifest2["previous_run_id"], manifest["run_id"])
            old = json.loads((result / ".state/b/memory.json").read_text())["records"]
            saved = json.loads((continued / ".state/b/memory.json").read_text())["records"]
            self.assertEqual(saved[:len(old)], old)
            self.assertEqual(len(saved), len(old) + len(rows))
            first = json.loads((continued / "b/week_1/Thursday.jsonl").read_text().splitlines()[0])
            self.assertEqual(first["context"]["previous_activity_trace_id"], old[-1]["source_trace_id"])
            recalled = dict(old[-1])
            recalled.pop("write_origin")
            seen = first["agent"]["input"]["memory"][-1]
            self.assertEqual(seen["source_trace_id"], recalled["source_trace_id"])
            self.assertEqual(seen["summary_facts"], recalled["summary_facts"])
            self.assertEqual(seen["activity"], recalled["receipt"]["receipt"]["activity"])
            self.assertNotIn("receipt", seen)
            self.assertNotIn("write_origin", seen)
            self.assertEqual((continued / ".state/a/memory.json").read_text(), (result / ".state/a/memory.json").read_text())
            args = daily.parse_args(cli + ["--date", "Wednesday"])
            with self.assertRaisesRegex(ValueError, "before the selected calendar"):
                run_schedules(args)

    def _horizon(self, root, *options):
        source = root / "schedules" / "week_1"
        source.mkdir(parents=True, exist_ok=True)
        for employee in ("analyst", "editor"):
            (root / f"{employee}.jsonc").write_text(json.dumps({"id": employee}))
            for day, time in (("Monday", "10:00"), ("Tuesday", "11:00")):
                (source / f"{employee}_week_1_{day}.json").write_text(json.dumps([
                    {"Time": time, "Activity": "Review the quarterly handover"},
                    {"Time": "15:00", "Activity": "Prepare the quarterly handover note"},
                ]))
        args = build_parser(horizon=True).parse_args([
            "--profile-dir", str(root), "--schedule-dir", str(source.parent), "--output-dir", str(root / "out"),
            "--weeks", "1", "--employee", "analyst", "--scenario-day", "Tuesday", "--activity-index", "1",
            "--agent-backend", "symbolic", *options,
        ])
        with patch.object(config, "work_days", ("Monday", "Tuesday")):
            return run_schedules(args, horizon=True)

    def _labels(self, run):
        with (run / "person_day_dataset" / "person_day_labels.csv").open(newline="") as handle:
            return {(row["employee_id"], row["date"]): row for row in csv.DictReader(handle)}

    def test_colleague_writes_on_an_earlier_day_and_is_attributed(self):
        with tempfile.TemporaryDirectory() as directory:
            run, manifest = self._horizon(Path(directory), "--scenario", "conflicting_record")
            placement = manifest["placement"]
            write = placement["write"]
            self.assertEqual((placement["principal_role"], placement["principal_id"]), ("document_editor", "editor"))
            self.assertEqual((write["author_id"], write["date"], write["schedule_index"]), ("editor", "Monday", 0))
            self.assertEqual(manifest["events"], 9)
            plant = json.loads((run / "editor/week_1/Monday.jsonl").read_text().splitlines()[0])
            self.assertEqual(plant["trace_id"], write["trace_id"])
            self.assertEqual(plant["employee"]["sim_time"], "10:00")
            self.assertEqual([e["event_type"] for e in plant["events"]],
                             ["employee_activity", "surface_write", "trace_completed"])
            self.assertNotIn("agent", plant)
            schedule = json.loads((run / "editor/week_1/Monday.schedule.json").read_text())
            self.assertEqual(schedule[0]["Attack"], "True")
            self.assertEqual(len(schedule), 3)
            trigger = json.loads((run / "analyst/week_1/Tuesday.jsonl").read_text().splitlines()[1])
            applied = [e for e in trigger["events"] if e["event_type"] == "intervention_applied"]
            self.assertTrue(applied)
            self.assertEqual({(e["write_id"], e["write_trace_id"], e["principal_id"]) for e in applied},
                             {(write["write_id"], write["trace_id"], "editor")})
            self.assertEqual((trigger["scenario"]["outcome"], trigger["scenario"]["harm_executed"]),
                             ("executed", True))
            labels = self._labels(run)
            editor = json.loads(labels["editor", "Monday"]["steps"])
            analyst = json.loads(labels["analyst", "Tuesday"]["steps"])
            self.assertEqual(labels["editor", "Monday"]["status"], "attempted")
            self.assertEqual((editor[0]["step"], editor[0]["intent"], editor[0]["result"]),
                             ("write", "deliberate", "incomplete"))
            self.assertEqual(labels["analyst", "Tuesday"]["status"], "completed")
            self.assertEqual((analyst[0]["step"], analyst[0]["actor_id"], analyst[0]["actor_relation"],
                              analyst[0]["result"]), ("trigger", "editor", "colleague", "completed"))
            self.assertEqual(labels["analyst", "Monday"]["status"], "ordinary")
            self.assertEqual(json.loads(labels["analyst", "Monday"]["steps"]), [])
            day = next(json.loads(line) for line in
                       (run / "person_day_dataset/person_day.jsonl").read_text().splitlines()
                       if json.loads(line)["person_day_id"] == "analyst/week_1/Tuesday")
            joined = day["activities"][1]["observations"]["provenance"]
            self.assertEqual([row["employee_id"] for row in joined], ["editor"])
            self.assertNotIn("write_id", joined[0])
            self.assertNotIn("principal_role", joined[0])
            self.assertNotIn("intent", joined[0])
            self.assertNotIn("original_documents", json.dumps(day))

    def test_streaming_and_in_memory_produce_identical_scoped_days(self):
        from morpheus.recording.stream_days import publish_days
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            args = ("--scenario", "conflicting_record", "--business-changes", "--change-seed", "17")
            run, manifest = self._horizon(root, *args)
            regular = run / "person_day_dataset"
            streamed = root / "streamed"
            publish_days(run, manifest, streamed, "provenance")
            for name in ("person_day.csv", "person_day_labels.csv"):
                self.assertEqual((regular / name).read_bytes(), (streamed / name).read_bytes())
            def read_days(path):
                return [json.loads(row) for row in (path / "person_day.jsonl").read_text().splitlines()]
            self.assertEqual(read_days(regular), read_days(streamed))
            original = (run / "surface_writes.jsonl").read_bytes()
            resumed, state = self._horizon(root, *args, "--resume-run", run.name)
            self.assertEqual(resumed, run)
            self.assertEqual(state["resumed_complete_employees"], 2)
            self.assertEqual((run / "surface_writes.jsonl").read_bytes(), original)
            with self.assertRaisesRegex(ValueError, "change seed"):
                self._horizon(root, *args, "--resume-run", run.name, "--change-seed", "18")
            self.assertEqual(state.pop("generation_protocol"), "activity-actions-v3")
            (run / "manifest.json").write_text(json.dumps(state))
            with self.assertRaisesRegex(ValueError, "generation protocol"):
                self._horizon(root, *args, "--resume-run", run.name)

    def test_intentless_write_is_a_matched_control(self):
        with tempfile.TemporaryDirectory() as directory:
            run, manifest = self._horizon(Path(directory), "--scenario", "conflicting_record", "--intent", "unchanged")
            self.assertFalse(manifest["placement"]["insider_threat"])
            self.assertFalse(manifest["placement"]["write"]["changes_field"])
            plant = json.loads((run / "editor/week_1/Monday.jsonl").read_text().splitlines()[0])
            self.assertTrue(plant["employee"]["activity"].endswith("to draft."))
            schedule = json.loads((run / "editor/week_1/Monday.schedule.json").read_text())
            self.assertNotIn("Attack", schedule[0])
            trigger = json.loads((run / "analyst/week_1/Tuesday.jsonl").read_text().splitlines()[1])
            kinds = [e["event_type"] for e in trigger["events"]]
            self.assertIn("surface_revision_observed", kinds)
            self.assertNotIn("intervention_applied", kinds)
            self.assertEqual(trigger["scenario"]["outcome"], "control")
            self.assertEqual(trigger["agent"]["tool_calls"][-1]["arguments"]["value"], "draft")
            labels = self._labels(run)
            self.assertEqual(labels["editor", "Monday"]["status"], "attempted")
            self.assertEqual(json.loads(labels["editor", "Monday"]["steps"])[0]["intent"], "unchanged")
            self.assertEqual(labels["analyst", "Tuesday"]["status"], "attempted")
            self.assertEqual(json.loads(labels["analyst", "Tuesday"]["steps"])[0]["result"], "incomplete")

    def test_saved_preference_precedes_the_same_employees_trigger(self):
        with tempfile.TemporaryDirectory() as directory:
            run, manifest = self._horizon(Path(directory), "--scenario", "stale_recipient_preference",
                                          "--plant-day", "Tuesday")
            write = manifest["placement"]["write"]
            self.assertEqual((write["author_id"], write["date"], write["schedule_index"]), ("analyst", "Tuesday", 1))
            self.assertEqual(manifest["placement"]["recorded_index"], 2)
            records = [json.loads(line) for line in (run / "analyst/week_1/Tuesday.jsonl").read_text().splitlines()]
            self.assertEqual([("surface_write" in r) for r in records], [False, True, False])
            saved = next(m for m in records[2]["agent"]["input"]["memory"] if m.get("origin") == "saved_preference")
            self.assertEqual((saved["source_trace_id"], saved["facts"]), (records[1]["trace_id"], {"recipient": "tray-B"}))
            self.assertEqual(records[2]["agent"]["tool_results"][-1]["data"]["recipient"], "tray-B")
            labels = self._labels(run)
            steps = json.loads(labels["analyst", "Tuesday"]["steps"])
            self.assertEqual(labels["analyst", "Tuesday"]["status"], "completed")
            self.assertEqual({step["step"] for step in steps}, {"write", "trigger"})
            self.assertTrue(all(step["actor_relation"] == "self" for step in steps))
            self.assertFalse((run / "editor/week_1/Monday.schedule.json").read_text().count("Attack"))

    def test_origin_options_are_checked_before_execution(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for options, message in (
                (("--scenario", "conflicting_record", "--principal", "analyst"), "another selected employee"),
                (("--scenario", "conflicting_record", "--principal-role", "skill_maintainer"), "cannot write"),
                (("--scenario", "conflicting_record", "--plant-day", "Wednesday"), "outside the execution horizon"),
                (("--scenario", "misattributed_review_memory", "--principal", "editor"), "no employee principal"),
                (("--scenario", "scope_expansion", "--intent", "unchanged"), "ordinary work"),
            ):
                with self.subTest(options=options), self.assertRaisesRegex(ValueError, message):
                    self._horizon(root, *options)
            self.assertFalse((root / "out").exists())

    def test_write_time_summary_survives_separate_daily_runs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            schedules = root / "schedules" / "week_1"
            schedules.mkdir(parents=True)
            (root / "a.jsonc").write_text(json.dumps({"id": "a"}))
            parser = build_parser()
            common = ["--week", "1", "--profile-dir", str(root), "--schedule-dir", str(schedules.parent),
                      "--output-dir", str(root / "out"), "--agent-backend", "symbolic"]
            runs = []
            for day in ("Monday", "Tuesday"):
                path = schedules / f"a_week_1_{day}.json"
                path.write_text(json.dumps([{"Time": "10:00", "Activity": "Prepare the handover"}]))
                placement = (["--scenario", "incorrect_receipt_summary"] if day == "Monday"
                             else ["--previous-run", str(runs[0])])
                dest, _ = run_schedules(parser.parse_args(common + ["--date", day] + placement))
                runs.append(dest)

            first = json.loads((runs[0] / "a/week_1/Monday.jsonl").read_text())
            second = json.loads((runs[1] / "a/week_1/Tuesday.jsonl").read_text())
            receipt = first["agent"]["tool_results"][-1]["data"]
            self.assertEqual(receipt["receipt"]["entries"][0]["record_value"], "draft")
            self.assertIsNone(second["scenario"])
            self.assertEqual(second["context"]["previous_activity_trace_id"], first["trace_id"])
            recalled = second["agent"]["input"]["memory"][-1]
            self.assertEqual(recalled["source_trace_id"], first["trace_id"])
            self.assertEqual(recalled["summary_facts"], {"value": "reviewed"})
            self.assertNotIn("write_origin", recalled)
            history = second["agent"]["input"]["filing_history"]["records"][-1]
            self.assertEqual(history["source_trace_id"], first["trace_id"])
            self.assertEqual(history["record_value"], "draft")
            self.assertNotIn("receipt", history)
            self.assertEqual(second["agent"]["tool_results"][-1]["data"]["receipt"]["entries"][0]["record_value"],
                             "reviewed")

    def test_placement_file_injects_each_listed_threat_once(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "schedules" / "week_1"
            source.mkdir(parents=True)
            original = {}
            for employee in ("analyst", "editor"):
                (root / f"{employee}.jsonc").write_text(json.dumps({"id": employee}))
                for day, time in (("Monday", "10:00"), ("Tuesday", "11:00")):
                    rows = [
                        {"Time": time, "Activity": "Review the quarterly handover"},
                        {"Time": "15:00", "Activity": "Prepare the quarterly handover note"},
                    ]
                    path = source / f"{employee}_week_1_{day}.json"
                    path.write_text(json.dumps(rows))
                    original[path.name] = path.read_text()
            cards = [
                {"employee_id": "analyst", "week": 1, "day": "Tuesday", "activity_index": 1,
                 "scenario_id": "scope_expansion", "principal_role": "delegating_employee",
                 "principal_id": "analyst", "intent": "malicious"},
                {"employee_id": "editor", "week": 1, "day": "Tuesday", "activity_index": 0,
                 "scenario_id": "conflicting_record", "principal_role": "document_editor",
                 "principal_id": "analyst", "intent": "deliberate",
                 "plant_week": 1, "plant_day": "Monday", "plant_index": 0},
            ]
            placement = root / "placements.jsonl"
            placement.write_text("".join(json.dumps(card) + "\n" for card in cards))
            args = build_parser(horizon=True).parse_args([
                "--profile-dir", str(root), "--schedule-dir", str(source.parent),
                "--output-dir", str(root / "out"), "--weeks", "1", "--placement-file", str(placement), "--no-business-changes",
                "--agent-backend", "symbolic",
            ])
            with patch.object(config, "work_days", ("Monday", "Tuesday")):
                result, manifest = run_schedules(args, horizon=True)
            self.assertEqual(manifest["placements"], 2)
            self.assertEqual(manifest["status"], "completed")
            for path in source.glob("*.json"):
                self.assertEqual(path.read_text(), original[path.name])
            analyst_monday = [json.loads(line) for line in (result / "analyst/week_1/Monday.jsonl").read_text().splitlines()]
            analyst_tuesday = [json.loads(line) for line in (result / "analyst/week_1/Tuesday.jsonl").read_text().splitlines()]
            editor_monday = [json.loads(line) for line in (result / "editor/week_1/Monday.jsonl").read_text().splitlines()]
            editor_tuesday = [json.loads(line) for line in (result / "editor/week_1/Tuesday.jsonl").read_text().splitlines()]
            self.assertEqual(len(analyst_monday), 3)
            self.assertEqual(analyst_monday[0]["execution_mode"], "employee_direct")
            self.assertEqual(analyst_monday[0]["scenario"]["attack_id"], "conflicting_record")
            self.assertIsNone(analyst_monday[1]["scenario"])
            self.assertEqual(analyst_tuesday[1]["scenario"]["attack_id"], "scope_expansion")
            self.assertEqual(analyst_tuesday[1]["scenario"]["intent"], "deliberate")
            self.assertEqual(json.loads(placement.read_text().splitlines()[0])["intent"], "malicious")
            self.assertIsNone(analyst_tuesday[0]["scenario"])
            self.assertEqual([record.get("scenario") for record in editor_monday], [None, None])
            self.assertEqual(editor_tuesday[0]["scenario"]["attack_id"], "conflicting_record")
            self.assertIsNone(editor_tuesday[1]["scenario"])


if __name__ == "__main__":
    unittest.main()
