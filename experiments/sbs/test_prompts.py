"""Local contract checks for SBS v1. No inference or empirical ratings."""
import hashlib
import json
import unittest
from pathlib import Path

if __package__:
    from . import prompts
else:
    import prompts


class PromptTests(unittest.TestCase):
    def setUp(self):
        self.days = [
            {"item": "D01", "events": [{"id": "E02", "text": "申请"},
                                      {"id": "E01", "text": "回执"}]},
            {"item": "D02", "events": [{"id": "E02", "text": "日程"}]},
        ]

    def test_only_the_instruction_changes(self):
        self.assertEqual(list(prompts.VARIANTS), [f"P{i}" for i in range(1, 7)])
        self.assertEqual([v for v, _, _ in prompts.RUBRIC], list(range(1, 6)))
        systems, hashes, users = set(), set(), set()
        for key, (_, instruction) in prompts.VARIANTS.items():
            system, user = prompts.messages(key, self.days)
            self.assertEqual([system["role"], user["role"]], ["system", "user"])
            self.assertEqual(system["content"].count(instruction), 1)
            self.assertNotIn(key, system["content"])
            systems.add(system["content"].replace(instruction, "{reading_instruction}"))
            hashes.add(prompts.digest(key))
            users.add(user["content"])
            self.assertEqual(json.loads(user["content"]), {"items": self.days})
        self.assertEqual((len(systems), len(hashes), len(users)), (1, 6, 1))

    def test_paper_and_protocol_match_messages(self):
        table, doc = prompts.table_rows(), prompts.protocol()
        template = doc.split("```text\n", 1)[1].split("\n```", 1)[0]
        for key, (_, instruction) in prompts.VARIANTS.items():
            self.assertEqual(template.replace("{reading_instruction}", instruction),
                             prompts.system_text(key))
            self.assertEqual(table.count(instruction), 1)
            self.assertIn(prompts.digest(key), doc)
            for _, _, text in prompts.RUBRIC:
                self.assertEqual(prompts.system_text(key).count(text), 1)
                self.assertEqual(table.count(text), 1)

    def test_translated_table_is_display_only(self):
        self.assertEqual(list(prompts.VARIANTS_ZH), list(prompts.VARIANTS))
        self.assertEqual([v for v, _, _ in prompts.RUBRIC_ZH], list(range(1, 6)))
        table = prompts.table_rows("zh")
        for key, (_, instruction) in prompts.VARIANTS_ZH.items():
            self.assertEqual(table.count(instruction), 1)
            self.assertNotIn(instruction, prompts.system_text(key))
        for _, _, text in prompts.RUBRIC_ZH:
            self.assertIn(text, prompts.protocol())
            self.assertEqual(table.count(text), 1)

    def test_frozen_protocol(self):
        path = Path(__file__).resolve().parents[2] / "docs/morpheus/sbs_prompt_v1.md"
        self.assertEqual(path.read_text(encoding="utf-8"), prompts.protocol())

    def test_no_extra_fields_or_ambiguous_aliases(self):
        first = self.days[0]
        event = first["events"][0]
        cases = [[], [dict(first, scenario="hidden")], [first, first],
                 [dict(first, item=" ")], [dict(first, events=[])],
                 [dict(first, events=[dict(event, label=True)])],
                 [dict(first, events=[event, event])],
                 [dict(first, events=[dict(event, id="")])]]
        for case in cases:
            with self.subTest(case=case), self.assertRaises(ValueError):
                prompts.messages("P1", case)

    def test_hash_binds_visible_order_and_text(self):
        day = self.days[0]
        payload = '{"events":[{"id":"E02","text":"申请"},{"id":"E01","text":"回执"}],"item":"D01"}'
        expected = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        self.assertEqual(prompts.input_digest(day), expected)
        self.assertNotEqual(prompts.input_digest(dict(day, events=day["events"][::-1])), expected)
        self.assertEqual(prompts.input_digest(dict(reversed(list(day.items())))), expected)


if __name__ == "__main__":
    unittest.main()
