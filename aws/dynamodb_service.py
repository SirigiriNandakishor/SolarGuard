"""Save and read analysis records in the existing DynamoDB table."""

import json
import math
import uuid
from decimal import Decimal

import aws
from backend.alert_manager import local_timestamp, safe_score
from backend.recommendations import normalise_risk_level


def _to_dynamodb(value):
    """Convert a value into types DynamoDB accepts."""
    if isinstance(value, dict):
        return {str(k): _to_dynamodb(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_to_dynamodb(v) for v in value]
    if value is None or isinstance(value, (bool, str, int, Decimal)):
        return value
    if isinstance(value, float):
        return Decimal(str(value)) if math.isfinite(value) else None
    if hasattr(value, "isoformat"):  # datetime and pandas Timestamp
        return value.isoformat()
    if hasattr(value, "item"):       # NumPy numbers
        return _to_dynamodb(value.item())
    raise TypeError(f"Unsupported value type: {type(value).__name__}")


def _from_dynamodb(value):
    """Convert DynamoDB Decimals back into int or float."""
    if isinstance(value, dict):
        return {k: _from_dynamodb(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_from_dynamodb(v) for v in value]
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    return value


def save_analysis_record(record):
    """Save a new analysis record. Existing records are never overwritten.

    Args:
        record (dict): may contain record_id, timestamp, risk_level,
            risk_score, prediction_summary, recommendation_summary and alert.

    Returns a result dict with 'record_id'.
    """
    record_id = None
    try:
        aws.require_aws_mode()
        record_id = str(record.get("record_id") or uuid.uuid4())
        item = {
            "record_id": record_id,
            "record_type": "analysis",
            "timestamp": record.get("timestamp") or local_timestamp(),
            "source_name": str(record.get("source_name") or ""),
            "risk_level": normalise_risk_level(record),
            "risk_score": safe_score(record.get("risk_score")),
            "prediction_summary": record.get("prediction_summary"),
            "recommendation_summary": record.get("recommendation_summary"),
        }
        if record.get("alert"):
            item["alert"] = record["alert"]
        aws.get_table().put_item(
            Item=_to_dynamodb(item),
            ConditionExpression="attribute_not_exists(record_id)")
        return aws.success(record_id=record_id)
    except Exception as error:
        return aws.failure(error, record_id=record_id)


def get_analysis_record(record_id):
    """Return a result dict with 'record' (None if it does not exist)."""
    try:
        aws.require_aws_mode()
        response = aws.get_table().get_item(Key={"record_id": str(record_id)})
        item = response.get("Item")
        return aws.success(record=_from_dynamodb(item) if item else None)
    except Exception as error:
        return aws.failure(error, record=None)


def list_analysis_records(limit=100):
    """Return the newest records in 'records'.

    This scans the whole table, which is fine only for a small project.
    """
    try:
        aws.require_aws_mode()
        table = aws.get_table()
        items, options = [], {}
        while True:
            page = table.scan(**options)
            items.extend(page.get("Items", []))
            if "LastEvaluatedKey" not in page:
                break
            options = {"ExclusiveStartKey": page["LastEvaluatedKey"]}
        items.sort(key=lambda i: str(i.get("timestamp", "")), reverse=True)
        return aws.success(records=_from_dynamodb(items[:max(0, limit)]))
    except Exception as error:
        return aws.failure(error, records=[])
