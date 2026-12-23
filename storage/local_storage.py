"""Local-only storage helpers for uploaded CSVs and application settings."""

import json
import os
import tempfile
from pathlib import Path

from backend.data_processor import process_dataset

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEMO_DATASET_PATH = PROJECT_ROOT / "data" / "sample_data.csv"
UPLOAD_PATH = PROJECT_ROOT / "data" / "active_upload.csv"
UPLOAD_METADATA_PATH = PROJECT_ROOT / "data" / "active_upload.json"
SETTINGS_PATH = Path(__file__).resolve().parent / "settings.json"

SETTING_IDS = {
    "cfg-app-name", "cfg-tz", "cfg-datefmt", "cfg-refresh", "cfg-theme",
    "cfg-plant", "cfg-cap", "cfg-temp", "cfg-volt", "cfg-curr", "cfg-dev",
    "cfg-horizon", "cfg-sens", "cfg-hist", "cfg-pred-notif", "cfg-email",
    "cfg-storage-mode", "cfg-db-mode",
}


def active_dataset() -> tuple[Path, str, bool]:
    """Return (path, display name, is_demo) for the current local dataset."""
    if UPLOAD_PATH.is_file():
        name = "Uploaded CSV"
        if UPLOAD_METADATA_PATH.is_file():
            metadata = json.loads(UPLOAD_METADATA_PATH.read_text(encoding="utf-8"))
            name = metadata.get("source_name", name)
        return UPLOAD_PATH, name, False
    return DEMO_DATASET_PATH, DEMO_DATASET_PATH.name, True


def save_uploaded_dataset(upload, source_name: str) -> dict:
    """Validate and atomically replace the active local CSV dataset."""
    if not source_name or Path(source_name).suffix.lower() != ".csv":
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

        os.replace(temporary_path, UPLOAD_PATH)
        temporary_path = None
        _write_json_atomically(
            UPLOAD_METADATA_PATH, {"source_name": Path(source_name).name}
        )
        return validation
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def reset_active_dataset() -> None:
    """Remove the uploaded dataset so the built-in sample is active again."""
    UPLOAD_PATH.unlink(missing_ok=True)
    UPLOAD_METADATA_PATH.unlink(missing_ok=True)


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


def _write_json_atomically(path: Path, value: dict) -> None:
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