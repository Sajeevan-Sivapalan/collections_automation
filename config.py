"""
Central configuration for the AR collections automation pipeline.

Paths and feature flags are defined here so other modules avoid hardcoded
locations. Set ``GEMINI_API_KEY`` in the environment or in a ``.env`` file at
the project root (loaded automatically when ``python-dotenv`` is installed).
"""

import os
from pathlib import Path

_ROOT = Path(__file__).resolve().parent
_ENV_PATH = _ROOT / ".env"

try:
    from dotenv import load_dotenv

    load_dotenv(_ENV_PATH, override=False)
except ImportError:
    pass

TEST_MODE = True  # Never sends real emails when True
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
# Model id must match the Gemini API (see https://ai.google.dev/gemini-api/docs/models).
# Legacy names like gemini-1.5-flash often return 404 on current API versions.
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.0-flash").strip()
EXCEL_FILE = "docs/synthetic_customer_ar_data.xlsx"
SHEET_NAME = "AR_Data"
OUTPUT_DIR = "outputs"
DRAFTS_DIR = "outputs/drafts"
LOG_FILE = "collections_run.log"
ACTION_LOG_JOURNAL = "outputs/action_log_journal.jsonl"
# If true, skip (doc_number, bucket) already logged in the journal as sent/drafted (actionable)
# or ignored (ignored bucket). Failed rows are always re-run. Set to 0 for a full reprocess.
_RESUME_RAW = os.environ.get("RESUME_FROM_JOURNAL", "1").strip().lower()
RESUME_FROM_JOURNAL = _RESUME_RAW not in ("0", "false", "no", "off")

SENDER_EMAIL = "ar@yourcompany.example.com"
SENDER_NAME = "Accounts Receivable Team"

# Gemini pacing (free tier has low RPM/RPD — increase if you see 429 ResourceExhausted)
GEMINI_MIN_INTERVAL_SEC = float(os.environ.get("GEMINI_MIN_INTERVAL_SEC", "6.0"))

# Retries for transient Gemini / network errors (see stages/retry_utils.py)
GEMINI_MAX_RETRIES = int(os.environ.get("GEMINI_MAX_RETRIES", "6"))
GEMINI_RETRY_BASE_DELAY_SEC = float(os.environ.get("GEMINI_RETRY_BASE_DELAY_SEC", "4.0"))

# Circuit breaker: after this many consecutive transient Gemini failures, fail fast
# until GEMINI_CIRCUIT_RECOVERY_SEC elapses (see stages/gemini_circuit_breaker.py).
# Set to 0 to disable.
_GEMINI_CB_THRESH_RAW = os.environ.get("GEMINI_CIRCUIT_FAILURE_THRESHOLD", "5").strip()
GEMINI_CIRCUIT_FAILURE_THRESHOLD = max(0, int(_GEMINI_CB_THRESH_RAW))
GEMINI_CIRCUIT_RECOVERY_SEC = float(os.environ.get("GEMINI_CIRCUIT_RECOVERY_SEC", "120.0"))

# SMTP send retries (new connection each attempt in email_generator)
SMTP_MAX_RETRIES = int(os.environ.get("SMTP_MAX_RETRIES", "2"))
SMTP_RETRY_BASE_DELAY_SEC = float(os.environ.get("SMTP_RETRY_BASE_DELAY_SEC", "1.0"))
