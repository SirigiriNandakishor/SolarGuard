"""Turn risk and prediction results into advisory recommendations."""

RISK_LEVELS = {"low": "Low", "medium": "Medium", "high": "High",
               "unknown": "Unknown"}
PRIORITY_ORDER = {"Low": 1, "Medium": 2, "High": 3}

NORMAL_VALUES = {"stable", "normal"}

# For each component: which trend words need attention and what to suggest.
TREND_RULES = {
    "power": {
        "flagged": {"declining", "decreasing"},
        "normal": NORMAL_VALUES | {"increasing", "improving", "rising"},
        "title": "Review declining power trend",
        "description": "The analysis indicates a possible decline in power output.",
        "action": "Review recent generation records. Arrange an appropriate "
                  "technical inspection if necessary.",
        "benefit": "May help identify the cause of reduced output earlier.",
    },
    "temperature": {
        "flagged": {"unusual", "high", "rising", "increasing"},
        "normal": NORMAL_VALUES | {"declining", "decreasing"},
        "title": "Review temperature trend",
        "description": "The analysis indicates a temperature trend worth checking.",
        "action": "Review environmental conditions and temperature records.",
        "benefit": "May help separate weather effects from other causes.",
    },
    "voltage": {
        "flagged": {"variable", "unstable", "unusual", "declining",
                    "decreasing", "rising", "increasing"},
        "normal": NORMAL_VALUES,
        "title": "Check voltage variation",
        "description": "The analysis indicates a variation in voltage readings.",
        "action": "Arrange an inspection by a qualified technician. Do not "
                  "open or handle electrical equipment yourself.",
        "benefit": "May help find a developing issue or a measurement error.",
    },
    "current": {
        "flagged": {"variable", "unstable", "unusual", "declining",
                    "decreasing", "rising", "increasing"},
        "normal": NORMAL_VALUES,
        "title": "Review current variation",
        "description": "The analysis indicates a variation in current readings.",
        "action": "Review electrical performance records alongside sunlight "
                  "conditions.",
        "benefit": "May help explain whether the variation follows the weather.",
    },
}


def normalise_risk_level(risk_result):
    """Return 'Low', 'Medium', 'High' or 'Unknown'.

    Anything missing or unrecognised is 'Unknown', never 'Low'.
    """
    if not isinstance(risk_result, dict):
        return "Unknown"
    level = str(risk_result.get("risk_level") or "").strip().lower()
    return RISK_LEVELS.get(level, "Unknown")


def _make(rec_id, title, description, priority, component, reason, action,
          benefit):
    """Build one recommendation dictionary."""
    return {
        "recommendation_id": rec_id,
        "title": title,
        "description": description,
        "priority": priority,
        "related_component": component,
        "reason": reason,
        "suggested_action": action,
        "expected_benefit": benefit,
        "status": "Pending",
    }


def generate_recommendations(risk_result, prediction_result):
    """Generate advisory recommendations.

    Args:
        risk_result (dict | None): e.g. {"risk_level": "High", "risk_score": 80}.
        prediction_result (dict | None): e.g. {"trends": {"power": "declining"}}.

    Returns:
        list[dict]: recommendations, highest priority first.
    """
    level = normalise_risk_level(risk_result)
    trends = {}
    if isinstance(prediction_result, dict):
        if isinstance(prediction_result.get("trends"), dict):
            trends = prediction_result["trends"]

    # Observations are at least Medium when the risk is Unknown.
    base_priority = "Medium" if level == "Unknown" else level
    recommendations = []
    recognised = False

    if level == "High":
        recommendations.append(_make(
            "REC-HIGH-REVIEW", "Prioritise human review",
            "The analysis classed the current risk as High.",
            "High", "system", "Risk level is High.",
            "Ask a responsible person to review these results soon.",
            "Supports a timely, informed decision."))
    elif level == "Unknown":
        recommendations.append(_make(
            "REC-RISK-UNKNOWN", "Risk could not be determined",
            "There is not enough information to classify the risk.",
            "Medium", "system", "Risk level is Unknown.",
            "Check the input data and analysis results manually.",
            "Avoids mistaking missing information for normal performance."))

    for component, rule in TREND_RULES.items():
        value = str(trends.get(component) or "").strip().lower()
        if value in rule["normal"]:
            recognised = True
        elif value in rule["flagged"]:
            recognised = True
            priority = base_priority
            # Voltage concerns need qualified attention, so never only Low.
            if component == "voltage" and priority == "Low":
                priority = "Medium"
            recommendations.append(_make(
                f"REC-{component.upper()}", rule["title"], rule["description"],
                priority, component,
                f"The {component} trend is reported as '{value}'.",
                rule["action"], rule["benefit"]))

    if not recognised:
        recommendations.append(_make(
            "REC-DATA-CHECK", "Check prediction data",
            "No usable trend information was received.",
            base_priority, "data", "Prediction trends are empty or unrecognised.",
            "Confirm that enough valid readings were analysed.",
            "Makes later results more dependable."))
    elif not recommendations:
        recommendations.append(_make(
            "REC-MONITOR", "Continue routine monitoring",
            "No concerning trend was reported.",
            base_priority, "system", "Reported trends need no specific action.",
            "Keep collecting and reviewing readings as usual.",
            "Helps notice changes over time."))

    recommendations.sort(key=lambda r: PRIORITY_ORDER[r["priority"]],
                         reverse=True)
    return recommendations
