"""Store CSV datasets in the existing, private S3 bucket."""

import json
import uuid
from datetime import datetime
from pathlib import Path

import aws
from werkzeug.utils import secure_filename

PREFIX = "datasets/"
ACTIVE_DATASET_KEY = f"{PREFIX}active.json"


def _is_dataset_key(key):
    if not isinstance(key, str) or not key.startswith(PREFIX):
        return False
    filename = key[len(PREFIX):]
    return (
        bool(filename)
        and "/" not in filename
        and "\\" not in filename
        and filename not in {".", ".."}
        and filename.lower().endswith(".csv")
    )


def upload_dataset(file_path, source_name=None):
    """Upload a local CSV file under a new, unique key.

    Returns a result dict with 'key' (None on failure). No ACL is set, so the
    bucket's private settings are left as they are.
    """
    try:
        config = aws.require_s3_config()
        path = Path(file_path)
        if not path.is_file() or path.suffix.lower() != ".csv":
            raise aws.ConfigurationError("Provide an existing .csv file.")
        filename = secure_filename(source_name or path.name)
        if not filename or Path(filename).suffix.lower() != ".csv":
            raise aws.ConfigurationError("Provide a safe .csv filename.")
        stamp = datetime.now().astimezone().strftime("%Y%m%dT%H%M%S%z")
        key = f"{PREFIX}{stamp}_{uuid.uuid4().hex[:8]}_{filename}"
        aws.get_client("s3").upload_file(
            str(path), config["bucket"], key,
            ExtraArgs={"ServerSideEncryption": "AES256",
                       "ContentType": "text/csv"},
        )
        return aws.success(key=key)
    except Exception as error:  # boto3 raises several unrelated error types
        return aws.failure(error, key=None)


def download_dataset(key, destination_path):
    """Download a stored dataset. An existing local file is not overwritten.

    Returns a result dict with 'path' (None on failure).
    """
    try:
        config = aws.require_s3_config()
        destination = Path(destination_path)
        if not _is_dataset_key(key):
            raise aws.ConfigurationError("The key must be datasets/...csv")
        if destination.exists():
            raise aws.ConfigurationError("The destination file already exists.")
        destination.parent.mkdir(parents=True, exist_ok=True)
        aws.get_client("s3").download_file(config["bucket"], key,
                                           str(destination))
        return aws.success(path=str(destination))
    except Exception as error:
        return aws.failure(error, path=None)


def list_datasets():
    """Return a result dict with 'datasets': key, size and last_modified."""
    try:
        config = aws.require_s3_config()
        paginator = aws.get_client("s3").get_paginator("list_objects_v2")
        datasets = []
        for page in paginator.paginate(Bucket=config["bucket"], Prefix=PREFIX):
            for item in page.get("Contents", []):
                if _is_dataset_key(item["Key"]):
                    modified = item["LastModified"].astimezone()
                    datasets.append({"key": item["Key"], "size": item["Size"],
                                     "last_modified": modified.isoformat()})
        return aws.success(datasets=datasets)
    except Exception as error:
        return aws.failure(error, datasets=[])


def get_active_dataset_key():
    """Read the active dataset pointer, returning None when none is selected."""
    try:
        config = aws.require_s3_config()
        try:
            response = aws.get_client("s3").get_object(
                Bucket=config["bucket"], Key=ACTIVE_DATASET_KEY
            )
        except Exception as error:
            response_data = getattr(error, "response", None) or {}
            code = response_data.get("Error", {}).get("Code")
            status = response_data.get("ResponseMetadata", {}).get("HTTPStatusCode")
            if code in {"NoSuchKey", "NotFound", "404"} or status == 404:
                return aws.success(key=None)
            raise
        manifest = json.loads(response["Body"].read().decode("utf-8"))
        key = manifest.get("key") if isinstance(manifest, dict) else None
        if key is not None and not _is_dataset_key(key):
            raise aws.ConfigurationError("The active dataset manifest is invalid.")
        return aws.success(key=key)
    except Exception as error:
        return aws.failure(error, key=None)


def set_active_dataset_key(key):
    """Select a validated dataset key, or clear the active selection."""
    try:
        config = aws.require_s3_config()
        if key is not None and not _is_dataset_key(key):
            raise aws.ConfigurationError("The active key must be datasets/...csv.")
        aws.get_client("s3").put_object(
            Bucket=config["bucket"],
            Key=ACTIVE_DATASET_KEY,
            Body=json.dumps({"key": key}).encode("utf-8"),
            ContentType="application/json",
            ServerSideEncryption="AES256",
        )
        return aws.success(key=key)
    except Exception as error:
        return aws.failure(error, key=None)
