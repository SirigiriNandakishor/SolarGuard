"""SolarGuard prediction engine.

Method in short:
1. Clean the readings (invalid values become missing).
2. Keep daytime readings only, so night-time zeros do not distort results.
3. Reduce them to one average per day.
4. Fit a Theil-Sen trend (the median of the slopes between every pair of days),
   which is not easily thrown off by one unusual day.
5. Extend that trend to make a simple estimate.

This is a baseline estimate, not a validated forecasting model. It does not
know about future weather, and its accuracy has not been measured.

Power is reported in the same unit as the input "power" column.
"""

import numpy as np
import pandas as pd

METHOD_NAME = "Explainable trend-based estimation"
SUPPORTED_HORIZONS = (7, 14, 30)
REQUIRED_COLUMNS = ("timestamp", "temperature", "voltage", "current", "power")
NUMERIC_COLUMNS = ("temperature", "voltage", "current", "power", "irradiance")

# --- Data sufficiency rules ---
MIN_DAYS_FOR_TREND = 5
MIN_DAYS_FOR_FORECAST = 7
MAX_HORIZON_TO_HISTORY_RATIO = 2  # e.g. 30 days ahead needs 15+ days of history
MAX_TREND_WINDOW_DAYS = 90        # older data is ignored for the trend
RECENT_WINDOW_DAYS = 7
MIN_DAYS_PER_PERIOD = 3           # needed on each side of a recent/earlier comparison

# --- Daytime selection ---
MIN_IRRADIANCE = 50.0             # W/m^2
MIN_IRRADIANCE_COVERAGE = 0.8     # share of rows that must have irradiance
DAY_START_HOUR, DAY_END_HOUR = 7, 17  # used only without irradiance (local time)

# --- Trend rules ---
TREND_THRESHOLD_PERCENT_PER_WEEK = 2.0
MIN_DIRECTION_AGREEMENT = 0.65

# --- Indicator thresholds (project rules of thumb, not engineering standards) ---
TEMPERATURE_SHIFT_C = 5.0
VOLTAGE_SHIFT_PERCENT = 5.0
CURRENT_SHIFT_PERCENT = 10.0
ZERO_OUTPUT_SHARE = 0.10


def _number(value, digits=3):
    """Convert to a rounded plain float, or None (keeps output JSON-safe)."""
    if value is None or not np.isfinite(value):
        return None
    return round(float(value), digits)


def _percent_change(new, old):
    """Percentage change from old to new, or None if it cannot be calculated."""
    if new is None or old is None or pd.isna(new) or pd.isna(old) or abs(old) < 1e-9:
        return None
    return _number((new - old) / abs(old) * 100)


def _parse_time(value):
    """Parse one timestamp, keeping local clock time. Returns NaT if invalid."""
    # Plain numbers would silently be read as dates in 1970, so reject them.
    if isinstance(value, (bool, int, float, np.number)):
        return pd.NaT
    try:
        stamp = pd.Timestamp(value)
    except (ValueError, TypeError, OverflowError):
        return pd.NaT
    if pd.isna(stamp):
        return pd.NaT
    return stamp.tz_localize(None) if stamp.tzinfo else stamp


def _clean(dataframe):
    """Return (clean copy sorted by time, list of warnings)."""
    if not isinstance(dataframe, pd.DataFrame):
        raise TypeError("dataframe must be a pandas DataFrame")

    warnings = []
    if dataframe.empty:
        warnings.append("The dataset is empty.")
    missing = [c for c in REQUIRED_COLUMNS if c not in dataframe.columns]
    if missing:
        warnings.append("Missing required columns: " + ", ".join(missing) + ".")

    clean = pd.DataFrame(index=range(len(dataframe)))
    if "timestamp" in dataframe.columns:
        times = [_parse_time(v) for v in dataframe["timestamp"]]
    else:
        times = [pd.NaT] * len(dataframe)
    clean["timestamp"] = pd.to_datetime(pd.Series(times, dtype="object"))

    for column in NUMERIC_COLUMNS:
        if column not in dataframe.columns:
            clean[column] = np.nan
            continue
        original = dataframe[column].reset_index(drop=True)
        values = pd.to_numeric(original, errors="coerce").astype(float)
        values = values.replace([np.inf, -np.inf], np.nan)
        if column == "temperature":
            values = values.where(values.between(-40, 100))
        else:
            values = values.where(values >= 0)
        invalid = int((values.isna() & original.notna()).sum())
        blank = int(original.isna().sum())
        if invalid:
            warnings.append(f"{invalid} invalid value(s) ignored in '{column}'.")
        if blank:
            warnings.append(f"{blank} missing value(s) in '{column}'.")
        clean[column] = values

    bad_times = int(clean["timestamp"].isna().sum())
    if bad_times:
        warnings.append(f"{bad_times} row(s) dropped: missing or invalid timestamp.")
    clean = clean.dropna(subset=["timestamp"])

    duplicates = int(clean["timestamp"].duplicated().sum())
    if duplicates:
        warnings.append(f"{duplicates} duplicate timestamp(s) averaged.")
    # Also sorts the rows by time.
    clean = clean.groupby("timestamp", as_index=False).mean()
    return clean, warnings


def _daytime(clean):
    """Keep daytime rows. Returns (rows, basis used, warnings)."""
    if clean.empty:
        return clean, "none", []

    coverage = clean["irradiance"].notna().mean()
    if coverage >= MIN_IRRADIANCE_COVERAGE:
        return clean[clean["irradiance"] >= MIN_IRRADIANCE], "irradiance", []

    warnings = ["Irradiance is missing or incomplete, so weather effects cannot "
                "be separated from panel performance."]
    readings_per_day = clean.groupby(clean["timestamp"].dt.date).size().median()
    if readings_per_day <= 2:
        # Daily summary data: the hour of the day carries no meaning.
        return clean, "all readings", warnings

    warnings.append(f"Daytime assumed to be {DAY_START_HOUR:02d}:00 to "
                    f"{DAY_END_HOUR:02d}:00 local time.")
    hours = clean["timestamp"].dt.hour
    selected = clean[(hours >= DAY_START_HOUR) & (hours < DAY_END_HOUR)]
    return selected, "fixed daytime hours", warnings


def _daily_table(rows):
    """One row per day with average values. Sparse (partial) days are dropped."""
    if rows.empty:
        return pd.DataFrame(), []

    rows = rows.copy()
    rows["date"] = rows["timestamp"].dt.normalize()
    # Output per unit of sunlight: helps separate cloudy days from panel issues.
    has_sun = rows["irradiance"] >= MIN_IRRADIANCE
    rows["power_ratio"] = (rows["power"] / rows["irradiance"]).where(has_sun)
    rows["current_ratio"] = (rows["current"] / rows["irradiance"]).where(has_sun)
    rows["zero_power"] = (rows["power"] == 0).astype(float).where(rows["power"].notna())

    grouped = rows.groupby("date")
    daily = grouped[["power", "temperature", "voltage", "current",
                     "power_ratio", "current_ratio", "zero_power"]].mean()
    counts = grouped["power"].count()
    enough = counts >= max(1, 0.5 * counts[counts > 0].median()) if (counts > 0).any() else counts > 0

    warnings = []
    dropped = int((~enough).sum())
    if dropped:
        warnings.append(f"{dropped} day(s) with too few power readings were excluded.")
    return daily[enough], warnings


def _theil_sen(series):
    """Robust trend of a date-indexed series.

    Returns (slope per day, fitted value on the last date, direction agreement),
    or None if there are fewer than MIN_DAYS_FOR_TREND values.
    """
    series = series.dropna()
    if len(series) < MIN_DAYS_FOR_TREND:
        return None
    # Real day offsets, so gaps and irregular timestamps are handled correctly.
    x = np.array((series.index - series.index[0]).days, dtype=float)
    y = series.to_numpy(dtype=float)
    i, j = np.triu_indices(len(x), k=1)
    slopes = (y[j] - y[i]) / (x[j] - x[i])
    slope = float(np.median(slopes))
    fitted_last = float(np.median(y - slope * x) + slope * x[-1])
    agreement = float(np.mean(np.sign(slopes) == np.sign(slope)))
    return slope, fitted_last, agreement


def _weekly_percent(fit, series):
    """Express a fitted slope as percent of the typical level per week."""
    if fit is None:
        return None
    level = float(series.dropna().median())
    if level <= 1e-9:
        level = float(series.dropna().mean())
    if level <= 1e-9:
        return None
    return fit[0] * 7 / level * 100


def _classify(fit, weekly_percent):
    """Return 'increasing', 'stable', 'declining' or 'unknown'."""
    if fit is None:
        return "unknown"
    if weekly_percent is None:
        return "stable"  # every day is zero
    if abs(weekly_percent) < TREND_THRESHOLD_PERCENT_PER_WEEK:
        return "stable"
    if fit[2] < MIN_DIRECTION_AGREEMENT:
        return "stable"  # too noisy to claim a direction
    return "increasing" if weekly_percent > 0 else "declining"


def _split(daily):
    """Split daily data into (earlier days, last RECENT_WINDOW_DAYS days)."""
    cutoff = daily.index.max() - pd.Timedelta(days=RECENT_WINDOW_DAYS)
    return daily[daily.index <= cutoff], daily[daily.index > cutoff]


def _compare(daily, column):
    """Return (earlier mean, recent mean), or (None, None) if too little data."""
    if daily.empty:
        return None, None
    earlier, recent = _split(daily)
    earlier, recent = earlier[column].dropna(), recent[column].dropna()
    if len(earlier) < MIN_DAYS_PER_PERIOD or len(recent) < MIN_DAYS_PER_PERIOD:
        return None, None
    return float(earlier.mean()), float(recent.mean())


def _prepare(dataframe):
    """Run cleaning, daytime selection and daily averaging."""
    clean, warnings = _clean(dataframe)
    rows, basis, day_warnings = _daytime(clean)
    daily, daily_warnings = _daily_table(rows)
    return rows, daily, basis, warnings + day_warnings + daily_warnings


def _variation(series):
    """Summary of how much a set of readings varies."""
    series = series.dropna()
    if series.empty:
        return {"mean": None, "std": None, "coefficient_of_variation_percent": None}
    mean = float(series.mean())
    std = float(series.std(ddof=0))
    cv = std / abs(mean) * 100 if abs(mean) > 1e-9 else None
    return {"mean": _number(mean), "std": _number(std),
            "coefficient_of_variation_percent": _number(cv)}


def _trend_summary(daily, column):
    """Trend of one daily column."""
    if daily.empty:
        return {"trend": "unknown", "change_per_week": None, "days_used": 0}
    series = daily[column].dropna()
    fit = _theil_sen(series)
    return {
        "trend": _classify(fit, _weekly_percent(fit, series)),
        "change_per_week": _number(fit[0] * 7) if fit else None,
        "days_used": int(len(series)),
    }


def analyse_performance(dataframe: pd.DataFrame) -> dict:
    """Describe the historical performance in a dataset.

    Power, voltage and current statistics use daytime readings only.
    Returns a JSON-serialisable dict; values that cannot be computed are None.
    """
    rows, daily, basis, warnings = _prepare(dataframe)
    power = rows["power"].dropna()
    earlier, recent = (_split(daily) if not daily.empty else (daily, daily))
    success = not power.empty
    if not success:
        warnings.append("No usable daytime power readings.")

    return {
        "success": success,
        "daytime_basis": basis,
        "days_of_data": int(daily["power"].count()) if not daily.empty else 0,
        "average_power": _number(power.mean()) if success else None,
        "max_power": _number(power.max()) if success else None,
        "min_power": _number(power.min()) if success else None,
        "recent_power_trend": _trend_summary(recent, "power"),
        "historical_power_trend": _trend_summary(earlier, "power"),
        "temperature_trend": _trend_summary(daily, "temperature"),
        "voltage_variation": _variation(rows["voltage"]),
        "current_variation": _variation(rows["current"]),
        "warnings": warnings,
    }


def _indicators(daily):
    """Return (indicator flags, metrics, observations) from daily data.

    A flag is True/False when it could be checked and None when it could not.
    """
    flags = dict.fromkeys(["declining_power", "unusual_temperature",
                           "voltage_variation", "current_variation",
                           "zero_output"])
    metrics = dict.fromkeys(["weekly_change_percent", "recent_vs_earlier_percent",
                             "normalised_change_percent",
                             "normalised_weekly_change_percent", "temperature_shift_c",
                             "voltage_shift_percent", "current_shift_percent",
                             "recent_zero_share"])
    observations = []
    if daily.empty:
        return flags, metrics, observations

    window = daily["power"].dropna().loc[
        lambda s: s.index > s.index.max() - pd.Timedelta(days=MAX_TREND_WINDOW_DAYS)]
    fit = _theil_sen(window)
    weekly = _weekly_percent(fit, window)
    trend = _classify(fit, weekly)
    metrics["weekly_change_percent"] = _number(weekly)

    # Same trend on output per unit irradiance, so fading sunlight is not blamed
    # on the panels.
    ratio = daily["power_ratio"].dropna()
    ratio = ratio[ratio.index > daily.index.max() - pd.Timedelta(days=MAX_TREND_WINDOW_DAYS)]
    ratio_fit = _theil_sen(ratio)
    ratio_weekly = _weekly_percent(ratio_fit, ratio)
    metrics["normalised_weekly_change_percent"] = _number(ratio_weekly)
    if ratio_fit is not None:
        trend = _classify(ratio_fit, ratio_weekly)

    earlier, recent = _compare(daily, "power")
    drop = _percent_change(recent, earlier)
    metrics["recent_vs_earlier_percent"] = drop
    ratio_earlier, ratio_recent = _compare(daily, "power_ratio")
    normalised_drop = _percent_change(ratio_recent, ratio_earlier)
    metrics["normalised_change_percent"] = normalised_drop
    if normalised_drop is not None:
        drop = normalised_drop  # prefer the weather-adjusted comparison
    if fit is not None or drop is not None:
        flags["declining_power"] = trend == "declining" or (drop is not None and drop <= -10)
    if flags["declining_power"]:
        observations.append("Power generation appears to be declining. This is "
                            "an indicator only and needs inspection to confirm.")

    earlier, recent = _compare(daily, "temperature")
    if earlier is not None:
        shift = recent - earlier
        metrics["temperature_shift_c"] = _number(shift)
        flags["unusual_temperature"] = bool(abs(shift) >= TEMPERATURE_SHIFT_C)
        if flags["unusual_temperature"]:
            observations.append(f"Recent average temperature differs by {shift:+.1f} °C "
                                "from earlier data (season or weather may explain this).")

    for name, column, limit in (("voltage", "voltage", VOLTAGE_SHIFT_PERCENT),
                                ("current", "current_ratio", CURRENT_SHIFT_PERCENT)):
        earlier, recent = _compare(daily, column)
        # Current depends heavily on sunlight; use current per irradiance if possible.
        if name == "current" and earlier is None:
            earlier, recent = _compare(daily, "current")
        change = _percent_change(recent, earlier)
        metrics[f"{name}_shift_percent"] = change
        if change is not None:
            flags[f"{name}_variation"] = bool(abs(change) >= limit)
            if flags[f"{name}_variation"]:
                observations.append(f"Recent {name} level changed by {change:+.1f}% "
                                    "compared with earlier data.")

    zero_share = _split(daily)[1]["zero_power"].mean()
    if pd.notna(zero_share):
        metrics["recent_zero_share"] = _number(zero_share)
        flags["zero_output"] = bool(zero_share >= ZERO_OUTPUT_SHARE)
        if flags["zero_output"]:
            observations.append(f"About {zero_share:.0%} of recent daytime readings "
                                "show zero power (possible outage or logging issue).")
    return flags, metrics, observations


def detect_underperformance(dataframe: pd.DataFrame) -> dict:
    """Look for possible signs of underperformance (not confirmed faults)."""
    _, daily, _, warnings = _prepare(dataframe)
    flags, metrics, observations = _indicators(daily)
    checked = any(value is not None for value in flags.values())
    if not checked:
        warnings.append("Not enough data to check for underperformance.")
    elif not observations:
        observations.append("No underperformance indicators crossed their thresholds.")
    return {
        "success": checked,
        "indicators": flags,
        "metrics": metrics,
        "observations": observations,
        "warnings": warnings,
        "disclaimer": "Indicators are not confirmed physical faults.",
    }


def predict_performance(dataframe: pd.DataFrame, horizon_days: int = 7) -> dict:
    """Estimate daily average daytime power for the next 7, 14 or 30 days.

    "success" is True only when a forecast was produced. "trend" may still be
    known when there is too little data to forecast.

    Raises:
        TypeError: if dataframe is not a DataFrame.
        ValueError: if horizon_days is not 7, 14 or 30.
    """
    if isinstance(horizon_days, bool) or horizon_days not in SUPPORTED_HORIZONS:
        raise ValueError(f"horizon_days must be one of {SUPPORTED_HORIZONS}")

    _, daily, basis, warnings = _prepare(dataframe)
    flags, metrics, observations = _indicators(daily)

    result = {
        "success": False,
        "horizon_days": int(horizon_days),
        "trend": "unknown",
        "predicted_power": [],
        "observations": observations,
        "warnings": warnings,
        "method": METHOD_NAME,
        "method_details": (
            f"Theil-Sen (median slope) trend over daily average daytime power, "
            f"up to the last {MAX_TREND_WINDOW_DAYS} days. A change under "
            f"{TREND_THRESHOLD_PERCENT_PER_WEEK}% per week, or with no consistent "
            "direction, counts as stable and is forecast as the recent median. "
            "Estimates stay between zero and the highest daily average seen. "
            "Future weather is not modelled and accuracy is not validated."),
        "indicators": flags,
        "metrics": metrics,
        "daytime_basis": basis,
        "days_of_data": 0,
    }

    series = daily["power"].dropna() if not daily.empty else pd.Series(dtype=float)
    if series.empty:
        warnings.append("No usable daytime power readings; no forecast made.")
        return result

    last_date = series.index[-1]
    window = series[series.index > last_date - pd.Timedelta(days=MAX_TREND_WINDOW_DAYS)]
    fit = _theil_sen(window)
    weekly = _weekly_percent(fit, window)
    result["trend"] = _classify(fit, weekly)
    result["days_of_data"] = int(len(window))

    span = (last_date - window.index[0]).days + 1
    if len(window) < MIN_DAYS_FOR_FORECAST:
        warnings.append(f"Insufficient data: {len(window)} usable day(s), at least "
                        f"{MIN_DAYS_FOR_FORECAST} needed; no forecast made.")
        return result
    if horizon_days > MAX_HORIZON_TO_HISTORY_RATIO * span:
        warnings.append(f"A {horizon_days}-day forecast is too far ahead for "
                        f"{span} days of history; no forecast made.")
        return result

    if horizon_days > span:
        warnings.append("The horizon is longer than the history; treat later "
                        "values with extra caution.")
    if len(window) < 0.7 * span:
        warnings.append("The history has many gaps between days.")
    if np.isclose(window.std(ddof=0), 0):
        warnings.append("Daily power is constant; check that the sensor or "
                        "logger is not stuck.")
    if weekly is not None and abs(weekly) >= TREND_THRESHOLD_PERCENT_PER_WEEK \
            and fit[2] < MIN_DIRECTION_AGREEMENT:
        warnings.append("Readings are too noisy to confirm a direction.")

    slope, fitted_last, _ = fit
    recent_median = float(_split(window.to_frame())[1]["power"].median())
    ceiling = float(window.max())
    for day in range(1, horizon_days + 1):
        if result["trend"] == "stable":
            estimate = recent_median
        else:
            estimate = fitted_last + slope * day
        result["predicted_power"].append({
            "day": day,
            "date": (last_date + pd.Timedelta(days=day)).strftime("%Y-%m-%d"),
            "power": _number(min(max(estimate, 0.0), ceiling)),
        })

    result["success"] = True
    observations.insert(0, f"Trend over {len(window)} day(s) of data: {result['trend']}"
                        + (f" ({weekly:+.1f}% per week)." if weekly is not None else "."))
    return result
