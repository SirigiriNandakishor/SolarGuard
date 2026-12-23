# SolarGuard

SolarGuard is a local Flask application with a shared CSV analysis pipeline and eight connected dashboard pages. It validates readings, estimates a trend when enough history is available, calculates a rule-based risk score, and generates advisory recommendations and local alert previews. All forecasts are baseline estimates, not validated predictions; the bundled sample CSV is deliberately small. There is no live sensor connection and no AWS calls are made.

## Run locally

From the project root in PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py
```

Open [http://127.0.0.1:5000/](http://127.0.0.1:5000/) for the Dashboard. Use the sidebar to reach Performance Analytics, Predictions, Diagnostics, Recommendations, Alert History, Data Management, and Settings. Upload a CSV through Data Management to validate it and make it the active local dataset, or choose **Use Demo CSV** to restore the bundled sample. Settings, uploads, and maintenance actions remain on this computer.

CSV files need `timestamp`, `temperature`, `voltage`, `current`, and `power` columns. `irradiance` is optional. Uploads are limited to 10 MB. `app.py` is the local entry point; AWS setup and credentials are not required.

The app also provides `/api/analysis` for the current local analysis, `/api/settings` for local settings controls, and `/api/tasks` for locally persisted maintenance actions. These endpoints do not access AWS.

## Run unit, route, and template checks

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```