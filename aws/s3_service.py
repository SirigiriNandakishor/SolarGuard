"""Store CSV datasets in the existing, private S3 bucket."""

import uuid
from datetime import datetime
from pathlib import Path

import aws

PREFIX = "datasets/"


def _is_dataset_key(key):
    return (isinstance(key, str) and key.startswith(PREFIX)
            and key.lower().endswith(".csv"))


def upload_dataset(file_path):
    """Upload a local CSV file under a new, unique key.

    Returns a result dict with 'key' (None on failure). No ACL is set, so the
    bucket's private settings are left as they are.
    """
    try:
        config = aws.require_aws_mode()
        path = Path(file_path)
        if not path.is_file() or path.suffix.lower() != ".csv":
            raise aws.ConfigurationError("Provide an existing .csv file.")
        stamp = datetime.now().astimezone().strftime("%Y%m%dT%H%M%S%z")
        key = f"{PREFIX}{stamp}_{uuid.uuid4().hex[:8]}_{path.name}"
        aws.get_client("s3").upload_file(str(path), config["bucket"], key)
        return aws.success(key=key)
    except Exception as error:  # boto3 raises several unrelated error types
        return aws.failure(error, key=None)


def download_dataset(key, destination_path):
    """Download a stored dataset. An existing local file is not overwritten.

    Returns a result dict with 'path' (None on failure).
    """
    try:
        config = aws.require_aws_mode()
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
        config = aws.require_aws_mode()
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
