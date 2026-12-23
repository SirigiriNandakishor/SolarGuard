"""Tests for backend/risk_analyser.py using synthetic data."""

import json
import os
import sys
import unittest

import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))
import prediction_engine as engine  # noqa: E402
import risk_analyser as risk  # noqa: E402
from tests.test_prediction import make_data  # noqa: E402


def prediction(trend="stable", **metrics):
    """Hand-made prediction result with healthy defaults."""
    base = {"weekly_change_percent": 0, "recent_vs_earlier_percent": 0,
            "normalised_change_percent": 0, "temperature_shift_c": 0,
            "voltage_shift_percent": 0, "current_shift_percent": 0,
            "recent_zero_share": 0}
    base.update(metrics)
    return {"trend": trend, "metrics": base, "warnings": []}


class LevelTests(unittest.TestCase):
    def test_low(self):
        result = risk.calculate_risk(prediction())
        self.assertEqual((result["risk_level"], result["risk_score"]), ("Low", 0))

    def test_medium(self):
        result = risk.calculate_risk(prediction(
            "declining", weekly_change_percent=-6, normalised_change_percent=-7))
        self.assertEqual((result["risk_level"], result["risk_score"]), ("Medium", 45))

    def test_high(self):
        result = risk.calculate_risk(prediction(
            "declining", weekly_change_percent=-12, normalised_change_percent=-25))
        self.assertEqual((result["risk_level"], result["risk_score"]), ("High", 75))

    def test_score_capped(self):
        result = risk.calculate_risk(prediction(
            "declining", weekly_change_percent=-30, normalised_change_percent=-50,
            temperature_shift_c=9, voltage_shift_percent=-9,
            current_shift_percent=-40, recent_zero_share=0.5))
        self.assertEqual(result["risk_score"], 100)

    def test_level_boundaries(self):
        cases = {0: "Low", 39: "Low", 40: "Medium", 69: "Medium", 70: "High", 100: "High"}
        for score, level in cases.items():
            self.assertEqual(risk.level_from_score(score), level)

    def test_factor_boundaries(self):
        cases = [(-1.99, 0), (-2, 20), (-4.99, 20), (-5, 35), (-10, 45)]
        for weekly, points in cases:
            result = risk.calculate_risk(prediction("declining", weekly_change_percent=weekly))
            self.assertEqual(result["risk_score"], points, weekly)
        for drop, points in [(-4.99, 0), (-5, 10), (-10, 20), (-20, 30)]:
            result = risk.calculate_risk(prediction(normalised_change_percent=drop))
            self.assertEqual(result["risk_score"], points, drop)


class MissingDataTests(unittest.TestCase):
    def test_no_metrics_is_unknown_not_low(self):
        for value in ({}, None, {"metrics": {}}):
            result = risk.calculate_risk(value)
            self.assertEqual(result["risk_level"], "Unknown")
            self.assertIsNone(result["risk_score"])

    def test_some_metrics_missing_or_invalid(self):
        result = risk.calculate_risk(prediction(
            voltage_shift_percent=None, current_shift_percent="bad",
            temperature_shift_c=float("nan")))
        self.assertEqual(result["risk_level"], "Low")
        self.assertIn("voltage_shift_percent", result["data_quality_note"])
        json.dumps(result, allow_nan=False)


class EndToEndTests(unittest.TestCase):
    def run_pipeline(self, data):
        result = risk.analyse_risk(data, engine.predict_performance(data))
        json.dumps(result, allow_nan=False)
        return result

    def test_healthy(self):
        self.assertEqual(self.run_pipeline(make_data())["risk_level"], "Low")

    def test_steep_decline(self):
        self.assertEqual(self.run_pipeline(make_data(step=-4))["risk_level"], "High")

    def test_cloudy_week_is_not_scored_as_fault(self):
        data = make_data()
        cloudy = data["timestamp"] >= pd.Timestamp("2026-01-24")
        data.loc[cloudy, ["power", "current", "irradiance"]] *= 0.6
        result = self.run_pipeline(data)
        self.assertEqual(result["supporting_metrics"]["normalised_change_percent"], 0)
        self.assertNotIn("Recent power", " ".join(result["reasons"]))

    def test_fading_sunlight_is_not_scored_as_fault(self):
        data = make_data()
        day = (data["timestamp"] - data["timestamp"].min()).dt.days
        data[["power", "current", "irradiance"]] = data[
            ["power", "current", "irradiance"]].mul(1 - 0.015 * day, axis=0)
        result = self.run_pipeline(data)
        self.assertEqual((result["risk_level"], result["risk_score"]), ("Low", 0))

    def test_decline_without_irradiance(self):
        data = make_data(step=-4).drop(columns="irradiance")
        self.assertEqual(self.run_pipeline(data)["risk_level"], "High")

    def test_empty(self):
        self.assertEqual(self.run_pipeline(pd.DataFrame())["risk_level"], "Unknown")


if __name__ == "__main__":
    unittest.main()
