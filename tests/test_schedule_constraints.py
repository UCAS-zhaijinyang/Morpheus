import os
import sys
import unittest


sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from morpheus.domain.schedule import compact_schedule_entries, diversify_day_times, enforce_daily_schedule_limit


class ScheduleConstraintTests(unittest.TestCase):
    def test_compacts_overflow_without_dropping_activity_text(self):
        schedule = [
            {"Time": f"{10 + index}:00", "Activity": f"Activity {index}"}
            for index in range(8)
        ]

        compacted = compact_schedule_entries(schedule, max_entries=4)

        self.assertEqual(len(compacted), 4)
        combined_text = " ".join(item["Activity"] for item in compacted)
        for index in range(8):
            self.assertIn(f"Activity {index}", combined_text)

    def test_applies_limit_to_each_day(self):
        schedule = {
            "Monday": [{"Time": "10:00", "Activity": str(index)} for index in range(5)],
            "Tuesday": [{"Time": "10:00", "Activity": "one"}],
        }

        limited = enforce_daily_schedule_limit(schedule, max_entries=4)

        self.assertEqual(len(limited["Monday"]), 4)
        self.assertEqual(len(limited["Tuesday"]), 1)

    def test_diversify_spreads_collapsed_clocks(self):
        collapsed = [{"Time": "10:00", "Activity": str(index)} for index in range(4)]
        internet = diversify_day_times([dict(row) for row in collapsed], "person-a:week-1:Monday", "internet")
        times = [row["Time"] for row in internet]
        self.assertEqual(times, sorted(times))
        self.assertEqual(len(set(times)), 4)
        minutes = [int(item[:2]) * 60 + int(item[3:]) for item in times]
        self.assertGreaterEqual(minutes[0], 10 * 60)
        self.assertLessEqual(minutes[-1], 18 * 60 + 10)
        self.assertTrue(all(right - left >= 40 for left, right in zip(minutes, minutes[1:])))
        self.assertEqual([row["Activity"] for row in internet], ["0", "1", "2", "3"])
        again = diversify_day_times([dict(row) for row in collapsed], "person-a:week-1:Monday", "internet_company")
        self.assertEqual([row["Time"] for row in again], times)
        finance_hours = []
        ai_hours = []
        for index in range(40):
            seed = f"member-{index}:week-2:Thursday"
            finance_hours.append(int(diversify_day_times(
                [dict(row) for row in collapsed], seed, "finance_institution")[0]["Time"][:2]))
            ai_hours.append(int(diversify_day_times(
                [dict(row) for row in collapsed], seed, "ai_company")[0]["Time"][:2]))
        self.assertLess(sum(finance_hours) / len(finance_hours), sum(ai_hours) / len(ai_hours))


if __name__ == "__main__":
    unittest.main()
