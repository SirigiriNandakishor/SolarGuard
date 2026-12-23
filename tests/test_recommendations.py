import unittest

from backend.recommendations import generate_recommendations

FIELDS = {"recommendation_id", "title", "description", "priority",
          "related_component", "reason", "suggested_action",
          "expected_benefit", "status"}
STABLE = {"trends": {"power": "stable"}}


def run(level, trends):
    result = generate_recommendations({"risk_level": level}, {"trends": trends})
    return {r["recommendation_id"]: r for r in result}


class RecommendationTests(unittest.TestCase):
    def test_high_risk(self):
        found = run("High", {"power": "declining", "voltage": "variable"})
        self.assertEqual(set(found), {"REC-HIGH-REVIEW", "REC-POWER", "REC-VOLTAGE"})
        for item in found.values():
            self.assertEqual(item["priority"], "High")
            self.assertEqual(set(item), FIELDS)

    def test_medium_risk(self):
        found = run("medium", {"temperature": "rising", "current": "unstable"})
        self.assertEqual(set(found), {"REC-TEMPERATURE", "REC-CURRENT"})
        self.assertTrue(all(r["priority"] == "Medium" for r in found.values()))

    def test_low_risk(self):
        found = run("Low", {"power": "stable"})
        self.assertEqual(found["REC-MONITOR"]["priority"], "Low")

    def test_unknown_is_never_low(self):
        for risk in [None, {}, {"risk_level": "Unknown"}, {"risk_level": "??"}]:
            with self.subTest(risk=risk):
                result = generate_recommendations(risk, STABLE)
                self.assertEqual(result[0]["recommendation_id"], "REC-RISK-UNKNOWN")
                self.assertNotIn("Low", [r["priority"] for r in result])

    def test_empty_prediction(self):
        for prediction in [None, {}, {"trends": {}}]:
            with self.subTest(prediction=prediction):
                result = generate_recommendations({"risk_level": "Low"}, prediction)
                self.assertEqual(result[0]["recommendation_id"], "REC-DATA-CHECK")


if __name__ == "__main__":
    unittest.main()
