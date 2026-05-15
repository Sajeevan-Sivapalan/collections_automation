# AR Collections Automation (Assessment)

Python pipeline that ingests an accounts-receivable Excel extract, buckets overdue invoices by aging rules, simulates Gmail reply discovery, classifies customer replies with Google Gemini, decides whether to auto-send or draft for human review, simulates outbound email in `TEST_MODE`, and writes CSV outputs plus a full audit log.

## Setup

1. Use Python 3.11 or newer.

2. Create and activate a virtual environment (recommended so dependencies stay isolated):

**Windows (PowerShell)** — from the project root (`collections_automation`):

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

If execution policy blocks activation, run once: `Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser`.

**Windows (Command Prompt)**:

```bat
python -m venv .venv
.venv\Scripts\activate.bat
```

**macOS / Linux**:

```bash
python3 -m venv .venv
source .venv/bin/activate
```

3. Install dependencies (with the venv activated):

```bash
pip install -r requirements.txt
```

4. (Optional) Install dev dependencies and run tests:

```bash
pip install -r requirements-dev.txt
python -m pytest
```

5. Keep the workbook at `docs/synthetic_customer_ar_data.xlsx` (see `EXCEL_FILE` in `config.py`). It must contain sheet `AR_Data` with the columns described in the project brief.

6. Set your Gemini API key (required for classification and email generation on actionable buckets).

   **Option A — `.env` file (recommended):** Copy `.env.example` to `.env` in the project root and set `GEMINI_API_KEY=...`. Optionally set `GEMINI_MODEL` if the default model is not available for your API key (see Troubleshooting below). With `python-dotenv` installed (included in `requirements.txt`), `config.py` loads `.env` automatically when you import the app or run `python main.py`. Values already in the shell are not overridden.

   **Option B — shell only:**

```bash
# Windows PowerShell
$env:GEMINI_API_KEY = "your-key-here"

# macOS / Linux
export GEMINI_API_KEY="your-key-here"
```

## How to run

Activate the virtual environment if you use one (see Setup), then from the project root:

```bash
python main.py
```

Logging goes to the console and to `collections_run.log`.

## Web upload (React + FastAPI)

Upload an AR Excel file from the browser; `web_api.py` stores it under `uploads/<id>/` and runs the **full pipeline** (same as `python main.py`): preprocess, buckets, Gemini classification, and email/drafts.

**Backend** (from project root, venv activated):

```bash
pip install -r requirements.txt
python web_api.py
```

`python web_api.py` starts uvicorn with **reload excludes** for `outputs/`, `uploads/`, and `*.log` so you do not get endless `1 change detected` lines (those happen when `--reload` watches files the API itself writes).

Prefer **`python web_api.py`** so logging config (pipeline + HTTP + file) is applied correctly.

If you use the `uvicorn` CLI directly, pass the same log config and reload excludes (PowerShell example):

```powershell
uvicorn web_api:app --reload --host 0.0.0.0 --port 8000 --log-level info `
  --reload-exclude "outputs/*" --reload-exclude "uploads/*" --reload-exclude "*.log"
```

Note: bare `uvicorn --reload` without excludes may hide pipeline logs behind reload spam; use `python web_api.py`.

Pipeline logs (preprocess, bucket CSVs) use the same format as `main.py` and go to the **terminal** and **`collections_run.log`** (append mode for API runs).

**Frontend** (separate terminal):

```bash
cd frontend
npm install
npm run dev
```

Open **http://localhost:5173**. Vite proxies `/api` to port 8000. Use **Upload & run pipeline** (`POST /api/upload-and-process`). Large files can take many minutes (Gemini per invoice); keep the browser tab open.

Outputs: bucket CSVs + `outputs/action_log.csv` + `outputs/action_log_journal.jsonl` + drafts under `outputs/drafts/`.

Optional env: `UPLOAD_DIR`, `CORS_ORIGINS`.

**Troubleshooting Gemini**

- **`404` / model not found:** Google changes valid model ids. This repo defaults to `gemini-2.0-flash` in `config.py`. Override with `GEMINI_MODEL` in `.env` using a name from the [official model list](https://ai.google.dev/gemini-api/docs/models).
- **`429` / quota:** Free-tier limits (RPM/RPD, tokens per minute) are easy to hit on large runs. The pipeline waits **`GEMINI_MIN_INTERVAL_SEC`** (default 6s) after each Gemini call and, on 429, backs off using Google’s **“Please retry in Xs”** hint when present. If the message shows **`limit: 0`** or 429s never clear, enable **billing** for the API key in [Google AI Studio](https://aistudio.google.com/) or wait for the **daily** quota reset. Raise `GEMINI_MIN_INTERVAL_SEC` (e.g. `12`–`15`) in `.env` to slow the run further.

## Not missing email outcomes (reliability)

1. **Append-only journal** — Each invoice is written to `outputs/action_log_journal.jsonl` as soon as processing finishes for that row, with a `pipeline_run_id` for the whole run.

2. **Incremental `action_log.csv`** — After each invoice (and each ignored row), `outputs/action_log.csv` is **rewritten** from all rows accumulated so far. If the process stops early, the CSV still matches the journal up to the last completed row (same columns as a full run).

3. **Resume from journal (default)** — `RESUME_FROM_JOURNAL` in `config.py` (default `1`; set `RESUME_FROM_JOURNAL=0` in `.env` to disable) scans the journal at startup. For each `(doc_number, bucket)`, if the **latest** matching line has action `sent` or `drafted` (actionable buckets) or `ignored` (ignored bucket), that row is **skipped** for Gemini/SMTP and replayed into `action_log.csv` only (current sheet values refresh customer/amount/dates). **`failed` is not skipped** so you can retry after fixing the error. Skipped rows do **not** get a second journal append.

4. **Review `action=failed`** — Rows in `action_log.csv` (or the journal) with `failed` usually mean missing `GEMINI_API_KEY`, generation errors, or SMTP issues. Fix the cause and re-run; consider tracking `doc_number` so you do not skip those customers.

5. **Drafts are not automatic sends** — `human_review_final=True` always produces a JSON draft under `outputs/drafts/` and does not send. Process those drafts in your mail client or workflow so those customers are not “missed.”

6. **`TEST_MODE`** — While `TEST_MODE` is `True`, no real SMTP send occurs; “sent” means a simulated send (draft JSON written). Turn it off only when SMTP is configured and you intend real delivery.

7. **SMTP retries** — Transient mail errors are retried (`SMTP_MAX_RETRIES` / `SMTP_RETRY_BASE_DELAY_SEC` in `config.py`). Persistent failures remain `failed` in the log.

8. **Full reprocess** — Set `RESUME_FROM_JOURNAL=0`, or archive/delete `outputs/action_log_journal.jsonl`, if you need every row to run through Gemini again (for example after changing prompts). Be cautious in production: disabling resume can produce duplicate real sends for the same reminder stage.

## Output files

| Path | Purpose |
|------|---------|
| `outputs/initial_reminder.csv` … `outputs/escalation.csv`, `outputs/ignored.csv` | Snapshot of each aging bucket after preprocessing |
| `outputs/action_log.csv` | One row per invoice (same schema as the journal row without `pipeline_run_id`); **rewritten after each completed row** so partial runs still have a current file |
| `outputs/action_log_journal.jsonl` | Append-only JSON line per invoice as soon as the outcome is known; each line includes `pipeline_run_id` |
| `outputs/drafts/*.json` | Draft or simulated-send email payloads (plain JSON: subject, body, metadata) |
| `collections_run.log` | Timestamped pipeline log; invoice lines include document number and customer |

## Switching from `TEST_MODE` to production email

1. Edit `config.py`: set `TEST_MODE = False`.
2. Configure SMTP via environment variables used by `stages/email_generator.py`:

   - `SMTP_HOST` (required)
   - `SMTP_PORT` (default `465`)
   - `SMTP_USER` / `SMTP_PASSWORD` if your provider requires authentication

3. Ensure `GEMINI_API_KEY` remains set.

When `TEST_MODE` is `False` and `human_review_final` is `False`, messages are sent with `smtplib.SMTP_SSL`. When `human_review_final` is `True`, a draft JSON file is always written and no automatic send occurs.

## Assumptions documented

- **Prefixes:** Rows whose `Document Number` does not start with `INV-` are dropped (e.g. `CRD-`, `DEB-` credit/debit memos).
- **Aging gaps:** Only aging days `4`, `6`, `8`, `10`, and `>10` trigger reminder or escalation buckets. Other positive values (for example `5`, `7`, `9`) are routed to the **`ignored`** bucket for this run; values `11` and above go to **escalation** because they satisfy `>10`.
- **Excel serial dates:** `Issue Date` and `Due Date` accept Excel day serials (`origin='1899-12-30'`) or native Excel datetimes; rows with NaT after conversion are dropped with a warning.
- **Mock Gmail:** In `TEST_MODE`, `get_mock_replies` returns chronologically sorted Gmail-shaped messages (including a two-message thread for `INV-2026-10001`); `response_handler` merges threads for classification with the latest message marked PRIMARY.
- **No meaningful reply:** For `no_meaningful_response`, human review follows the model's `human_review` output (ambiguous → review; clearly unrelated → continue), defaulting to review if the flag is missing.
- **Ignored bucket:** Invoices outside the reminder cadence appear in `outputs/ignored.csv`; `action_log.csv` uses `bucket=ignored` and `action=ignored` for those rows.
- **Retries:** Gemini calls and SMTP sends use exponential backoff on transient errors (`GEMINI_MAX_RETRIES`, `GEMINI_RETRY_BASE_DELAY_SEC`, `SMTP_MAX_RETRIES`, `SMTP_RETRY_BASE_DELAY_SEC` in `config.py`, overridable via environment — see `.env.example`).
- **Failures:** Classification or email generation errors still default to human review or `failed` in the action log (draft rather than send when in doubt).

## Project layout

See the brief for the intended tree: `main.py`, `config.py`, `mock_gmail_data.py`, `stages/*.py`, `outputs/`, `requirements.txt`, and this `README.md`.
