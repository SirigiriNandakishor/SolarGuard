"""SolarGuard risk analyser.

Scoring method (points are added, then capped at 100):

    Factor                  Condition                                   Points
    Power decline           weekly trend <= -2% / <= -5% / <= -10%      20 / 35 / 45
    Recent drop             recent vs earlier <= -5% / <= -10% / <= -20% 10 / 20 / 30
    Temperature shift       absolute shift >= 5 C                       10
    Voltage shift           absolute shift >= 5%                        10
    Current shift           absolute shift >= 10%                       10
    Zero output             >= 10% of recent daytime readings           25

    Risk level: 0-39 Low, 40-69 Medium, 70-100 High.

"Power decline" uses the trend of output per unit irradiance. Without
irradiance it is scored only when the prediction trend is "declining".
"Recent drop" also uses output per unit irradiance when available, so that cloudy
weather is less likely to be scored as a panel problem.

The score is a rule-based priority value, NOT a probability of failure. The
thresholds are project assumptions and have not been calibrated on fault data.
If no power metric is available, risk_level is "Unknown" and risk_score is None.
"""

import pandas as pd

try:  # works both as a package (backend.x) and as a plain script folder
    from . import prediction_engine as engine
except ImportError:
    import prediction_engine as engine

MEDIUM_THRESHOLD = 40
HIGH_THRESHOLD = 70


def level_from_score(score: int) -> str:
    """Map a score (0-100) to "Low", "Medium" or "High"."""
    if score >= HIGH_THRESHOLD:
        return "High"
    if score >= MEDIUM_THRESHOLD:
        return "Medium"
    return "Low"


def _get_metric(metrics, name):
    """Return a metric as a finite float, or None if missing or invalid."""
    value = metrics.get(name)
    if isinstance(value, bool):
        return None
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if pd.notna(value) and abs(value) != float("inf") else None


def calculate_risk(prediction_result: dict) -> dict:
    """Score the risk described by a predict_performance() result.

    Reads "trend", "metrics" and "warnings". Missing metrics add no points and
    are listed in data_quality_note.
    """
    if not isinstance(prediction_result, dict):
        prediction_result = {}
    metrics = prediction_result.get("metrics")
    metrics = dict(metrics) if isinstance(metrics, dict) else {}
    trend = prediction_result.get("trend", "unknown")

    values = {name: _get_metric(metrics, name) for name in (
        "weekly_change_percent", "recent_vs_earlier_percent",
        "normalised_change_percent",
        "normalised_weekly_change_percent", "temperature_shift_c",
        "voltage_shift_percent", "current_shift_percent", "recent_zero_share")}

    score = 0
    reasons = []

    def add(points, text):
        nonlocal score
        score += points
        reasons.append(f"{text} (+{points})")

    # Prefer the weather-adjusted trend; otherwise use the raw power trend.
    weekly = values["normalised_weekly_change_percent"]
    label = "Power per unit irradiance"
    if weekly is None:
        weekly = values["weekly_change_percent"] if trend == "declining" else None
        label = "Power trend"
    if weekly is not None:
        for limit, points in ((-10, 45), (-5, 35), (-2, 20)):
            if weekly <= limit:
                add(points, f"{label} is falling {abs(weekly):.1f}% per week")
                break

    normalised = values["normalised_change_percent"]
    drop = normalised if normalised is not None else values["recent_vs_earlier_percent"]
    if drop is not None:
        basis = " per unit irradiance" if normalised is not None else ""
        for limit, points in ((-20, 30), (-10, 20), (-5, 10)):
            if drop <= limit:
                add(points, f"Recent power{basis} is {abs(drop):.1f}% below earlier data")
                break

    for name, limit, points, label, unit in (
            ("temperature_shift_c", engine.TEMPERATURE_SHIFT_C, 10, "Temperature", " C"),
            ("voltage_shift_percent", engine.VOLTAGE_SHIFT_PERCENT, 10, "Voltage", "%"),
            ("current_shift_percent", engine.CURRENT_SHIFT_PERCENT, 10, "Current", "%")):
        shift = values[name]
        if shift is not None and abs(shift) >= limit:
            add(points, f"{label} level shifted by {shift:+.1f}{unit}")

    zero_share = values["recent_zero_share"]
    if zero_share is not None and zero_share >= engine.ZERO_OUTPUT_SHARE:
        add(25, f"Zero power in {zero_share:.0%} of recent daytime readings")

    # --- Data quality ---
    notes = []
    has_power_metric = any(values[name] is not None for name in (
        "weekly_change_percent", "recent_vs_earlier_percent",
        "normalised_weekly_change_percent", "recent_zero_share"))
    can_compare = (values["weekly_change_percent"] is not None
                   or values["normalised_weekly_change_percent"] is not None
                   or values["recent_vs_earlier_percent"] is not None
                   or (zero_share or 0) >= engine.ZERO_OUTPUT_SHARE)
    missing = [name for name, value in values.items() if value is None]
    if missing:
        notes.append("Not assessed (no data): " + ", ".join(missing) + ".")
    warnings = prediction_result.get("warnings") or []
    if warnings:
        notes.append(f"The analysis raised {len(warnings)} data warning(s).")

    score = min(score, 100)
    if not has_power_metric or not can_compare:
        level, score = "Unknown", None
        notes.insert(0, "Insufficient power data to assess risk. This does not "
                        "mean the panel is healthy.")
        reasons = ["Risk could not be assessed."]
    else:
        level = level_from_score(score)
        if not reasons:
            reasons = ["No risk factors crossed their thresholds."]

    notes.append("The score is rule-based, not a probability.")
    return {
        "risk_level": level,
        "risk_score": score,
        "reasons": reasons,
        "supporting_metrics": dict(values, trend=trend),
        "data_quality_note": " ".join(notes),
    }


def analyse_risk(dataframe: pd.DataFrame, prediction_result: dict) -> dict:
    """Combine the historical data with a prediction result and score the risk.

    Indicator metrics are recalculated from the dataframe (the observed data
    takes priority). The trend comes from prediction_result, or from the data
    if the prediction has none. Inputs are not modified.
    """
    history = engine.analyse_performance(dataframe)
    detected = engine.detect_underperformance(dataframe)
    prediction = prediction_result if isinstance(prediction_result, dict) else {}

    combined = dict(prediction)
    combined["metrics"] = dict(prediction.get("metrics") or {})
    combined["metrics"].update(detected["metrics"])
    if combined.get("trend") in (None, "unknown"):
        fit_percent = detected["metrics"]["weekly_change_percent"]
        if fit_percent is not None and \
                fit_percent <= -engine.TREND_THRESHOLD_PERCENT_PER_WEEK \
                and detected["indicators"]["declining_power"]:
            combined["trend"] = "declining"
    combined["warnings"] = list(dict.fromkeys(
        list(prediction.get("warnings") or []) + detected["warnings"]))

    result = calculate_risk(combined)
    result["supporting_metrics"].update({
        "average_power": history["average_power"],
        "max_power": history["max_power"],
        "min_power": history["min_power"],
        "days_of_data": history["days_of_data"],
    })
    return result
