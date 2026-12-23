"""Assemble the local CSV analysis pipeline for Flask views."""

from pathlib import Path

from backend import alert_manager, data_processor, prediction_engine, recommendations
from backend import risk_analyser


def analyse_csv(file_path: Path, source_name: str, is_demo: bool) -> dict:
    """Validate a CSV and return the shared, JSON-safe application analysis."""
    validation = data_processor.process_dataset(file_path)
    result = {
        "source_name": source_name,
        "is_demo": is_demo,
        "validation": validation,
        "summary": validation["summary"],
        "performance": None,
        "prediction": None,
        "risk": {
            "risk_level": "Unknown",
            "risk_score": None,
            "reasons": ["Risk could not be assessed."],
            "data_quality_note": "The dataset has not passed validation.",
        },
        "recommendations": [],
        "alerts": [],
    }

    if not validation["is_valid"]:
        return result

    dataframe = data_processor.clean_dataset(
        data_processor.load_csv(file_path)
    )
    performance = prediction_engine.analyse_performance(dataframe)
    prediction = prediction_engine.predict_performance(dataframe)
    risk = risk_analyser.analyse_risk(dataframe, prediction)

    trends = {
        "power": performance["recent_power_trend"]["trend"],
        "temperature": performance["temperature_trend"]["trend"],
        "voltage": (
            "variable"
            if risk["supporting_metrics"].get("voltage_shift_percent") is not None
            and abs(risk["supporting_metrics"]["voltage_shift_percent"])
            >= prediction_engine.VOLTAGE_SHIFT_PERCENT
            else "stable"
        ),
        "current": (
            "variable"
            if risk["supporting_metrics"].get("current_shift_percent") is not None
            and abs(risk["supporting_metrics"]["current_shift_percent"])
            >= prediction_engine.CURRENT_SHIFT_PERCENT
            else "stable"
        ),
    }
    recommendation_result = recommendations.generate_recommendations(
        risk, {"trends": trends}
    )
    risk["source_id"] = source_name

    result.update({
        "performance": performance,
        "prediction": prediction,
        "risk": risk,
        "recommendations": recommendation_result,
        "alerts": alert_manager.generate_alerts(risk, recommendation_result),
    })
    return result
