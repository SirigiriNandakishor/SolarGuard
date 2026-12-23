"""Create, filter and format alerts. This module never sends anything."""

import hashlib
import math
from datetime import datetime
from numbers import Real

from backend.recommendations import normalise_risk_level

SENDABLE_LEVELS = {"Medium", "High", "Unknown"}


def local_timestamp():
    """Return the computer's local time with its UTC offset (ISO 8601)."""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def safe_score(value):
    """Return the score if it is a finite number, otherwise None."""
    if isinstance(value, bool) or not isinstance(value, Real):
        return None
    return float(value) if math.isfinite(value) else None


def generate_alerts(risk_result, recommendations):
    """Create alerts for one analysis.

    Args:
        risk_result (dict | None): may include risk_level, risk_score, source_id.
        recommendations (list[dict] | None): from generate_recommendations.

    Returns:
        list[dict]: exactly one alert with status 'pending'.
    """
    risk = risk_result if isinstance(risk_result, dict) else {}
    level = normalise_risk_level(risk)
    items = list(recommendations or [])
    source = str(risk.get("source_id") or "default")

    # The fingerprint identifies the condition. Score and time are left out,
    # so small score changes do not cause repeated emails.
    ids = sorted(str(item.get("recommendation_id", "")) for item in items)
    text = "|".join([source, level] + ids)
    fingerprint = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]

    titles = {"Unknown": "SolarGuard: risk unknown, review needed"}
    return [{
        "alert_id": fingerprint,
        "source_id": source,
        "risk_level": level,
        "risk_score": safe_score(risk.get("risk_score")),
        "title": titles.get(level, f"SolarGuard: {level} risk alert"),
        "recommendations": items,
        "created_at": local_timestamp(),
        "status": "pending",
    }]


def should_send_alert(alert):
    """Return True for Medium, High and Unknown alerts."""
    return isinstance(alert, dict) and alert.get("risk_level") in SENDABLE_LEVELS


def prevent_duplicate_alerts(alert, previous_alerts):
    """Decide whether this alert repeats the last one sent for its source.

    Args:
        alert (dict): the new alert.
        previous_alerts (list[dict] | None): oldest first. Only alerts with
            status 'published' count, so failed attempts can be retried.

    Returns:
        dict: {"should_send": bool, "is_duplicate": bool, "reason": str}
    """
    if not should_send_alert(alert):
        return {"should_send": False, "is_duplicate": False,
                "reason": "This risk level does not need a notification."}

    for previous in reversed(previous_alerts or []):
        if (previous.get("status") == "published"
                and previous.get("source_id") == alert.get("source_id")):
            if previous.get("alert_id") == alert.get("alert_id"):
                return {"should_send": False, "is_duplicate": True,
                        "reason": "The condition has not changed."}
            break

    return {"should_send": True, "is_duplicate": False,
            "reason": "New or changed condition."}


def format_alert_message(alert):
    """Return {"subject": str, "message": str} for an email notification."""
    score = safe_score(alert.get("risk_score"))
    lines = [
        alert.get("title", "SolarGuard alert"),
        "",
        f"Source: {alert.get('source_id', 'default')}",
        f"Risk level: {alert.get('risk_level', 'Unknown')}",
        f"Risk score: {'Not available' if score is None else f'{score:g}'}",
        f"Created (local time): {alert.get('created_at', 'Not available')}",
        "",
        "Recommendations:",
    ]
    items = alert.get("recommendations") or []
    for number, item in enumerate(items, start=1):
        lines.append(f"{number}. [{item.get('priority')}] {item.get('title')}")
        lines.append(f"   {item.get('suggested_action')}")
    if not items:
        lines.append("None. Please review the analysis results.")
    lines += ["", "This is an automated indication from data analysis, "
                  "not a confirmed equipment fault."]

    return {"subject": alert.get("title", "SolarGuard alert"),
            "message": "\n".join(lines)}
