"""Tests for backend/prediction_engine.py using synthetic data."""

import json
import os
import sys
import unittest

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))
import prediction_engine as engine  # noqa: E402


def make_data(days=30, start=200.0, step=0.0, hours=(8, 10, 12, 14, 16)):
    """Synthetic readings where daily power starts at `start` and changes by `step`."""
    rows = []
    for d in range(days):
        for h in hours:
            power = start + step * d
            rows.append({
                "timestamp": pd.Timestamp("2026-01-01") + pd.Timedelta(days=d, hours=h),
                "temperature": 35.0, "voltage": 30.0,
                "current": power / 30.0, "power": power, "irradiance": 800.0,
            })
    return pd.DataFrame(rows)


class TrendTests(unittest.TestCase):
    def test_increasing(self):
        result = engine.predict_performance(make_data(step=2))
        self.assertEqual(result["trend"], "increasing")
        self.assertTrue(result["success"])

    def test_stable_and_constant(self):
        result = engine.predict_performance(make_data())
        self.assertEqual(result["trend"], "stable")
        self.assertEqual({p["power"] for p in result["predicted_power"]}, {200.0})
        self.assertTrue(any("constant" in w for w in result["warnings"]))

    def test_declining(self):
        result = engine.predict_performance(make_data(step=-2))
        self.assertEqual(result["trend"], "declining")
        powers = [p["power"] for p in result["predicted_power"]]
        self.assertEqual(powers, sorted(powers, reverse=True))
        self.assertTrue(engine.detect_underperformance(
            make_data(step=-2))["indicators"]["declining_power"])

    def test_forecast_never_negative(self):
        result = engine.predict_performance(make_data(step=-6), horizon_days=30)
        self.assertGreaterEqual(min(p["power"] for p in result["predicted_power"]), 0)

    def test_night_zeros_ignored(self):
        data = make_data(hours=(0, 2, 8, 12, 16))
        data.loc[data["timestamp"].dt.hour < 6, ["power", "irradiance"]] = 0
        self.assertEqual(engine.analyse_performance(data)["min_power"], 200.0)
        self.assertFalse(engine.detect_underperformance(data)["indicators"]["zero_output"])


class HorizonTests(unittest.TestCase):
    def test_supported_horizons(self):
        for horizon in (7, 14, 30):
            result = engine.predict_performance(make_data(), horizon)
            self.assertEqual(len(result["predicted_power"]), horizon)

    def test_unsupported_horizon(self):
        for bad in (0, 10, -7, "7"):
            with self.assertRaises(ValueError):
                engine.predict_performance(make_data(), bad)

    def test_horizon_too_long_for_history(self):
        data = make_data(days=10)
        self.assertTrue(engine.predict_performance(data, 7)["success"])
        result = engine.predict_performance(data, 30)
        self.assertFalse(result["success"])
        self.assertEqual(result["predicted_power"], [])


class BadDataTests(unittest.TestCase):
    def test_insufficient(self):
        result = engine.predict_performance(make_data(days=3))
        self.assertFalse(result["success"])
        self.assertEqual(result["trend"], "unknown")
        self.assertEqual(result["predicted_power"], [])
        self.assertTrue(result["warnings"])

    def test_empty_inputs(self):
        for data in (pd.DataFrame(), make_data().iloc[0:0]):
            self.assertFalse(engine.predict_performance(data)["success"])
            self.assertFalse(engine.analyse_performance(data)["success"])
            self.assertFalse(engine.detect_underperformance(data)["success"])

    def test_not_a_dataframe(self):
        with self.assertRaises(TypeError):
            engine.analyse_performance([1, 2, 3])

    def test_invalid_and_missing_values(self):
        data = make_data().astype({"power": object, "timestamp": object})
        data.loc[0, "power"] = "abc"
        data.loc[1, "power"] = np.inf
        data.loc[2, "power"] = -50
        data.loc[3, "power"] = np.nan
        data.loc[4, "timestamp"] = "not a date"
        result = engine.predict_performance(data)
        self.assertTrue(result["success"])
        self.assertEqual(result["predicted_power"][0]["power"], 200.0)
        self.assertTrue(any("invalid" in w for w in result["warnings"]))

    def test_all_zero_power(self):
        data = make_data(start=0)
        result = engine.predict_performance(data)
        json.dumps(result, allow_nan=False)
        self.assertEqual(result["trend"], "stable")
        self.assertTrue(result["indicators"]["zero_output"])

    def test_missing_irradiance(self):
        data = make_data(step=-2).drop(columns="irradiance")
        result = engine.predict_performance(data)
        self.assertEqual(result["trend"], "declining")
        self.assertEqual(result["daytime_basis"], "fixed daytime hours")

    def test_missing_column(self):
        result = engine.predict_performance(make_data().drop(columns="power"))
        self.assertFalse(result["success"])
        self.assertTrue(any("power" in w for w in result["warnings"]))

    def test_irregular_and_shuffled_timestamps(self):
        data = make_data(days=60, step=-1)
        days = (data["timestamp"] - data["timestamp"].min()).dt.days
        data = data[days.isin([0, 1, 4, 9, 11, 20, 33, 34, 50, 59])]
        result = engine.predict_performance(data.sample(frac=1, random_state=1))
        self.assertEqual(result["trend"], "declining")
        self.assertTrue(any("gaps" in w for w in result["warnings"]))

    def test_timezone_strings(self):
        data = make_data()
        data["timestamp"] = data["timestamp"].dt.strftime("%Y-%m-%dT%H:%M:%S+05:30")
        self.assertEqual(engine.predict_performance(data)["days_of_data"], 30)

    def test_output_is_json_and_input_unchanged(self):
        data = make_data(step=-1)
        before = data.copy()
        for function in (engine.analyse_performance, engine.predict_performance,
                         engine.detect_underperformance):
            json.dumps(function(data), allow_nan=False)
        pd.testing.assert_frame_equal(data, before)


if __name__ == "__main__":
    unittest.main()
