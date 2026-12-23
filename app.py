import hmac
import logging
import os
import secrets
import sys
from functools import wraps
from urllib.parse import urlsplit

from flask import (
    Flask, abort, jsonify, redirect, render_template, request, session, url_for,
)
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

import aws
from aws import dynamodb_service, sns_service
from backend import alert_manager
from backend.application_service import analyse_csv
from config import load_config
from storage import local_storage


logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    stream=sys.stdout,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)

app = Flask(__name__)
app.config.from_mapping(load_config())
if app.config["SOLARGUARD_MODE"] == "aws":
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)

_DUMMY_PASSWORD_HASH = generate_password_hash(secrets.token_urlsafe(32))


def csrf_token():
    """Return a per-session token for forms and same-origin API requests."""
    token = session.get("_csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["_csrf_token"] = token
    return token


def login_required(view):
    """Protect an endpoint using the configured single shared account."""
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not app.config["AUTH_CONFIGURED"]:
            abort(503, description="Authentication credentials are not configured.")
        if session.get("authenticated") is True:
            return view(*args, **kwargs)
        if request.path.startswith("/api/"):
            return jsonify({
                "success": False,
                "error": "Login is required to access this endpoint.",
            }), 401
        return redirect(url_for("login", next=request.full_path.rstrip("?")))
    return wrapped


@app.context_processor
def inject_auth_helpers():
    return {
        "csrf_token": csrf_token,
        "auth_configured": app.config["AUTH_CONFIGURED"],
        "authenticated": session.get("authenticated") is True,
    }


@app.before_request
def validate_csrf_token():
    if request.method not in {"POST", "PUT", "PATCH", "DELETE"}:
        return None
    expected = session.get("_csrf_token", "")
    supplied = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token", "")
    if expected and supplied and hmac.compare_digest(expected, supplied):
        return None
    if request.path.startswith("/api/"):
        return jsonify({"success": False, "error": "Invalid or missing CSRF token."}), 400
    return "Invalid or missing CSRF token.", 400


def render_page(template_name):
    dataset_path, source_name, is_demo = local_storage.active_dataset()
    analysis = analyse_csv(dataset_path, source_name, is_demo)
    return render_template(template_name, analysis=analysis)


@app.route("/health")
def health_check():
    return jsonify({"status": "ok"}), 200


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        next_path = request.args.get("next", "")
        return render_template("login.html", next_path=next_path)
    if not app.config["AUTH_CONFIGURED"]:
        abort(503, description="Authentication credentials are not configured.")

    username = request.form.get("username", "")
    password = request.form.get("password", "")
    username_valid = hmac.compare_digest(
        username, app.config["AUTH_USERNAME"]
    )
    password_valid = check_password_hash(
        app.config["AUTH_PASSWORD_HASH"] if username_valid
        else _DUMMY_PASSWORD_HASH,
        password,
    )
    if not (username_valid and password_valid):
        app.logger.warning("Rejected login attempt")
        return render_template(
            "login.html",
            next_path=request.form.get("next", ""),
            error="The username or password was not accepted.",
        ), 401

    session.clear()
    session["authenticated"] = True
    session["username"] = app.config["AUTH_USERNAME"]
    session.permanent = True
    csrf_token()
    next_path = request.form.get("next", "")
    parsed_next = urlsplit(next_path)
    if parsed_next.scheme or parsed_next.netloc or not next_path.startswith("/") \
            or next_path.startswith("//"):
        next_path = url_for("dashboard")
    return redirect(next_path)


@app.route("/logout", methods=["POST"])
@login_required
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/")
def dashboard():
    return render_page("index.html")


@app.route("/performance")
def performance():
    return render_page("performance.html")


@app.route("/predictions")
def predictions():
    return render_page("predictions.html")


@app.route("/risk-analysis")
def risk_analysis():
    return render_page("risk_analysis.html")


@app.route("/recommendations")
def recommendations():
    return render_page("recommendations.html")


@app.route("/alerts")
def alerts():
    return render_page("alerts.html")


@app.route("/data-management")
def data_management():
    return render_page("data_management.html")


@app.route("/settings")
def settings():
    return render_page("settings.html")


@app.route("/api/analysis")
def analysis_api():
    dataset_path, source_name, is_demo = local_storage.active_dataset()
    return jsonify(analyse_csv(dataset_path, source_name, is_demo))


@app.route("/api/analysis/history")
@login_required
def analysis_history_api():
    if aws.get_config()["mode"] != "aws":
        return jsonify({
            "success": True,
            "storage_backend": "local",
            "records": [],
            "message": "Analysis history is stored in DynamoDB only when AWS mode is enabled.",
        })

    try:
        limit = int(request.args.get("limit", "100"))
    except ValueError:
        return jsonify({"success": False, "error": "Limit must be an integer."}), 400
    if not 1 <= limit <= 100:
        return jsonify({"success": False, "error": "Limit must be between 1 and 100."}), 400

    result = dynamodb_service.list_analysis_records(limit=limit)
    if not result["success"]:
        app.logger.error("Unable to read DynamoDB analysis history: %s", result["error"])
        return jsonify({
            "success": False,
            "error": "Analysis history could not be read from DynamoDB.",
        }), 503
    return jsonify({
        "success": True,
        "storage_backend": "dynamodb",
        "records": result["records"],
    })


@app.errorhandler(413)
def request_entity_too_large(_error):
    return jsonify({
        "success": False,
        "error": "CSV uploads must be 10 MB or smaller.",
    }), 413


@app.errorhandler(RuntimeError)
def cloud_storage_unavailable(error):
    app.logger.exception("A required storage operation failed")
    return jsonify({
        "success": False,
        "error": str(error) or "The configured storage service is unavailable.",
    }), 503


@app.route("/data/upload", methods=["POST"])
@login_required
def upload_dataset():
    uploaded_file = request.files.get("file")
    if uploaded_file is None or not uploaded_file.filename:
        return jsonify({"success": False, "error": "Choose a CSV file first."}), 400

    try:
        validation = local_storage.save_uploaded_dataset(
            uploaded_file, uploaded_file.filename
        )
    except ValueError as error:
        return jsonify({"success": False, "error": str(error)}), 400
    except RuntimeError as error:
        app.logger.error("Uploaded CSV could not be committed to AWS storage: %s", error)
        return jsonify({"success": False, "error": str(error)}), 503
    except OSError:
        app.logger.exception("Unable to save uploaded CSV dataset")
        return jsonify({
            "success": False,
            "error": "The CSV could not be saved to local storage.",
        }), 500

    response = {
        "success": True,
        "message": (
            "CSV validated and saved to private S3 storage."
            if validation.get("storage_backend") == "s3"
            else "CSV validated and saved locally. AWS was not used."
        ),
        "record_count": validation["record_count"],
        "storage_backend": validation.get("storage_backend", "local"),
        "warnings": validation["warnings"],
    }

    if validation.get("storage_backend") == "s3":
        analysis = analyse_csv(
            local_storage.UPLOAD_PATH, uploaded_file.filename, False
        )
        prediction = analysis.get("prediction") or {}
        history = dynamodb_service.save_analysis_record({
            "source_name": uploaded_file.filename,
            "risk_level": analysis["risk"]["risk_level"],
            "risk_score": analysis["risk"]["risk_score"],
            "prediction_summary": {
                "trend": prediction.get("trend"),
                "method": prediction.get("method"),
                "success": prediction.get("success"),
                "metrics": prediction.get("metrics"),
                "warnings": prediction.get("warnings"),
            },
            "recommendation_summary": [
                {
                    "recommendation_id": item["recommendation_id"],
                    "title": item["title"],
                    "priority": item["priority"],
                    "reason": item["reason"],
                }
                for item in analysis["recommendations"]
            ],
            "alert": analysis["alerts"][0] if analysis["alerts"] else None,
        })
        response["history_saved"] = history["success"]
        if not history["success"]:
            response["history_warning"] = (
                "The CSV is active in S3, but analysis history could not be "
                f"saved to DynamoDB: {history['error']}"
            )

        config = aws.get_config()
        alert = analysis["alerts"][0] if analysis["alerts"] else None
        if (config["topic_arn"] and alert
                and alert_manager.should_send_alert(alert)):
            notification = sns_service.publish_alert(
                alert_manager.format_alert_message(alert)
            )
            response["notification_status"] = notification["status"]
            if not notification["success"]:
                response["notification_warning"] = notification["error"]
        else:
            response["notification_status"] = "not_configured"

    return jsonify(response)


@app.route("/data/reset", methods=["POST"])
@login_required
def reset_dataset():
    try:
        local_storage.reset_active_dataset()
    except RuntimeError as error:
        app.logger.error("Unable to reset the active dataset: %s", error)
        return jsonify({"success": False, "error": str(error)}), 503
    except OSError:
        app.logger.exception("Unable to reset the active CSV dataset")
        return jsonify({
            "success": False,
            "error": "The uploaded CSV could not be removed.",
        }), 500
    return jsonify({"success": True, "message": "The demonstration CSV is active."})


@app.route("/api/tasks", methods=["GET", "POST"])
@login_required
def maintenance_tasks_api():
    if request.method == "GET":
        try:
            return jsonify({"tasks": local_storage.load_maintenance_tasks()})
        except (OSError, ValueError):
            app.logger.exception("Unable to read locally saved maintenance tasks")
            return jsonify({"error": "Saved maintenance tasks could not be read."}), 500

    try:
        task = local_storage.create_maintenance_task(request.get_json(silent=True))
    except local_storage.TaskValidationError as error:
        return jsonify({"success": False, "error": str(error)}), 400
    except (OSError, ValueError):
        app.logger.exception("Unable to save a local maintenance task")
        return jsonify({
            "success": False,
            "error": "The maintenance task could not be saved locally.",
        }), 500
    return jsonify({
        "success": True,
        "message": "Maintenance task saved locally.",
        "task": task,
    }), 201


@app.route("/api/settings", methods=["GET", "POST", "DELETE"])
@login_required
def settings_api():
    if request.method == "GET":
        try:
            return jsonify(local_storage.load_settings())
        except (OSError, ValueError):
            app.logger.exception("Unable to read saved settings")
            return jsonify({"error": "Saved settings could not be read."}), 500

    if request.method == "DELETE":
        try:
            local_storage.reset_settings()
        except OSError:
            app.logger.exception("Unable to reset saved settings")
            return jsonify({"error": "Saved settings could not be reset."}), 500
        return jsonify({"success": True, "settings": {}})

    try:
        saved = local_storage.save_settings(request.get_json(silent=True))
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    except OSError:
        app.logger.exception("Unable to save settings")
        return jsonify({"error": "Settings could not be saved locally."}), 500
    return jsonify({"success": True, "settings": saved})


if __name__ == "__main__":
    app.run(debug=False)