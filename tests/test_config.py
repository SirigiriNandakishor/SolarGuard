import os
import unittest
from unittest.mock import patch

from config import load_config


class FlaskConfigurationTests(unittest.TestCase):
    def test_local_mode_is_default_and_cookie_is_not_secure_for_http(self):
        with patch.dict(os.environ, {}, clear=True):
            settings = load_config()
        self.assertEqual(settings["SOLARGUARD_MODE"], "local")
        self.assertFalse(settings["AUTH_CONFIGURED"])
        self.assertFalse(settings["SESSION_COOKIE_SECURE"])
        self.assertTrue(settings["SESSION_COOKIE_HTTPONLY"])
        self.assertEqual(settings["SESSION_COOKIE_SAMESITE"], "Lax")
        self.assertGreaterEqual(len(settings["SECRET_KEY"]), 64)

    def test_aws_mode_requires_runtime_secrets_and_resources(self):
        with patch.dict(os.environ, {"SOLARGUARD_MODE": "aws"}, clear=True):
            with self.assertRaisesRegex(RuntimeError, "SECRET_KEY"):
                load_config()

    def test_aws_mode_accepts_explicit_environment_configuration(self):
        with patch.dict(os.environ, {
            "SOLARGUARD_MODE": "aws",
            "SECRET_KEY": "test-key-not-used-in-production-1234567890",
            "SOLARGUARD_AUTH_USERNAME": "operator",
            "SOLARGUARD_PASSWORD_HASH": "pbkdf2:sha256:example",
            "SOLARGUARD_S3_BUCKET": "solarguard-test-bucket",
            "SOLARGUARD_DYNAMODB_TABLE": "SolarGuardTestRecords",
        }, clear=True):
            settings = load_config()
        self.assertTrue(settings["AUTH_CONFIGURED"])
        self.assertFalse(settings["SESSION_COOKIE_SECURE"])

    def test_aws_mode_can_explicitly_enable_secure_session_cookies(self):
        with patch.dict(os.environ, {
            "SOLARGUARD_MODE": "aws",
            "SECRET_KEY": "test-key-not-used-in-production-1234567890",
            "SOLARGUARD_AUTH_USERNAME": "operator",
            "SOLARGUARD_PASSWORD_HASH": "pbkdf2:sha256:example",
            "SOLARGUARD_S3_BUCKET": "solarguard-test-bucket",
            "SOLARGUARD_DYNAMODB_TABLE": "SolarGuardTestRecords",
            "SOLARGUARD_COOKIE_SECURE": "true",
        }, clear=True):
            settings = load_config()
        self.assertTrue(settings["SESSION_COOKIE_SECURE"])

    def test_username_and_hash_must_be_configured_together(self):
        with patch.dict(os.environ, {
            "SOLARGUARD_AUTH_USERNAME": "operator",
        }, clear=True):
            with self.assertRaisesRegex(RuntimeError, "Set both"):
                load_config()


if __name__ == "__main__":
    unittest.main()
