import unittest
from datetime import datetime

from backend import alert_manager as am
from backend.recommendations import generate_recommendations


def make_alert(level="High", score=80, source="panel-1"):
    risk = {"risk_level": level, "risk_score": score, "source_id": source}
    prediction = {"trends": {"power": "declining"}}
    return am.generate_alerts(risk, generate_recommendations(risk, prediction))[0]


class AlertTests(unittest.TestCase):
    def test_generation_and_local_time(self):
        alert = make_alert()
        self.assertEqual(alert["status"], "pending")
        self.assertEqual(alert["risk_score"], 80.0)
        created = datetime.fromisoformat(alert["created_at"])
        self.assertEqual(created.utcoffset(), datetime.now().astimezone().utcoffset())

    def test_eligibility(self):
        for level, expected in [("High", True), ("Medium", True),
                                ("Unknown", True), ("Low", False)]:
            with self.subTest(level=level):
                self.assertEqual(am.should_send_alert(make_alert(level)), expected)

    def test_duplicates(self):
        sent = {**make_alert(), "status": "published"}
        self.assertTrue(am.prevent_duplicate_alerts(
            make_alert(score=81), [sent])["is_duplicate"])
        self.assertTrue(am.prevent_duplicate_alerts(
            make_alert("Medium"), [sent])["should_send"])
        self.assertTrue(am.prevent_duplicate_alerts(
            make_alert(source="panel-2"), [sent])["should_send"])

    def test_failed_send_can_be_retried(self):
        failed = {**make_alert(), "status": "failed"}
        self.assertTrue(am.prevent_duplicate_alerts(
            make_alert(), [failed])["should_send"])

    def test_condition_returning_is_sent_again(self):
        history = [{**make_alert(level), "status": "published"}
                   for level in ["High", "Medium"]]
        self.assertTrue(am.prevent_duplicate_alerts(
            make_alert("High"), history)["should_send"])

    def test_message_with_no_score(self):
        for score in [None, float("nan"), "80", True]:
            with self.subTest(score=score):
                content = am.format_alert_message(make_alert("Unknown", score))
                self.assertIn("Risk score: Not available", content["message"])
                self.assertIn("Risk level: Unknown", content["message"])
                self.assertIn("not a confirmed", content["message"])

    def test_zero_score_is_kept(self):
        content = am.format_alert_message(make_alert(score=0))
        self.assertIn("Risk score: 0", content["message"])


if __name__ == "__main__":
    unittest.main()
