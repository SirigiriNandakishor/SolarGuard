import re
import tempfile
import unittest
from io import BytesIO
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import patch

from app import app
from storage import local_storage


class PageReferences(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = []
        self.links = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if "id" in attributes:
            self.ids.append(attributes["id"])
        if tag == "a":
            self.links.append(
                (attributes.get("href", ""), attributes.get("aria-disabled") == "true")
            )


class FlaskPageRouteTests(unittest.TestCase):
    PAGES = {
        "/": "Solar Overview",
        "/performance": "Performance Analytics",
        "/predictions": "Predictions &amp; Risk Analysis",
        "/risk-analysis": "Diagnostics &amp; Component Health",
        "/recommendations": "Maintenance Recommendations",
        "/alerts": "Alert History",
        "/data-management": "Data Management",
        "/settings": "Settings &amp; Configuration",
    }

    def setUp(self):
        self.client = app.test_client()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        patchers = [
            patch.object(local_storage, "UPLOAD_PATH", Path(folder.name) / "active.csv"),
            patch.object(local_storage, "UPLOAD_METADATA_PATH",
                         Path(folder.name) / "active.json"),
        ]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def assert_rendered_page_is_wired(self, path, expected_title):
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn(expected_title, html)
        self.assertIn("Current CSV Analysis", html)

        parser = PageReferences()
        parser.feed(html)
        page_ids = set(parser.ids)
        self.assertEqual(len(parser.ids), len(page_ids), "Page contains duplicate IDs")

        javascript_ids = set(
            re.findall(r"""getElementById\(["']([^"']+)["']\)""", html)
        )
        self.assertFalse(
            javascript_ids - page_ids,
            f"JavaScript references missing IDs: {sorted(javascript_ids - page_ids)}",
        )

        dangling_fragments = {
            href[1:]
            for href, disabled in parser.links
            if href.startswith("#") and href != "#" and not disabled
        } - page_ids
        self.assertFalse(
            dangling_fragments,
            f"Links point to missing page sections: {sorted(dangling_fragments)}",
        )
        for href, _disabled in parser.links:
            if href.startswith("/") and not href.startswith("//"):
                with self.subTest(path=path, href=href):
                    self.assertEqual(self.client.get(href).status_code, 200)
        return html

    def test_all_pages_and_navigation(self):
        for path, expected_title in self.PAGES.items():
            with self.subTest(path=path):
                html = self.assert_rendered_page_is_wired(path, expected_title)
                self.assertIn('href="/"', html)
                self.assertIn('href="/performance"', html)

    def test_diagnostics_recommendations_link_opens_recommendations_route(self):
        response = self.client.get("/risk-analysis")
        self.assertEqual(response.status_code, 200)
        parser = PageReferences()
        parser.feed(response.get_data(as_text=True))
        self.assertIn(("/recommendations", False), parser.links)

    def test_dashboard_and_predictions_render_all_local_task_actions(self):
        for path in ("/", "/predictions"):
            with self.subTest(path=path):
                html = self.client.get(path).get_data(as_text=True)
                for action in ("schedule", "assign", "log"):
                    self.assertIn(f'data-task-action="{action}"', html)
                self.assertIn('id="maintenance-task-form"', html)
                self.assertIn('id="maintenance-task-list"', html)

    def test_performance_interaction_hooks_are_rendered(self):
        html = self.client.get("/performance").get_data(as_text=True)
        for interaction in (
            'id="pa-plant-selector"',
            'class="pa-window-btn',
            'class="pa-gran-btn',
            'id="toggle-actual-series"',
            'id="toggle-expected-series"',
            'id="gen-tooltip"',
            'class="elec-node',
            'class="temp-node',
            'id="pa-notif-btn"',
            'id="pa-notif-popover"',
        ):
            self.assertIn(interaction, html)

    def test_analysis_api_uses_demo_csv_by_default(self):
        response = self.client.get("/api/analysis")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json["is_demo"])
        self.assertTrue(response.json["validation"]["is_valid"])
        self.assertEqual(response.json["source_name"], "sample_data.csv")

    def test_upload_and_reset_csv(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(local_storage, "UPLOAD_PATH", Path(folder) / "active.csv"), \
                    patch.object(local_storage, "UPLOAD_METADATA_PATH",
                                 Path(folder) / "active.json"):
                content = (
                    "timestamp,temperature,voltage,current,power,irradiance\n"
                    "2026-12-20T09:00:00Z,32,220,5.2,1144,650\n"
                )
                response = self.client.post(
                    "/data/upload",
                    data={"file": (BytesIO(content.encode()), "plant-readings.csv")},
                    content_type="multipart/form-data",
                )
                self.assertEqual(response.status_code, 200, response.json)
                self.assertEqual(response.json["record_count"], 1)

                active = local_storage.active_dataset()
                self.assertFalse(active[2])
                self.assertEqual(active[1], "plant-readings.csv")
                analysis = self.client.get("/api/analysis").json
                self.assertFalse(analysis["is_demo"])
                self.assertEqual(analysis["source_name"], "plant-readings.csv")
                for path in self.PAGES:
                    with self.subTest(uploaded_source_page=path):
                        page = self.client.get(path).get_data(as_text=True)
                        self.assertIn("plant-readings.csv", page)
                        self.assertIn("UPLOADED CSV", page)
                        self.assertNotIn("Simulated CSV dataset active", page)

                reset = self.client.post("/data/reset")
                self.assertEqual(reset.status_code, 200)
                self.assertTrue(local_storage.active_dataset()[2])

    def test_recommendations_follow_each_uploaded_csv(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(local_storage, "UPLOAD_PATH",
                              Path(folder) / "active.csv"), \
                    patch.object(local_storage, "UPLOAD_METADATA_PATH",
                                 Path(folder) / "active.json"):
                declining = "timestamp,temperature,voltage,current,power,irradiance\n"
                stable = "timestamp,temperature,voltage,current,power,irradiance\n"
                for day, power in enumerate([1200, 1000, 800, 600, 400, 200, 100], 1):
                    stamp = f"2026-12-{day:02d}T12:00:00Z"
                    declining += f"{stamp},32,220,5.2,{power},800\n"
                    stable += f"{stamp},32,220,5.2,1000,800\n"

                first_upload = self.client.post(
                    "/data/upload",
                    data={"file": (BytesIO(declining.encode()), "declining.csv")},
                    content_type="multipart/form-data",
                )
                self.assertEqual(first_upload.status_code, 200, first_upload.json)
                first_analysis = self.client.get("/api/analysis").json
                first_page = self.client.get("/recommendations").get_data(as_text=True)
                self.assertFalse(first_analysis["is_demo"])
                self.assertIn(
                    'class="rec-details-panel border-t border-light-outline-variant pt-gutter-sm flex flex-col gap-2" hidden>',
                    first_page,
                )
                self.assertTrue(any(
                    item["recommendation_id"] == "REC-POWER"
                    for item in first_analysis["recommendations"]
                ))
                for item in first_analysis["recommendations"]:
                    self.assertIn(item["title"], first_page)
                self.assertIn("UPLOADED CSV", first_page)
                self.assertNotIn(
                    "Investigate possible inverter performance deviation",
                    first_page,
                )

                second_upload = self.client.post(
                    "/data/upload",
                    data={"file": (BytesIO(stable.encode()), "stable.csv")},
                    content_type="multipart/form-data",
                )
                self.assertEqual(second_upload.status_code, 200, second_upload.json)
                second_analysis = self.client.get("/api/analysis").json
                second_page = self.client.get("/recommendations").get_data(as_text=True)
                self.assertEqual(second_analysis["source_name"], "stable.csv")
                self.assertNotEqual(
                    first_analysis["recommendations"],
                    second_analysis["recommendations"],
                )
                for item in second_analysis["recommendations"]:
                    self.assertIn(item["title"], second_page)

    def test_invalid_active_csv_shows_recommendations_validation_state(self):
        with tempfile.TemporaryDirectory() as folder:
            active_csv = Path(folder) / "active.csv"
            active_csv.write_text("wrong,columns\n1,2\n", encoding="utf-8")
            with patch.object(local_storage, "UPLOAD_PATH", active_csv), \
                    patch.object(local_storage, "UPLOAD_METADATA_PATH",
                                 Path(folder) / "active.json"):
                response = self.client.get("/recommendations")
                self.assertEqual(response.status_code, 200)
                html = response.get_data(as_text=True)
                self.assertIn("Recommendations are unavailable", html)
                self.assertIn('href="/data-management"', html)
                self.assertNotIn(
                    "Investigate possible inverter performance deviation",
                    html,
                )

    def test_invalid_upload_does_not_replace_active_dataset(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(local_storage, "UPLOAD_PATH", Path(folder) / "active.csv"), \
                    patch.object(local_storage, "UPLOAD_METADATA_PATH",
                                 Path(folder) / "active.json"):
                response = self.client.post(
                    "/data/upload",
                    data={"file": (BytesIO(b"wrong,columns\n1,2\n"), "bad.csv")},
                    content_type="multipart/form-data",
                )
                self.assertEqual(response.status_code, 400)
                self.assertFalse(Path(folder, "active.csv").exists())

    def test_settings_are_saved_and_reset_locally(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(local_storage, "SETTINGS_PATH",
                              Path(folder) / "settings.json"):
                saved = self.client.post(
                    "/api/settings",
                    json={"cfg-app-name": "SolarGuard Local", "unknown": "ignored"},
                )
                self.assertEqual(saved.status_code, 200)
                self.assertEqual(saved.json["settings"], {
                    "cfg-app-name": "SolarGuard Local",
                })
                self.assertEqual(
                    self.client.get("/api/settings").json,
                    {"cfg-app-name": "SolarGuard Local"},
                )
                reset = self.client.delete("/api/settings")
                self.assertEqual(reset.status_code, 200)
                self.assertEqual(self.client.get("/api/settings").json, {})

    def test_maintenance_actions_are_validated_and_persisted_locally(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(local_storage, "TASKS_PATH",
                              Path(folder) / "maintenance_tasks.json"):
                missing_schedule = self.client.post(
                    "/api/tasks",
                    json={"action": "schedule", "title": "Inspect panel"},
                )
                self.assertEqual(missing_schedule.status_code, 400)
                self.assertIn("Scheduled date is required", missing_schedule.json["error"])
                for payload, expected_error in [
                    (
                        {"action": "assign", "title": "Review voltage trend"},
                        "Technician is required",
                    ),
                    (
                        {"action": "log", "title": "CSV review"},
                        "Task notes are required",
                    ),
                    (
                        {"action": "schedule", "title": "Inspect panel",
                         "scheduled_date": "not-a-date"},
                        "YYYY-MM-DD",
                    ),
                ]:
                    with self.subTest(invalid_task=payload):
                        response = self.client.post("/api/tasks", json=payload)
                        self.assertEqual(response.status_code, 400)
                        self.assertIn(expected_error, response.json["error"])

                actions = [
                    {
                        "action": "schedule",
                        "title": "Inspect panel",
                        "scheduled_date": "2026-12-25",
                    },
                    {
                        "action": "assign",
                        "title": "Review voltage trend",
                        "technician": "Alex",
                    },
                    {
                        "action": "log",
                        "title": "CSV review",
                        "notes": "Reviewed locally for the demonstration.",
                    },
                ]
                for action in actions:
                    with self.subTest(action=action["action"]):
                        response = self.client.post("/api/tasks", json=action)
                        self.assertEqual(response.status_code, 201, response.json)
                        self.assertTrue(response.json["success"])

                tasks = self.client.get("/api/tasks")
                self.assertEqual(tasks.status_code, 200)
                self.assertEqual(
                    [task["action"] for task in tasks.json["tasks"]],
                    ["schedule", "assign", "log"],
                )
                self.assertEqual(
                    tasks.json["tasks"][1]["technician"],
                    "Alex",
                )


if __name__ == "__main__":
    unittest.main()
