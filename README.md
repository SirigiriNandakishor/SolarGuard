# SolarGuard

SolarGuard is a Flask application for analyzing solar readings from CSV files. It validates readings, estimates trends when enough history is available, calculates a rule-based risk score, and generates advisory recommendations and local alert previews. Forecasts are baseline estimates, not validated predictions; risk scores are rule-based; the bundled sample CSV is illustrative; and there is no live sensor connection.

The application defaults to local mode. AWS integrations are opt-in and use the AWS SDK credential chain (an Elastic Beanstalk instance role in deployment); AWS credentials must not be added to source code.

## Local setup

From the project root in PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Configure the shared local account before running the app. Generate a password hash without saving the plaintext password:

```powershell
.\.venv\Scripts\python.exe -c "from getpass import getpass; from werkzeug.security import generate_password_hash; print(generate_password_hash(getpass()))"
```

Set the generated hash, username, and a persistent secret key in the current PowerShell session, then start the app:

```powershell
$env:SOLARGUARD_MODE = "local"
$env:SECRET_KEY = "<generate-a-long-random-secret>"
$env:SOLARGUARD_AUTH_USERNAME = "operator"
$env:SOLARGUARD_PASSWORD_HASH = "<paste-the-generated-hash>"
.\.venv\Scripts\python.exe app.py
```

Generate a secret key using:

```powershell
.\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(48))"
```

Open [http://127.0.0.1:5000/login](http://127.0.0.1:5000/login). The default mode is local; `SOLARGUARD_MODE=local` is shown explicitly above. If authentication is not configured, read-only pages remain available but protected writes are disabled. The local settings, uploaded CSV, and maintenance tasks are stored on this computer.

CSV files need `timestamp`, `temperature`, `voltage`, `current`, and `power` columns. `irradiance` is optional. Uploads are limited to 10 MB. Uploading a valid CSV makes it the active dataset; **Use Demo CSV** selects the bundled sample.

## Application checks

Run the complete unit, route, and template test suite:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

The `/health` endpoint returns a lightweight application health status. `/api/analysis` provides the current active analysis. Mutating operations, including CSV upload/reset, settings changes, maintenance actions, and logout, require an authenticated session and CSRF protection.

## AWS mode

AWS mode is intended for deployment and is not required for local operation. It requires the S3 bucket and DynamoDB table to exist before the app starts. Do not enable AWS mode until the resources, IAM role, authentication settings, and HTTPS endpoint are configured.

### Environment variables

| Variable | Required | Purpose |
|---|---:|---|
| `SOLARGUARD_MODE` | Yes | Set to `aws` to enable AWS services. Defaults to `local`. |
| `SECRET_KEY` | Yes in AWS mode | Long random Flask signing key; store in Elastic Beanstalk environment properties, never in Git. |
| `SOLARGUARD_AUTH_USERNAME` | Yes in AWS mode | Username for the single shared operator account. |
| `SOLARGUARD_PASSWORD_HASH` | Yes in AWS mode | Werkzeug password hash; never set the plaintext password here. |
| `AWS_REGION` | No | AWS region for S3, DynamoDB, and optional SNS. Defaults to `ap-south-1`. Keep all resources in this region. |
| `SOLARGUARD_S3_BUCKET` | Yes in AWS mode | Name of a private bucket for uploaded CSV objects and the active-dataset manifest. |
| `SOLARGUARD_DYNAMODB_TABLE` | Yes in AWS mode | Name of the existing analysis-history table. |
| `SOLARGUARD_SNS_TOPIC_ARN` | No | SNS topic ARN; notifications are not sent unless explicitly configured. |
| `SOLARGUARD_COOKIE_SECURE` | Local only | Set to `true` for local HTTPS. AWS mode always marks session cookies Secure. |

`.env.example` lists the variable names only. The application does not load a `.env` file automatically. Configure local variables in the process environment and deployment variables in the Elastic Beanstalk environment configuration. Generate a password hash with the local command above and generate the AWS `SECRET_KEY` with `secrets.token_urlsafe(48)`. Do not reuse the sample placeholders.

### AWS resources and least-privilege instance role

In the same AWS region:

1. Create a private S3 bucket with Block Public Access enabled and default encryption enabled. The app encrypts each uploaded object and its active-dataset manifest with S3 server-side AES256 encryption. Do not enable public access or public object ACLs.
2. Create a DynamoDB table with a string partition key named `record_id`. The app stores an analysis record on each successful CSV upload and lists saved records on Predictions. The current implementation scans the small project table and sorts results in the application; this is suitable only for small academic-project history.
3. Configure an Elastic Beanstalk EC2 instance profile with permissions limited to these resources:
   - S3 `s3:GetObject` and `s3:PutObject` on `arn:aws:s3:::<bucket>/datasets/*`; include `s3:ListBucket` on the bucket only if a deployment uses the dataset-listing helper.
   - DynamoDB `dynamodb:PutItem` and `dynamodb:Scan` on `arn:aws:dynamodb:<region>:<account-id>:table/<table>`.
   - SNS `sns:Publish` on the specific configured topic only when SNS is enabled.
   - CloudWatch log permissions needed by the Elastic Beanstalk log-streaming agent. Prefer the AWS-managed Elastic Beanstalk service role and instance-profile policies for platform operations, then add only the application permissions above to the instance role.
4. Configure the instance profile as the environment's EC2 instance profile. Do not define `AWS_ACCESS_KEY_ID` or `AWS_SECRET_ACCESS_KEY`; boto3 obtains temporary credentials from the role.

The application’s S3 workflow stores the uploaded CSV and updates `datasets/active.json`. Resetting the active dataset clears the pointer but does not delete retained S3 objects. Analysis history is stored in DynamoDB; it is not retained by this feature in local mode. SNS remains inactive unless its topic ARN is set.

## Elastic Beanstalk deployment preparation

The repository includes a `Procfile` that starts `app:app` with Gunicorn (one worker and four threads), and an Elastic Beanstalk CloudWatch log-streaming configuration with seven-day retention. `app.py` does not enable Flask debug mode. `requirements.txt` contains the production dependencies. No AWS resources are created by running the local application or test suite.

Deployment checklist:

1. Choose a supported Elastic Beanstalk Python platform and a region that also contains the S3 bucket and DynamoDB table. Use a single-instance environment without a load balancer for the lowest initial infrastructure cost, and review current regional/platform pricing before creating anything.
2. Before deploying, create/configure the resources and instance profile listed above. Enter `SOLARGUARD_MODE=aws`, `AWS_REGION`, `SOLARGUARD_S3_BUCKET`, `SOLARGUARD_DYNAMODB_TABLE`, `SECRET_KEY`, `SOLARGUARD_AUTH_USERNAME`, and `SOLARGUARD_PASSWORD_HASH` in Elastic Beanstalk environment properties. Add the SNS ARN only if notifications are intended.
3. Configure HTTPS before exposing the app. AWS-mode session cookies are Secure and will not be sent over plain HTTP. A single-instance environment does not provide an Application Load Balancer TLS listener; arrange TLS termination for the single instance (for example, with a separately managed HTTPS reverse proxy) or choose a load-balanced HTTPS setup and account for its additional cost. Do not work around this by disabling Secure cookies in AWS mode.
4. Deploy the application bundle through the Elastic Beanstalk console or EB CLI. Confirm the application starts and that `/health` returns HTTP 200 through the intended HTTPS URL. Then verify login, upload, active CSV analysis, Predictions history, reset, and the relevant CloudWatch logs using a non-sensitive test CSV.
5. Keep a known-good application version available. For rollback, select the last known-good version in Elastic Beanstalk and redeploy it; verify `/health` and login afterward. Review S3/DynamoDB data separately because application-version rollback does not roll back uploaded objects or analysis records.

This repository has not been deployed to or tested against real AWS resources. Verify TLS termination, IAM access, CloudWatch log delivery, and AWS service behavior in the target account before treating a deployment as production-ready. A public deployment needs a deliberate cost review and operational monitoring; a single EC2 instance has no high availability.
