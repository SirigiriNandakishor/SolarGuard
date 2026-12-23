"""CSV loading, validation, cleaning and summaries for SolarGuard."""

import csv
import logging
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

REQUIRED_COLUMNS = ["timestamp", "temperature", "voltage", "current", "power"]
OPTIONAL_COLUMNS = ["irradiance"]
NUMERIC_COLUMNS = ["temperature", "voltage", "current", "power", "irradiance"]

# Year-first formats only, so day and month can never be confused.
TIMESTAMP_FORMATS = [
    "%Y-%m-%d %H:%M",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%dT%H:%M",
    "%Y-%m-%dT%H:%M:%S",
]

MIN_YEAR = 1970
MAX_YEAR = 2100

ABSOLUTE_ZERO_C = -273.15
MAX_ROWS_IN_MESSAGE = 10

logger = logging.getLogger(__name__)


def load_csv(file_path):
    """Read a CSV file into a DataFrame, keeping every value as text.

    Raises FileNotFoundError if the file does not exist, OSError if it
    cannot be opened, and ValueError if it is not a usable CSV file.
    """
    path = Path(file_path)

    if not path.exists():
        raise FileNotFoundError(f"File not found: {path.name}")
    if not path.is_file():
        raise ValueError(f"Not a file: {path.name}")
    if path.suffix.lower() != ".csv":
        raise ValueError("Incorrect file format: please provide a .csv file.")

    try:
        _check_csv_structure(path)
        dataframe = pd.read_csv(path, dtype=str, encoding="utf-8-sig",
                                skipinitialspace=True)
    except UnicodeDecodeError as error:
        raise ValueError("The file is not readable UTF-8 text.") from error
    except (csv.Error, pd.errors.ParserError) as error:
        raise ValueError(f"The CSV file is malformed: {error}") from error
    except PermissionError as error:
        raise OSError(f"Permission denied: {path.name}") from error

    dataframe.columns = [name.strip().lower() for name in dataframe.columns]
    return dataframe


def _check_csv_structure(path):
    """Reject problems that pandas would otherwise hide or silently change."""
    with path.open(newline="", encoding="utf-8-sig") as file:
        reader = csv.reader(file, skipinitialspace=True, strict=True)
        header = None
        for row in reader:
            if not any(cell.strip() for cell in row):
                continue
            if any("\0" in cell for cell in row):
                raise ValueError("The file contains binary data, not CSV text.")
            if header is None:
                header = [cell.strip().lower() for cell in row]
                if len(header) != len(set(header)):
                    raise ValueError("The CSV header has duplicate column names.")
            elif len(row) > len(header):
                raise ValueError(
                    f"Line {reader.line_num} has more values than the header."
                )

    if header is None:
        raise ValueError("The CSV file is empty.")


def _parse_one_timestamp(text):
    """Return a datetime for one value, or NaT if it is not acceptable."""
    for date_format in TIMESTAMP_FORMATS:
        try:
            parsed = datetime.strptime(text, date_format)
        except ValueError:
            continue
        # A year outside this range is almost certainly a typing mistake.
        if MIN_YEAR <= parsed.year <= MAX_YEAR:
            return parsed

    # Also accept ISO-8601 timestamps with an explicit UTC offset or Z suffix.
    iso_text = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        parsed = datetime.fromisoformat(iso_text)
    except ValueError:
        return pd.NaT
    if MIN_YEAR <= parsed.year <= MAX_YEAR:
        return parsed.replace(tzinfo=None)
    return pd.NaT


def _parse_timestamps(series):
    """Return datetimes, with NaT wherever a value cannot be parsed."""
    if pd.api.types.is_datetime64_any_dtype(series):
        return series

    text = series.fillna("").astype(str).str.strip()
    return pd.to_datetime(text.map(_parse_one_timestamp))


def _parse_numbers(series):
    """Return floats, with NaN wherever a value is not a number."""
    text = series.fillna("").astype(str).str.strip()
    return pd.to_numeric(text, errors="coerce").astype(float)


def _is_blank(series):
    """Return True for each value that is missing or only spaces."""
    return series.isna() | series.astype(str).str.strip().eq("")


def _describe_rows(mask):
    """Turn a True/False mask into text such as 'data row(s) 2, 5'."""
    rows = (np.flatnonzero(mask.to_numpy()) + 1).tolist()
    text = ", ".join(str(row) for row in rows[:MAX_ROWS_IN_MESSAGE])
    if len(rows) > MAX_ROWS_IN_MESSAGE:
        text += f" and {len(rows) - MAX_ROWS_IN_MESSAGE} more"
    return f"data row(s) {text}"


def validate_dataset(dataframe):
    """Check a dataset without changing it.

    Returns a dictionary with two lists: 'errors' and 'warnings'.
    Row numbers count data rows from 1 (the header is not counted).
    Column names must already be lowercase, as returned by load_csv.
    """
    errors = []
    warnings = []

    missing_columns = [c for c in REQUIRED_COLUMNS if c not in dataframe.columns]
    if missing_columns:
        errors.append(f"Missing required columns: {', '.join(missing_columns)}")
    if dataframe.empty:
        errors.append("The dataset has no records.")
        return {"errors": errors, "warnings": warnings}
    if "irradiance" not in dataframe.columns:
        warnings.append("Optional column 'irradiance' is not present.")

    for column in REQUIRED_COLUMNS + OPTIONAL_COLUMNS:
        if column not in dataframe.columns:
            continue
        blank = _is_blank(dataframe[column])
        if blank.any():
            message = f"Missing values in '{column}' at {_describe_rows(blank)}."
            if column in OPTIONAL_COLUMNS:
                warnings.append(message)
            else:
                errors.append(message)

    if "timestamp" in dataframe.columns:
        blank = _is_blank(dataframe["timestamp"])
        timestamps = _parse_timestamps(dataframe["timestamp"])
        invalid = timestamps.isna() & ~blank
        if invalid.any():
            errors.append(
                f"Invalid timestamps at {_describe_rows(invalid)}. "
                f"Use YYYY-MM-DD HH:MM, years {MIN_YEAR}-{MAX_YEAR}."
            )
        duplicated = timestamps.notna() & timestamps.duplicated(keep=False)
        if duplicated.any():
            errors.append(f"Duplicate timestamps at {_describe_rows(duplicated)}.")

    for column in NUMERIC_COLUMNS:
        if column not in dataframe.columns:
            continue
        numbers = _parse_numbers(dataframe[column])
        invalid = ~np.isfinite(numbers) & ~_is_blank(dataframe[column])
        if invalid.any():
            errors.append(
                f"Invalid or non-finite numbers in '{column}' "
                f"at {_describe_rows(invalid)}."
            )

        finite = numbers.where(np.isfinite(numbers))
        if column == "temperature":
            impossible = finite < ABSOLUTE_ZERO_C
            if impossible.any():
                errors.append(
                    f"Temperature below absolute zero at {_describe_rows(impossible)}."
                )
        else:
            negative = finite < 0
            if negative.any():
                warnings.append(
                    f"Negative values in '{column}' at {_describe_rows(negative)}."
                )

    return {"errors": errors, "warnings": warnings}


def clean_dataset(dataframe):
    """Return a typed copy of the data.

    No rows are removed and no values are filled in. Anything that cannot be
    converted becomes NaN (numbers) or NaT (timestamps). The input DataFrame
    is left unchanged, so the original text is still available.
    """
    cleaned = dataframe.copy()

    if "timestamp" in cleaned.columns:
        cleaned["timestamp"] = _parse_timestamps(cleaned["timestamp"])

    for column in NUMERIC_COLUMNS:
        if column in cleaned.columns:
            numbers = _parse_numbers(cleaned[column])
            cleaned[column] = numbers.where(np.isfinite(numbers))

    return cleaned


def generate_summary(dataframe):
    """Calculate summary statistics, ignoring missing or invalid values.

    A statistic is None if its column has no usable values. Average irradiance
    is included only when irradiance data is available.
    """
    data = clean_dataset(dataframe)

    def calculate(column, operation):
        if column not in data.columns or data[column].dropna().empty:
            return None
        return round(float(getattr(data[column], operation)()), 2)

    summary = {
        "total_records": len(data),
        "average_temperature": calculate("temperature", "mean"),
        "average_voltage": calculate("voltage", "mean"),
        "average_current": calculate("current", "mean"),
        "average_power": calculate("power", "mean"),
        "maximum_power": calculate("power", "max"),
        "minimum_power": calculate("power", "min"),
    }

    average_irradiance = calculate("irradiance", "mean")
    if average_irradiance is not None:
        summary["average_irradiance"] = average_irradiance

    return summary


def process_dataset(file_path):
    """Load, validate and summarise a CSV file. Never raises for bad input.

    The summary is left empty when there are errors, so that statistics from
    bad data are not mistaken for reliable results.
    """
    result = {
        "is_valid": False,
        "errors": [],
        "warnings": [],
        "record_count": 0,
        "columns": [],
        "summary": {},
    }

    try:
        dataframe = load_csv(file_path)
        result["record_count"] = len(dataframe)
        result["columns"] = list(dataframe.columns)

        report = validate_dataset(dataframe)
        result["errors"] = report["errors"]
        result["warnings"] = report["warnings"]

        if not result["errors"]:
            result["summary"] = generate_summary(clean_dataset(dataframe))
            result["is_valid"] = True
    except (OSError, ValueError) as error:
        result["errors"].append(str(error))
    except Exception:
        # Log the details for developers, but show users a simple message.
        logger.exception("Unexpected error while processing a dataset")
        result["errors"].append("An unexpected error occurred while processing.")

    return result
