"""Environment-backed Flask configuration for local and AWS deployments."""

import os
import secrets


def load_config() -> dict:
    """Return Flask settings without introducing credentials in source code."""
    mode = os.getenv("SOLARGUARD_MODE", "local").strip().lower()
    if mode not in {"local", "aws"}:
        raise RuntimeError("SOLARGUARD_MODE must be either 'local' or 'aws'.")

    secret_key = os.getenv("SECRET_KEY") or os.getenv("SOLARGUARD_SECRET_KEY")
    username = os.getenv("SOLARGUARD_AUTH_USERNAME", "").strip()
    password_hash = os.getenv("SOLARGUARD_PASSWORD_HASH", "").strip()
    if bool(username) != bool(password_hash):
        raise RuntimeError(
            "Set both SOLARGUARD_AUTH_USERNAME and SOLARGUARD_PASSWORD_HASH."
        )

    if mode == "aws":
        missing = []
        if not secret_key:
            missing.append("SECRET_KEY")
        if not username:
            missing.extend([
                "SOLARGUARD_AUTH_USERNAME",
                "SOLARGUARD_PASSWORD_HASH",
            ])
        if not os.getenv("SOLARGUARD_S3_BUCKET"):
            missing.append("SOLARGUARD_S3_BUCKET")
        if not os.getenv("SOLARGUARD_DYNAMODB_TABLE"):
            missing.append("SOLARGUARD_DYNAMODB_TABLE")
        if missing:
            raise RuntimeError(
                "Missing required AWS deployment settings: "
                + ", ".join(dict.fromkeys(missing))
            )

    if not secret_key:
        secret_key = secrets.token_hex(32)

    return {
        "SECRET_KEY": secret_key,
        "SOLARGUARD_MODE": mode,
        "AUTH_USERNAME": username,
        "AUTH_PASSWORD_HASH": password_hash,
        "AUTH_CONFIGURED": bool(username and password_hash),
        "SESSION_COOKIE_HTTPONLY": True,
        "SESSION_COOKIE_SAMESITE": "Lax",
        "SESSION_COOKIE_SECURE": (
            True if mode == "aws" else
            os.getenv("SOLARGUARD_COOKIE_SECURE", "false").strip().lower()
            in {"1", "true", "yes", "on"}
        ),
        "PERMANENT_SESSION_LIFETIME": 60 * 60 * 8,
        "MAX_CONTENT_LENGTH": 10 * 1024 * 1024,
    }