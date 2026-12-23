from flask import Flask, jsonify, render_template, request

from backend.application_service import analyse_csv
from storage import local_storage


app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024


def render_page(template_name):
    dataset_path, source_name, is_demo = local_storage.active_dataset()
    analysis = analyse_csv(dataset_path, source_name, is_demo)
    return render_template(template_name, analysis=analysis)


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


@app.errorhandler(413)
def request_entity_too_large(_error):
    return jsonify({
        "success": False,
        "error": "CSV uploads must be 10 MB or smaller.",
    }), 413


@app.route("/data/upload", methods=["POST"])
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
    except OSError:
        app.logger.exception("Unable to save uploaded CSV dataset")
        return jsonify({
            "success": False,
            "error": "The CSV could not be saved to local storage.",
        }), 500

    return jsonify({
        "success": True,
        "message": "CSV validated and saved locally. AWS was not used.",
        "record_count": validation["record_count"],
        "warnings": validation["warnings"],
    })


@app.route("/data/reset", methods=["POST"])
def reset_dataset():
    try:
        local_storage.reset_active_dataset()
    except OSError:
        app.logger.exception("Unable to reset the active CSV dataset")
        return jsonify({
            "success": False,
            "error": "The uploaded CSV could not be removed.",
        }), 500
    return jsonify({"success": True, "message": "The demonstration CSV is active."})


@app.route("/api/tasks", methods=["GET", "POST"])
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
    app.run(debug=True)