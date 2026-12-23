import re
import os
import tempfile
import unittest
from io import BytesIO
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import patch

from app import app
from storage import local_storage
from werkzeug.security import generate_password_hash
from aws import dynamodb_service, s3_service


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
        self.previous_auth = (
            app.config["AUTH_USERNAME"],
            app.config["AUTH_PASSWORD_HASH"],
            app.config["AUTH_CONFIGURED"],
        )
        app.config.update(
            AUTH_USERNAME="test-operator",
            AUTH_PASSWORD_HASH=generate_password_hash("test-only-password"),
            AUTH_CONFIGURED=True,
        )
        self.addCleanup(self.restore_auth_config)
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

    def restore_auth_config(self):
        app.config.update(
            AUTH_USERNAME=self.previous_auth[0],
            AUTH_PASSWORD_HASH=self.previous_auth[1],
            AUTH_CONFIGURED=self.previous_auth[2],
        )

    def csrf_token(self):
        html = self.client.get("/login").get_data(as_text=True)
        match = re.search(
            r'<meta name="csrf-token" content="([^"]+)"', html
        )
        self.assertIsNotNone(match)
        return match.group(1)

    def login(self):
        page = self.client.get("/login")
        html = page.get_data(as_text=True)
        match = re.search(r'name="csrf_token" value="([^"]+)"', html)
        self.assertIsNotNone(match)
        return self.client.post(
            "/login",
            data={
                "csrf_token": match.group(1),
                "username": "test-operator",
                "password": "test-only-password",
            },
        )

    def post_json(self, path, payload, method="POST"):
        return self.client.open(
            path,
            method=method,
            json=payload,
            headers={"X-CSRF-Token": self.csrf_token()},
        )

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
                if path == "/predictions":
                    self.assertIn('id="saved-analysis-history-body"', html)
                    self.assertIn("No analysis history is retained in local mode.", html)

    def test_login_logout_and_invalid_credentials(self):
        page = self.client.get("/login")
        self.assertEqual(page.status_code, 200)
        token = re.search(
            r'name="csrf_token" value="([^"]+)"',
            page.get_data(as_text=True),
        ).group(1)
        rejected = self.client.post(
            "/login",
            data={
                "csrf_token": token,
                "username": "test-operator",
                "password": "wrong-password",
            },
        )
        self.assertEqual(rejected.status_code, 401)
        self.assertIn("was not accepted", rejected.get_data(as_text=True))
        self.assertEqual(self.client.get("/api/settings").status_code, 401)

        accepted = self.login()
        self.assertEqual(accepted.status_code, 302)
        self.assertEqual(accepted.headers["Location"], "/")
        self.assertEqual(self.client.get("/api/settings").status_code, 200)

        logged_out = self.client.post(
            "/logout",
            headers={"X-CSRF-Token": self.csrf_token()},
        )
        self.assertEqual(logged_out.status_code, 302)
        self.assertIn("/login", logged_out.headers["Location"])
        self.assertEqual(self.client.get("/api/settings").status_code, 401)

    def test_protected_routes_reject_anonymous_users(self):
        token = self.csrf_token()
        for path, method, data in [
            ("/data/upload", "POST", {}),
            ("/data/reset", "POST", {}),
            ("/api/settings", "GET", None),
            ("/api/settings", "POST", {}),
            ("/api/settings", "DELETE", None),
            ("/api/tasks", "GET", None),
            ("/api/tasks", "POST", {}),
        ]:
            with self.subTest(path=path, method=method):
                response = self.client.open(
                    path,
                    method=method,
                    json=data if method in {"POST", "PUT", "PATCH"} else None,
                    headers={"X-CSRF-Token": token},
                )
                self.assertEqual(
                    response.status_code,
                    302 if not path.startswith("/api/") else 401,
                )

    def test_csrf_protects_login_and_authenticated_write_routes(self):
        self.assertEqual(
            self.client.post(
                "/login",
                data={"username": "test-operator", "password": "test-only-password"},
            ).status_code,
            400,
        )
        self.assertEqual(self.login().status_code, 302)
        response = self.client.post("/data/reset")
        self.assertEqual(response.status_code, 400)
        self.assertIn("CSRF", response.get_data(as_text=True))

    def test_writes_are_disabled_when_shared_account_is_unconfigured(self):
        app.config["AUTH_CONFIGURED"] = False
        response = self.client.post(
            "/data/reset",
            headers={"X-CSRF-Token": self.csrf_token()},
        )
        self.assertEqual(response.status_code, 503)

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
        self.assertEqual(self.login().status_code, 302)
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
                    headers={"X-CSRF-Token": self.csrf_token()},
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

                reset = self.client.post(
                    "/data/reset",
                    headers={"X-CSRF-Token": self.csrf_token()},
                )
                self.assertEqual(reset.status_code, 200)
                self.assertTrue(local_storage.active_dataset()[2])

    def test_aws_upload_uses_s3_and_persists_analysis_history(self):
        self.assertEqual(self.login().status_code, 302)
        with tempfile.TemporaryDirectory() as folder, \
                patch.dict(os.environ, {
                    "SOLARGUARD_MODE": "aws",
                    "SOLARGUARD_S3_BUCKET": "solarguard-test-bucket",
                    "SOLARGUARD_DYNAMODB_TABLE": "SolarGuardTestRecords",
                    "SOLARGUARD_SNS_TOPIC_ARN": "",
                }, clear=True), \
                patch.object(local_storage, "UPLOAD_PATH",
                             Path(folder) / "active.csv"), \
                patch.object(local_storage, "UPLOAD_METADATA_PATH",
                             Path(folder) / "active.json"), \
                patch.object(s3_service, "upload_dataset", return_value={
                    "success": True, "key": "datasets/20261223T120000+0530_id_readings.csv",
                }) as upload_to_s3, \
                patch.object(s3_service, "set_active_dataset_key", return_value={
                    "success": True, "key": "datasets/20261223T120000+0530_id_readings.csv",
                }) as set_active, \
                patch.object(dynamodb_service, "save_analysis_record", return_value={
                    "success": True, "record_id": "test-record",
                }) as save_history:
            response = self.client.post(
                "/data/upload",
                data={"file": (BytesIO(
                    b"timestamp,temperature,voltage,current,power,irradiance\n"
                    b"2026-12-20T09:00:00Z,32,220,5.2,1144,650\n"
                ), "readings.csv")},
                content_type="multipart/form-data",
                headers={"X-CSRF-Token": self.csrf_token()},
            )
            self.assertEqual(response.status_code, 200, response.json)
            self.assertEqual(response.json["storage_backend"], "s3")
            self.assertTrue(response.json["history_saved"])
            self.assertEqual(response.json["notification_status"], "not_configured")
            upload_to_s3.assert_called_once()
            set_active.assert_called_once_with(
                "datasets/20261223T120000+0530_id_readings.csv"
            )
            saved_record = save_history.call_args.args[0]
            self.assertEqual(saved_record["source_name"], "readings.csv")
            self.assertIn("risk_level", saved_record)
            self.assertIn("recommendation_summary", saved_record)

    def test_aws_active_csv_is_downloaded_and_cached(self):
        with tempfile.TemporaryDirectory() as folder, \
                patch.dict(os.environ, {
                    "SOLARGUARD_MODE": "aws",
                    "SOLARGUARD_S3_BUCKET": "solarguard-test-bucket",
                    "SOLARGUARD_DYNAMODB_TABLE": "SolarGuardTestRecords",
                }, clear=True), \
                patch.object(local_storage, "UPLOAD_PATH",
                             Path(folder) / "active.csv"), \
                patch.object(local_storage, "UPLOAD_METADATA_PATH",
                             Path(folder) / "active.json"), \
                patch.object(s3_service, "get_active_dataset_key", return_value={
                    "success": True,
                    "key": "datasets/20261223T120000+0530_id_readings.csv",
                }), \
                patch.object(s3_service, "download_dataset") as download:
            csv_content = (
                "timestamp,temperature,voltage,current,power,irradiance\n"
                "2026-12-20T09:00:00Z,32,220,5.2,1144,650\n"
            )

            def write_cache(_key, destination):
                Path(destination).write_text(csv_content, encoding="utf-8")
                return {"success": True, "path": str(destination)}

            download.side_effect = write_cache
            active = local_storage.active_dataset()
            self.assertFalse(active[2])
            self.assertEqual(active[1], "readings.csv")
            self.assertEqual(active[0], Path(folder) / "active.csv")
            self.assertEqual(local_storage.active_dataset(), active)
            download.assert_called_once()

    def test_analysis_history_api_uses_dynamodb_only_in_aws_mode(self):
        self.assertEqual(self.client.get("/api/analysis/history").status_code, 401)
        self.assertEqual(self.login().status_code, 302)
        local = self.client.get("/api/analysis/history")
        self.assertEqual(local.status_code, 200)
        self.assertEqual(local.json["storage_backend"], "local")
        self.assertEqual(local.json["records"], [])

        with patch.dict(os.environ, {
                "SOLARGUARD_MODE": "aws",
                "SOLARGUARD_S3_BUCKET": "solarguard-test-bucket",
                "SOLARGUARD_DYNAMODB_TABLE": "SolarGuardTestRecords",
        }, clear=True), patch.object(dynamodb_service, "list_analysis_records",
                                    return_value={"success": True, "records": [
                                        {"source_name": "readings.csv"},
                                    ]}) as list_history:
            invalid_limit = self.client.get("/api/analysis/history?limit=101")
            self.assertEqual(invalid_limit.status_code, 400)
            list_history.assert_not_called()
            response = self.client.get("/api/analysis/history?limit=10")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json["storage_backend"], "dynamodb")
            self.assertEqual(response.json["records"][0]["source_name"], "readings.csv")
            list_history.assert_called_once_with(limit=10)

    def test_recommendations_follow_each_uploaded_csv(self):
        self.assertEqual(self.login().status_code, 302)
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
                    headers={"X-CSRF-Token": self.csrf_token()},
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
                    headers={"X-CSRF-Token": self.csrf_token()},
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
        self.assertEqual(self.login().status_code, 302)
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(local_storage, "UPLOAD_PATH", Path(folder) / "active.csv"), \
                    patch.object(local_storage, "UPLOAD_METADATA_PATH",
                                 Path(folder) / "active.json"):
                response = self.client.post(
                    "/data/upload",
                    data={"file": (BytesIO(b"wrong,columns\n1,2\n"), "bad.csv")},
                    content_type="multipart/form-data",
                    headers={"X-CSRF-Token": self.csrf_token()},
                )
                self.assertEqual(response.status_code, 400)
                self.assertFalse(Path(folder, "active.csv").exists())

    def test_settings_are_saved_and_reset_locally(self):
        self.assertEqual(self.login().status_code, 302)
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(local_storage, "SETTINGS_PATH",
                              Path(folder) / "settings.json"):
                saved = self.client.post(
                    "/api/settings",
                    json={"cfg-app-name": "SolarGuard Local", "unknown": "ignored"},
                    headers={"X-CSRF-Token": self.csrf_token()},
                )
                self.assertEqual(saved.status_code, 200)
                self.assertEqual(saved.json["settings"], {
                    "cfg-app-name": "SolarGuard Local",
                })
                self.assertEqual(
                    self.client.get("/api/settings").json,
                    {"cfg-app-name": "SolarGuard Local"},
                )
                reset = self.client.delete(
                    "/api/settings",
                    headers={"X-CSRF-Token": self.csrf_token()},
                )
                self.assertEqual(reset.status_code, 200)
                self.assertEqual(self.client.get("/api/settings").json, {})

    def test_maintenance_actions_are_validated_and_persisted_locally(self):
        self.assertEqual(self.login().status_code, 302)
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(local_storage, "TASKS_PATH",
                              Path(folder) / "maintenance_tasks.json"):
                missing_schedule = self.post_json(
                    "/api/tasks",
                    {"action": "schedule", "title": "Inspect panel"},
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
                        response = self.post_json("/api/tasks", payload)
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
                        response = self.post_json("/api/tasks", action)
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
