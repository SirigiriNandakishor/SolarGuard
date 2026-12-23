"""All AWS calls are replaced with mocks. No network or boto3 is needed."""

import os
import tempfile
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, patch

from aws import dynamodb_service as db
from aws import s3_service as s3
from aws import sns_service as sns

CONTENT = {"subject": "Alert\nline", "message": "Hello"}


class FakeAWSError(Exception):
    """Has the same 'response' shape as botocore's ClientError."""
    def __init__(self):
        super().__init__("secret detail")
        self.response = {"Error": {"Code": "AccessDenied"}}


class LocalModeTests(unittest.TestCase):
    def test_no_aws_calls_in_local_mode(self):
        with patch.dict(os.environ, {}, clear=True), \
                patch("aws._boto3") as boto:
            results = [
                s3.upload_dataset("a.csv"),
                s3.download_dataset("datasets/a.csv", "a.csv"),
                s3.list_datasets(),
                db.save_analysis_record({}),
                db.get_analysis_record("1"),
                db.list_analysis_records(),
                sns.publish_alert(CONTENT),
            ]
            boto.assert_not_called()
        for result in results:
            self.assertFalse(result["success"])
            self.assertEqual(result["error_code"], "ConfigurationError")


class AWSModeTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {
            "SOLARGUARD_MODE": "aws",
            "SOLARGUARD_S3_BUCKET": "solarguard-test-bucket",
            "SOLARGUARD_DYNAMODB_TABLE": "SolarGuardTestRecords",
            "SOLARGUARD_SNS_TOPIC_ARN": "arn:aws:sns:ap-south-1:000000000000:test",
        }, clear=True)
        env.start()
        self.addCleanup(env.stop)

        self.client, self.table = MagicMock(), MagicMock()
        for target, value in [("aws.get_client", self.client),
                              ("aws.get_table", self.table)]:
            patcher = patch(target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def test_s3_upload(self):
        path = self.folder / "a.csv"
        path.write_text("x")
        result = s3.upload_dataset(path)
        self.assertTrue(result["success"])
        self.assertTrue(result["key"].startswith("datasets/"))
        args, kwargs = self.client.upload_file.call_args
        self.assertEqual(args[2], result["key"])
        self.assertEqual(kwargs["ExtraArgs"], {
            "ServerSideEncryption": "AES256",
            "ContentType": "text/csv",
        })

    def test_s3_download(self):
        target = self.folder / "out.csv"
        self.assertTrue(s3.download_dataset("datasets/a.csv", target)["success"])
        self.client.download_file.assert_called_once()

    def test_s3_download_does_not_overwrite(self):
        target = self.folder / "out.csv"
        target.write_text("keep")
        self.assertFalse(s3.download_dataset("datasets/a.csv", target)["success"])
        self.client.download_file.assert_not_called()

    def test_s3_list(self):
        self.client.get_paginator.return_value.paginate.return_value = [
            {"Contents": [{"Key": "datasets/a.csv", "Size": 5,
                           "LastModified": datetime.now(timezone.utc)}]}, {}]
        result = s3.list_datasets()
        self.assertEqual([d["key"] for d in result["datasets"]], ["datasets/a.csv"])

    def test_s3_active_dataset_pointer(self):
        body = MagicMock()
        body.read.return_value = b'{"key":"datasets/readings.csv"}'
        self.client.get_object.return_value = {"Body": body}
        self.assertEqual(s3.get_active_dataset_key()["key"], "datasets/readings.csv")

        updated = s3.set_active_dataset_key("datasets/readings.csv")
        self.assertTrue(updated["success"])
        self.assertEqual(
            self.client.put_object.call_args.kwargs["Key"],
            s3.ACTIVE_DATASET_KEY,
        )
        cleared = s3.set_active_dataset_key(None)
        self.assertTrue(cleared["success"])
        self.assertEqual(
            self.client.put_object.call_args.kwargs["Body"],
            b'{"key": null}',
        )

    def test_s3_missing_active_pointer_is_demo_state(self):
        error = FakeAWSError()
        error.response["Error"]["Code"] = "NoSuchKey"
        self.client.get_object.side_effect = error
        result = s3.get_active_dataset_key()
        self.assertTrue(result["success"])
        self.assertIsNone(result["key"])

    def test_save_serialises_values(self):
        result = db.save_analysis_record({
            "record_id": "r1", "risk_score": None,
            "prediction_summary": {"slope": -1.5, "bad": float("nan")}})
        self.assertTrue(result["success"])
        item = self.table.put_item.call_args.kwargs["Item"]
        self.assertIsNone(item["risk_score"])
        self.assertEqual(item["risk_level"], "Unknown")
        self.assertEqual(item["prediction_summary"],
                         {"slope": Decimal("-1.5"), "bad": None})

    def test_get(self):
        self.table.get_item.return_value = {
            "Item": {"record_id": "r1", "risk_score": Decimal("72.5")}}
        self.assertEqual(db.get_analysis_record("r1")["record"]["risk_score"], 72.5)
        self.table.get_item.return_value = {}
        self.assertIsNone(db.get_analysis_record("none")["record"])

    def test_list_reads_all_pages_newest_first(self):
        self.table.scan.side_effect = [
            {"Items": [{"timestamp": "2026-12-20"}], "LastEvaluatedKey": {"k": 1}},
            {"Items": [{"timestamp": "2026-12-21"}]}]
        records = db.list_analysis_records(limit=1)["records"]
        self.assertEqual(records, [{"timestamp": "2026-12-21"}])
        self.assertEqual(self.table.scan.call_count, 2)

    def test_sns_publish(self):
        self.client.publish.return_value = {"MessageId": "abc"}
        result = sns.publish_alert(CONTENT)
        self.assertEqual((result["status"], result["message_id"]),
                         ("published", "abc"))
        self.assertEqual(self.client.publish.call_args.kwargs["Subject"],
                         "Alert line")

    def test_sns_without_message_id_is_not_success(self):
        self.client.publish.return_value = {}
        self.assertEqual(sns.publish_alert(CONTENT)["status"], "failed")

    def test_sns_missing_topic(self):
        os.environ.pop("SOLARGUARD_SNS_TOPIC_ARN")
        self.assertEqual(sns.publish_alert(CONTENT)["status"], "not_configured")

    def test_aws_exceptions(self):
        path = self.folder / "a.csv"
        path.write_text("x")
        error = FakeAWSError()
        self.client.upload_file.side_effect = error
        self.client.download_file.side_effect = error
        self.client.get_paginator.side_effect = error
        self.client.publish.side_effect = error
        self.table.put_item.side_effect = error
        self.table.get_item.side_effect = error
        self.table.scan.side_effect = error
        for result in [s3.upload_dataset(path),
                       s3.download_dataset("datasets/a.csv", self.folder / "b.csv"),
                       s3.list_datasets(), db.save_analysis_record({}),
                       db.get_analysis_record("1"), db.list_analysis_records(),
                       sns.publish_alert(CONTENT)]:
            self.assertEqual(result["error_code"], "AccessDenied")
            self.assertNotIn("secret", result["error"])


if __name__ == "__main__":
    unittest.main()
