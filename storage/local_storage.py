"""Local-only storage helpers for uploaded CSVs and application settings."""

import json
import os
import tempfile
import uuid
from datetime import date, datetime
from pathlib import Path

import aws
from aws import s3_service
from backend.data_processor import process_dataset
from werkzeug.utils import secure_filename

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEMO_DATASET_PATH = PROJECT_ROOT / "data" / "sample_data.csv"
UPLOAD_PATH = PROJECT_ROOT / "data" / "active_upload.csv"
UPLOAD_METADATA_PATH = PROJECT_ROOT / "data" / "active_upload.json"
SETTINGS_PATH = Path(__file__).resolve().parent / "settings.json"
TASKS_PATH = Path(__file__).resolve().parent / "maintenance_tasks.json"

SETTING_IDS = {
    "cfg-app-name", "cfg-tz", "cfg-datefmt", "cfg-refresh", "cfg-theme",
    "cfg-plant", "cfg-cap", "cfg-temp", "cfg-volt", "cfg-curr", "cfg-dev",
    "cfg-horizon", "cfg-sens", "cfg-hist", "cfg-pred-notif", "cfg-email",
    "cfg-storage-mode", "cfg-db-mode",
}


class TaskValidationError(ValueError):
    """Raised when a locally submitted maintenance task is incomplete."""


def active_dataset() -> tuple[Path, str, bool]:
    """Return (path, display name, is_demo) for the current local dataset."""
    if aws.get_config()["mode"] == "aws":
        pointer = s3_service.get_active_dataset_key()
        if not pointer["success"]:
            raise RuntimeError(pointer["error"])
        key = pointer["key"]
        if not key:
            return DEMO_DATASET_PATH, DEMO_DATASET_PATH.name, True

        metadata = {}
        if UPLOAD_METADATA_PATH.is_file():
            metadata = json.loads(
                UPLOAD_METADATA_PATH.read_text(encoding="utf-8")
            )
        if metadata.get("s3_key") == key and UPLOAD_PATH.is_file():
            return UPLOAD_PATH, metadata.get("source_name", _source_from_key(key)), False

        UPLOAD_PATH.parent.mkdir(parents=True, exist_ok=True)
        temporary_path = None
        try:
            with tempfile.NamedTemporaryFile(
                    mode="wb", suffix=".csv", dir=UPLOAD_PATH.parent,
                    delete=False) as temporary:
                temporary_path = Path(temporary.name)
            temporary_path.unlink()
            downloaded = s3_service.download_dataset(key, temporary_path)
            if not downloaded["success"]:
                raise RuntimeError(downloaded["error"])
            validation = process_dataset(temporary_path)
            if not validation["is_valid"]:
                raise RuntimeError(
                    "The selected S3 dataset did not pass CSV validation."
                )
            os.replace(temporary_path, UPLOAD_PATH)
            temporary_path = None
            source_name = _source_from_key(key)
            _write_json_atomically(
                UPLOAD_METADATA_PATH,
                {"source_name": source_name, "s3_key": key},
            )
            return UPLOAD_PATH, source_name, False
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)

    if UPLOAD_PATH.is_file():
        name = "Uploaded CSV"
        if UPLOAD_METADATA_PATH.is_file():
            metadata = json.loads(UPLOAD_METADATA_PATH.read_text(encoding="utf-8"))
            name = metadata.get("source_name", name)
        return UPLOAD_PATH, name, False
    return DEMO_DATASET_PATH, DEMO_DATASET_PATH.name, True


def save_uploaded_dataset(upload, source_name: str) -> dict:
    """Validate and atomically replace the active local CSV dataset."""
    safe_name = secure_filename(source_name or "")
    if not safe_name or Path(safe_name).suffix.lower() != ".csv":
        raise ValueError("Please choose a CSV file.")

    UPLOAD_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
                mode="wb", suffix=".csv", dir=UPLOAD_PATH.parent,
                delete=False) as temporary:
            temporary_path = Path(temporary.name)
            upload.save(temporary)

        validation = process_dataset(temporary_path)
        if not validation["is_valid"]:
            details = " ".join(validation["errors"])
            raise ValueError(details or "The CSV did not pass validation.")

        s3_key = None
        if aws.get_config()["mode"] == "aws":
            uploaded = s3_service.upload_dataset(temporary_path, safe_name)
            if not uploaded["success"]:
                raise RuntimeError(uploaded["error"])
            s3_key = uploaded["key"]
            selected = s3_service.set_active_dataset_key(s3_key)
            if not selected["success"]:
                raise RuntimeError(selected["error"])

        os.replace(temporary_path, UPLOAD_PATH)
        temporary_path = None
        _write_json_atomically(
            UPLOAD_METADATA_PATH,
            {"source_name": safe_name, **({"s3_key": s3_key} if s3_key else {})},
        )
        validation["storage_backend"] = "s3" if s3_key else "local"
        validation["s3_key"] = s3_key
        return validation
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def reset_active_dataset() -> None:
    """Remove the uploaded dataset so the built-in sample is active again."""
    if aws.get_config()["mode"] == "aws":
        selected = s3_service.set_active_dataset_key(None)
        if not selected["success"]:
            raise RuntimeError(selected["error"])
    UPLOAD_PATH.unlink(missing_ok=True)
    UPLOAD_METADATA_PATH.unlink(missing_ok=True)


def _source_from_key(key: str) -> str:
    """Extract the sanitized original CSV filename from an S3 dataset key."""
    filename = key.removeprefix(s3_service.PREFIX)
    parts = filename.split("_", 2)
    return parts[2] if len(parts) == 3 else filename


def load_settings() -> dict:
    """Read saved UI settings, returning an empty mapping before first save."""
    if not SETTINGS_PATH.is_file():
        return {}
    settings = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
    if not isinstance(settings, dict):
        raise ValueError("Saved settings file must contain a JSON object.")
    return {key: value for key, value in settings.items() if key in SETTING_IDS}


def save_settings(settings: dict) -> dict:
    """Persist only known settings fields as bounded text values."""
    if not isinstance(settings, dict):
        raise ValueError("Settings must be sent as a JSON object.")

    cleaned = {}
    for key, value in settings.items():
        if key not in SETTING_IDS:
            continue
        if not isinstance(value, (str, int, float, bool)):
            raise ValueError(f"Invalid value for {key}.")
        text = str(value)
        if len(text) > 200:
            raise ValueError(f"Value for {key} is too long.")
        cleaned[key] = text

    _write_json_atomically(SETTINGS_PATH, cleaned)
    return cleaned


def reset_settings() -> None:
    """Remove persisted preferences and restore template defaults."""
    SETTINGS_PATH.unlink(missing_ok=True)


def load_maintenance_tasks() -> list[dict]:
    """Read maintenance tasks saved on this computer."""
    if not TASKS_PATH.is_file():
        return []
    tasks = json.loads(TASKS_PATH.read_text(encoding="utf-8"))
    if not isinstance(tasks, list) or any(not isinstance(task, dict) for task in tasks):
        raise ValueError("Saved maintenance tasks must contain a JSON list.")
    return tasks


def create_maintenance_task(payload: dict) -> dict:
    """Validate and persist one schedule, assignment, or task log entry."""
    if not isinstance(payload, dict):
        raise TaskValidationError("Task details must be sent as a JSON object.")

    action = payload.get("action")
    if not isinstance(action, str) or action not in {"schedule", "assign", "log"}:
        raise TaskValidationError("Choose Schedule, Assign Tech, or Log Task.")

    title = _task_text(payload, "title", "Task description", 200)
    scheduled_date = _task_text(
        payload, "scheduled_date", "Scheduled date", 10,
        required=action == "schedule",
    )
    technician = _task_text(
        payload, "technician", "Technician", 120,
        required=action == "assign",
    )
    notes = _task_text(
        payload, "notes", "Task notes", 1000,
        required=action == "log",
    )

    if scheduled_date:
        try:
            if date.fromisoformat(scheduled_date).isoformat() != scheduled_date:
                raise ValueError
        except ValueError as error:
            raise TaskValidationError(
                "Enter a valid scheduled date in YYYY-MM-DD format."
            ) from error

    task = {
        "task_id": uuid.uuid4().hex,
        "action": action,
        "title": title,
        "scheduled_date": scheduled_date,
        "technician": technician,
        "notes": notes,
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    tasks = load_maintenance_tasks()
    tasks.append(task)
    _write_json_atomically(TASKS_PATH, tasks)
    return task


def _task_text(payload, field, label, maximum, required=False):
    """Return bounded task text, rejecting missing or non-text values."""
    value = payload.get(field, "")
    if not isinstance(value, str):
        raise TaskValidationError(f"{label} must be text.")
    value = value.strip()
    if required and not value:
        verb = "are" if label.endswith("notes") else "is"
        raise TaskValidationError(f"{label} {verb} required.")
    if len(value) > maximum:
        raise TaskValidationError(f"{label} must be {maximum} characters or fewer.")
    return value


def _write_json_atomically(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=path.parent,
                delete=False) as temporary:
            temporary_path = Path(temporary.name)
            json.dump(value, temporary, ensure_ascii=False, indent=2)
            temporary.write("\n")
        os.replace(temporary_path, path)
        temporary_path = None
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)