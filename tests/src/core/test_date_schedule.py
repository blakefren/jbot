"""Unit tests for special-date and holiday calendar resolution."""

from datetime import date
import os
import tempfile
import unittest

from src.core.date_schedule import DateSchedule, SpecialDate, gregorian_easter

PROJECT_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "..")
)


class TestDateSchedule(unittest.TestCase):
    def test_gregorian_easter_known_years(self):
        self.assertEqual(gregorian_easter(2024), date(2024, 3, 31))
        self.assertEqual(gregorian_easter(2025), date(2025, 4, 20))
        self.assertEqual(gregorian_easter(2026), date(2026, 4, 5))
        self.assertEqual(gregorian_easter(2027), date(2027, 3, 28))
        self.assertEqual(gregorian_easter(2028), date(2028, 4, 16))

    def test_rule_matching_across_all_rule_types(self):
        fixed = SpecialDate.from_dict(
            {
                "name": "Mean Girls Day",
                "rule": "fixed",
                "month": 10,
                "day": 3,
                "topic": "Mean Girls 2004 film",
            }
        )
        self.assertEqual(fixed.slug, "mean_girls_day")
        self.assertEqual(fixed.category, "Holiday Special — Mean Girls Day")
        self.assertTrue(fixed.matches(date(2026, 10, 3)))
        self.assertFalse(fixed.matches(date(2026, 10, 4)))

        memorial = SpecialDate.from_dict(
            {
                "name": "Memorial Day",
                "rule": "nth_weekday",
                "month": 5,
                "weekday": "monday",
                "nth": -1,
                "topic": "Memorial Day",
            }
        )
        self.assertTrue(memorial.matches(date(2026, 5, 25)))
        self.assertFalse(memorial.matches(date(2026, 5, 18)))
        self.assertTrue(memorial.matches(date(2027, 5, 31)))

        good_friday = SpecialDate.from_dict(
            {
                "name": "Good Friday",
                "rule": "easter",
                "offset_days": -2,
                "topic": "Good Friday",
            }
        )
        self.assertTrue(good_friday.matches(date(2026, 4, 3)))
        self.assertFalse(good_friday.matches(date(2026, 4, 5)))

        fri_13 = SpecialDate.from_dict(
            {
                "name": "Friday the 13th",
                "rule": "weekday_on_day",
                "weekday": "friday",
                "day": 13,
                "topic": "horror movies",
                "category": "Friday the 13th — Horror Movies",
            }
        )
        self.assertTrue(fri_13.matches(date(2026, 2, 13)))
        self.assertTrue(fri_13.matches(date(2026, 3, 13)))
        self.assertTrue(fri_13.matches(date(2026, 11, 13)))
        self.assertFalse(fri_13.matches(date(2026, 6, 13)))  # Saturday
        self.assertFalse(fri_13.matches(date(2026, 2, 20)))  # Friday the 20th

        oct_fri_13 = SpecialDate.from_dict(
            {
                "name": "Spooky Oct Friday 13",
                "rule": "weekday_on_day",
                "month": 10,
                "weekday": 4,
                "day": 13,
                "article": "Friday the 13th",
            }
        )
        self.assertTrue(oct_fri_13.matches(date(2028, 10, 13)))
        self.assertFalse(oct_fri_13.matches(date(2026, 2, 13)))

    def test_first_match_wins_and_invalid_entries_are_skipped(self):
        schedule = DateSchedule.from_dict(
            {
                "special_date": [
                    {
                        "name": "Specific Day",
                        "rule": "fixed",
                        "month": 2,
                        "day": 13,
                        "topic": "specific",
                    },
                    {
                        "name": "Friday the 13th",
                        "rule": "weekday_on_day",
                        "weekday": "friday",
                        "day": 13,
                        "topic": "horror",
                    },
                    # Invalid entries should be logged and skipped without raising
                    {"name": "", "rule": "fixed", "month": 1, "day": 1, "topic": "x"},
                    {"name": "Bad Rule", "rule": "lunar", "topic": "x"},
                    {"name": "No Target", "rule": "fixed", "month": 1, "day": 1},
                    {
                        "name": "Both Targets",
                        "rule": "fixed",
                        "month": 1,
                        "day": 1,
                        "topic": "a",
                        "article": "b",
                    },
                    {
                        "name": "Bad Fixed",
                        "rule": "fixed",
                        "month": 13,
                        "day": 1,
                        "topic": "x",
                    },
                    {
                        "name": "Bad Nth",
                        "rule": "nth_weekday",
                        "month": 5,
                        "weekday": "monday",
                        "nth": 0,
                        "topic": "x",
                    },
                    {
                        "name": "Bad Weekday",
                        "rule": "nth_weekday",
                        "month": 5,
                        "weekday": "funday",
                        "nth": 1,
                        "topic": "x",
                    },
                    {
                        "name": "Bad Day",
                        "rule": "weekday_on_day",
                        "weekday": "friday",
                        "day": 32,
                        "topic": "x",
                    },
                    {
                        "name": "Bad Month",
                        "rule": "weekday_on_day",
                        "weekday": "friday",
                        "day": 13,
                        "month": 0,
                        "topic": "x",
                    },
                ]
            }
        )
        self.assertEqual(len(schedule.entries), 2)
        self.assertEqual(schedule.match(date(2026, 2, 13)).name, "Specific Day")
        self.assertEqual(schedule.match(date(2026, 3, 13)).name, "Friday the 13th")
        self.assertIsNone(schedule.match(date(2026, 4, 15)))

    def test_repo_special_dates_toml_resolves_2026_calendar(self):
        schedule = DateSchedule.from_toml(
            os.path.join(PROJECT_ROOT, "special_dates.toml")
        )
        expected = {
            date(2026, 1, 1): "New Year's Day",
            date(2026, 1, 19): "Martin Luther King Jr. Day",
            date(2026, 2, 13): "Friday the 13th",
            date(2026, 2, 14): "Valentine's Day",
            date(2026, 2, 16): "Presidents' Day",
            date(2026, 3, 13): "Friday the 13th",
            date(2026, 3, 14): "Pi Day",
            date(2026, 3, 17): "St. Patrick's Day",
            date(2026, 4, 1): "April Fools' Day",
            date(2026, 4, 5): "Easter",
            date(2026, 4, 22): "Earth Day",
            date(2026, 5, 4): "Star Wars Day",
            date(2026, 5, 10): "Mother's Day",
            date(2026, 5, 25): "Memorial Day",
            date(2026, 6, 19): "Juneteenth",
            date(2026, 6, 21): "Father's Day",
            date(2026, 7, 4): "Independence Day",
            date(2026, 9, 7): "Labor Day",
            date(2026, 10, 3): "Mean Girls Day",
            date(2026, 10, 31): "Halloween",
            date(2026, 11, 11): "Veterans Day",
            date(2026, 11, 13): "Friday the 13th",
            date(2026, 11, 26): "Thanksgiving",
            date(2026, 12, 25): "Christmas",
            date(2026, 12, 31): "New Year's Eve",
        }
        actual = {d: entry.name for d, entry in schedule.list_matches_for_year(2026)}
        self.assertEqual(actual, expected)

    def test_from_toml_reads_temp_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, "dates.toml")
            with open(path, "w", encoding="utf-8") as file:
                file.write(
                    '[[special_date]]\nname = "Test"\nrule = "fixed"\n'
                    'month = 8\nday = 9\ntopic = "testing"\n'
                )
            schedule = DateSchedule.from_toml(path)
            self.assertEqual(schedule.match(date(2026, 8, 9)).name, "Test")


if __name__ == "__main__":
    unittest.main()
