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

                reset = self.client.post("/data/reset")
                self.assertEqual(reset.status_code, 200)
                self.assertTrue(local_storage.active_dataset()[2])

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


if __name__ == "__main__":
    unittest.main()
