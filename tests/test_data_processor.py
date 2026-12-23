"""Tests for backend/data_processor.py (standard-library unittest)."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from backend import data_processor as dp

HEADER = "timestamp,temperature,voltage,current,power,irradiance\n"
ROW_1 = "2026-12-20 09:00,32,220,5.2,1144,650\n"
ROW_2 = "2026-12-20 10:00,35,218,5.0,1090,720\n"
ROW_3 = "2026-12-20 11:00,38,215,4.8,1032,780\n"


class DataProcessorTests(unittest.TestCase):

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def make_csv(self, content, name="data.csv"):
        path = self.folder / name
        path.write_text(content, encoding="utf-8")
        return path

    def process(self, content, name="data.csv"):
        return dp.process_dataset(self.make_csv(content, name))

    def assert_has_error(self, result, text):
        self.assertFalse(result["is_valid"])
        self.assertTrue(any(text in e for e in result["errors"]), result["errors"])

    def test_valid_csv(self):
        result = self.process(HEADER + ROW_1 + ROW_2 + ROW_3)

        self.assertTrue(result["is_valid"])
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["record_count"], 3)
        self.assertEqual(result["summary"], {
            "total_records": 3,
            "average_temperature": 35.0,
            "average_voltage": 217.67,
            "average_current": 5.0,
            "average_power": 1088.67,
            "maximum_power": 1144.0,
            "minimum_power": 1032.0,
            "average_irradiance": 716.67,
        })

    def test_iso_timestamp_with_utc_suffix(self):
        result = self.process(
            HEADER + "2026-12-20T09:00:00Z,32,220,5.2,1144,650\n"
        )

        self.assertTrue(result["is_valid"])
        self.assertEqual(result["record_count"], 1)

    def test_missing_required_columns(self):
        result = self.process("timestamp,voltage\n2026-12-20 09:00,220\n")

        self.assert_has_error(result, "temperature, current, power")

    def test_missing_values_are_reported_and_kept(self):
        path = self.make_csv(
            HEADER + "2026-12-20 09:00,,220,5.2,1144,650\n" + ROW_2
        )
        result = dp.process_dataset(path)
        cleaned = dp.clean_dataset(dp.load_csv(path))

        self.assert_has_error(result, "Missing values in 'temperature' at data row(s) 1")
        self.assertEqual(len(cleaned), 2)
        self.assertTrue(pd.isna(cleaned.loc[0, "temperature"]))

    def test_invalid_timestamps(self):
        for bad in ["yesterday", "20-12-2026 09:00", "2026-13-01 09:00",
                    "3000-01-01 09:00", "0001-01-01 09:00"]:
            with self.subTest(bad=bad):
                result = self.process(HEADER + f"{bad},32,220,5.2,1144,650\n")
                self.assert_has_error(result, "Invalid timestamps")

    def test_duplicate_timestamps_in_different_formats(self):
        repeat = "2026-12-20 09:00:00,33,221,5.1,1127,660\n"
        result = self.process(HEADER + ROW_1 + repeat)

        self.assert_has_error(result, "Duplicate timestamps at data row(s) 1, 2")
        self.assertEqual(result["record_count"], 2)
        self.assertEqual(result["summary"], {})

    def test_empty_csv(self):
        for content in ["", "\n\n", HEADER]:
            with self.subTest(content=content):
                result = self.process(content)
                self.assertFalse(result["is_valid"])
                self.assertEqual(result["record_count"], 0)
                self.assertTrue(result["errors"])

    def test_invalid_numeric_values(self):
        for bad in ["abc", "inf", "-inf", "1e999"]:
            with self.subTest(bad=bad):
                result = self.process(
                    HEADER + f"2026-12-20 09:00,32,{bad},5.2,1144,650\n"
                )
                self.assert_has_error(result, "'voltage'")

    def test_irradiance_column_is_optional(self):
        result = self.process(
            "timestamp,temperature,voltage,current,power\n"
            "2026-12-20 09:00,32,220,5.2,1144\n"
        )

        self.assertTrue(result["is_valid"])
        self.assertNotIn("average_irradiance", result["summary"])
        self.assertTrue(result["warnings"])

    def test_negative_value_is_a_warning(self):
        result = self.process(HEADER + "2026-12-20 00:00,12,0,0,-1,0\n")

        self.assertTrue(result["is_valid"])
        self.assertTrue(any("'power'" in w for w in result["warnings"]))

    def test_summary_calculations_skip_missing_values(self):
        data = pd.DataFrame({
            "timestamp": ["2026-12-20 09:00", "2026-12-20 10:00"],
            "temperature": ["30", ""],
            "voltage": ["200", "220"],
            "current": ["4", "6"],
            "power": ["800", "1320"],
        })
        summary = dp.generate_summary(data)

        self.assertEqual(summary["total_records"], 2)
        self.assertEqual(summary["average_temperature"], 30.0)
        self.assertEqual(summary["average_voltage"], 210.0)
        self.assertEqual(summary["average_current"], 5.0)
        self.assertEqual(summary["average_power"], 1060.0)
        self.assertEqual(summary["maximum_power"], 1320.0)
        self.assertEqual(summary["minimum_power"], 800.0)

    def test_cleaning_does_not_change_the_original(self):
        original = dp.load_csv(self.make_csv(HEADER + ROW_1))
        before = original.copy()
        cleaned = dp.clean_dataset(original)

        pd.testing.assert_frame_equal(original, before)
        self.assertTrue(pd.api.types.is_datetime64_any_dtype(cleaned["timestamp"]))
        self.assertTrue(pd.api.types.is_float_dtype(cleaned["power"]))

    def test_missing_file(self):
        result = dp.process_dataset(self.folder / "none.csv")

        self.assert_has_error(result, "File not found")

    def test_wrong_extension(self):
        result = self.process(HEADER + ROW_1, name="data.txt")

        self.assert_has_error(result, "Incorrect file format")

    def test_extra_values_in_a_row(self):
        result = self.process(HEADER + ROW_1.strip() + ",99\n")

        self.assert_has_error(result, "more values than the header")

    def test_binary_file(self):
        path = self.folder / "image.csv"
        path.write_bytes(b"\x89PNG\r\n\x1a\n\x00\xff")

        self.assertFalse(dp.process_dataset(path)["is_valid"])

    def test_unexpected_exception(self):
        path = self.make_csv(HEADER + ROW_1)
        with patch.object(dp, "validate_dataset", side_effect=RuntimeError("boom")):
            with self.assertLogs(dp.logger, level="ERROR"):
                result = dp.process_dataset(path)

        self.assert_has_error(result, "unexpected error")


if __name__ == "__main__":
    unittest.main()
