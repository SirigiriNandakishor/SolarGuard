"""Shared AWS configuration and error handling.

boto3 is imported only when a real client is needed, so local mode works
without boto3 or AWS credentials.
"""

import logging
import os

DEFAULT_REGION = "ap-south-1"
DEFAULT_BUCKET = ""
DEFAULT_TABLE = ""

logger = logging.getLogger(__name__)


class ConfigurationError(Exception):
    """Raised when AWS is turned off or not configured."""


def get_config():
    """Read settings from environment variables each time it is called."""
    return {
        "mode": os.getenv("SOLARGUARD_MODE", "local").strip().lower(),
        "region": os.getenv("AWS_REGION", DEFAULT_REGION).strip() or DEFAULT_REGION,
        "bucket": os.getenv("SOLARGUARD_S3_BUCKET", DEFAULT_BUCKET),
        "table": os.getenv("SOLARGUARD_DYNAMODB_TABLE", DEFAULT_TABLE),
        "topic_arn": os.getenv("SOLARGUARD_SNS_TOPIC_ARN", ""),
    }


def require_aws_mode():
    """Return the settings, or raise if the application is not in AWS mode."""
    config = get_config()
    if config["mode"] != "aws":
        raise ConfigurationError(
            "AWS is disabled. Set SOLARGUARD_MODE=aws to enable it.")
    return config


def _boto3():
    try:
        import boto3
    except ImportError as error:
        raise ConfigurationError("boto3 is not installed.") from error
    return boto3


def get_client(service):
    """Create a client using boto3's standard credential chain."""
    return _boto3().client(service, region_name=require_aws_mode()["region"])


def get_table():
    """Return the existing DynamoDB table object."""
    config = require_aws_mode()
    if not config["table"]:
        raise ConfigurationError("SOLARGUARD_DYNAMODB_TABLE is not set.")
    resource = _boto3().resource("dynamodb", region_name=config["region"])
    return resource.Table(config["table"])


def require_s3_config():
    """Return AWS settings after requiring a configured S3 bucket."""
    config = require_aws_mode()
    if not config["bucket"]:
        raise ConfigurationError("SOLARGUARD_S3_BUCKET is not set.")
    return config


def success(**data):
    """Build a successful result."""
    return {"success": True, "error": None, "error_code": None, **data}


def failure(error, **data):
    """Build a failed result without exposing sensitive error details."""
    if isinstance(error, ConfigurationError):
        code, message = "ConfigurationError", str(error)
    else:
        response = getattr(error, "response", None) or {}
        code = response.get("Error", {}).get("Code") or type(error).__name__
        message = f"AWS operation failed ({code})."
        logger.warning(message)
    return {"success": False, "error": message, "error_code": code, **data}
