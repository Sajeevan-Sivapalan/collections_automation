"""
Stage 6: Generate collection reminder emails using Gemini.

Tone per stage:
- initial:    polite and friendly, assume good faith
- first:      firm but courteous, reference previous reminder
- second:     more direct, clearly state consequences
- third:      urgent and serious, final notice before escalation
- escalation: formal, firm, explicitly state this is final notice before
              legal/credit action, do not threaten — state facts only

Gemini prompt must include:
- Customer name
- Invoice number
- Invoice amount (formatted as currency)
- Due date (formatted as readable date)
- Reminder stage label
- Context note from reply summary (if human_review = True and reply exists)

Output schema:
{
  "subject": "email subject line",
  "body": "full email body text, plain text, professional sign-off included"
}

In TEST_MODE:
- Do NOT call smtplib
- Write the email to outputs/drafts/<doc_number>_<stage>.json
- Log: [TEST MODE] Would send to <email> — saved to drafts/

In production mode (TEST_MODE = False):
- Send via smtplib.SMTP_SSL
- Log: Sent to <email>

If human_review_final = True:
- Always write to drafts, regardless of TEST_MODE
- Add a "DRAFT — AWAITING REVIEW" banner at top of email body
- Log: DRAFT saved for human review

Final action column values: 'sent', 'drafted', 'ignored', 'failed'
(``ignored`` is used in ``action_log`` for invoices outside the reminder window; the same
cohort is exported as ``outputs/ignored.csv``.)
"""

import json
import logging
import os
import re
import smtplib
import time
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import google.generativeai as genai
import pandas as pd

from config import (
    DRAFTS_DIR,
    GEMINI_API_KEY,
    GEMINI_MAX_RETRIES,
    GEMINI_MIN_INTERVAL_SEC,
    GEMINI_MODEL,
    GEMINI_RETRY_BASE_DELAY_SEC,
    SENDER_EMAIL,
    SENDER_NAME,
    SMTP_MAX_RETRIES,
    SMTP_RETRY_BASE_DELAY_SEC,
    TEST_MODE,
)
from stages.gemini_circuit_breaker import gemini_retry_transient
from stages.retry_utils import retry_transient

logger = logging.getLogger(__name__)

_STAGE_LABELS = {
    "initial": "Initial Reminder",
    "first": "1st Reminder",
    "second": "2nd Reminder",
    "third": "3rd Reminder",
    "escalation": "Escalation / Final Notice",
}

_STAGE_TONE = {
    "initial": "polite and friendly; assume good faith",
    "first": "firm but courteous; reference that a previous reminder was sent",
    "second": "more direct; clearly state consequences of continued non-payment",
    "third": "urgent and serious; this is the final notice before escalation",
    "escalation": (
        "formal and firm; state this is final notice before legal or credit action. "
        "State facts only — do not threaten."
    ),
}

_DRAFT_BANNER = "DRAFT — AWAITING REVIEW\n" + ("=" * 50) + "\n\n"


def _cell_str(value: Any) -> str:
    """Convert a DataFrame cell to a CSV-safe string; blanks for missing values."""
    if value is None:
        return ""
    if isinstance(value, float) and pd.isna(value):
        return ""
    s = str(value).strip()
    return "" if s.lower() == "nan" else s


def _strip_json_fences(text: str) -> str:
    s = text.strip()
    if s.startswith("```"):
        s = re.sub(r"^```(?:json)?\s*", "", s, flags=re.IGNORECASE | re.MULTILINE)
        s = re.sub(r"\s*```\s*$", "", s, flags=re.MULTILINE)
    return s.strip()


def _format_currency(amount: float) -> str:
    return f"${float(amount):,.2f}"


def _format_due_date(value: Any) -> str:
    ts = pd.to_datetime(value)
    return ts.strftime("%d %B %Y")


def _generate_email_content(
    *,
    customer_name: str,
    document_number: str,
    invoice_amount: float,
    due_date: Any,
    bucket_name: str,
    context_note: str | None,
) -> dict[str, str]:
    """Call Gemini to produce subject/body JSON. Waits ``GEMINI_MIN_INTERVAL_SEC`` after the API call."""
    if not GEMINI_API_KEY:
        raise ValueError("GEMINI_API_KEY is not set")

    genai.configure(api_key=GEMINI_API_KEY)
    model = genai.GenerativeModel(GEMINI_MODEL)

    stage_label = _STAGE_LABELS[bucket_name]
    tone = _STAGE_TONE[bucket_name]

    context_block = ""
    if context_note:
        context_block = f"\nAdditional context from the customer's latest reply:\n{context_note}\n"

    prompt = f"""You write professional accounts-receivable collection emails.

Write one email for this situation:
- Customer name: {customer_name}
- Invoice number: {document_number}
- Invoice amount (use exactly this formatting in the email): {_format_currency(invoice_amount)}
- Due date: {_format_due_date(due_date)}
- Reminder stage: {stage_label}
- Required tone: {tone}
{context_block}

Return ONLY valid JSON (no markdown, no code fences) with exactly these keys:
- "subject": concise email subject line including the invoice number
- "body": full plain-text email body with a professional sign-off from "{SENDER_NAME}"

The email should be addressed to the customer and sent from our AR team perspective.
"""

    def _do_generate():
        return model.generate_content(prompt)

    try:
        response = gemini_retry_transient(
            _do_generate,
            max_attempts=GEMINI_MAX_RETRIES,
            base_delay_sec=GEMINI_RETRY_BASE_DELAY_SEC,
            operation_name=f"Gemini email {document_number}",
        )
    finally:
        time.sleep(GEMINI_MIN_INTERVAL_SEC)

    raw = (response.text or "").strip()
    cleaned = _strip_json_fences(raw)
    data = json.loads(cleaned)
    subject = str(data["subject"]).strip()
    body = str(data["body"]).strip()
    if not subject or not body:
        raise ValueError("Model returned empty subject or body")
    return {"subject": subject, "body": body}


def _write_draft_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def _send_smtp(to_email: str, subject: str, body: str) -> None:
    """Send a single plain-text email using SMTP_SSL and environment configuration."""
    host = os.environ.get("SMTP_HOST", "")
    if not host:
        raise RuntimeError("SMTP_HOST is not configured")

    port = int(os.environ.get("SMTP_PORT", "465"))
    user = os.environ.get("SMTP_USER", "")
    password = os.environ.get("SMTP_PASSWORD", "")

    def _attempt() -> None:
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = f"{SENDER_NAME} <{SENDER_EMAIL}>"
        msg["To"] = to_email
        msg.set_content(body)
        with smtplib.SMTP_SSL(host, port, timeout=60) as smtp:
            if user:
                smtp.login(user, password)
            smtp.send_message(msg)

    retry_transient(
        _attempt,
        max_attempts=SMTP_MAX_RETRIES,
        base_delay_sec=SMTP_RETRY_BASE_DELAY_SEC,
        operation_name=f"SMTP send to {to_email}",
    )


def generate_and_send_emails(decided_df: pd.DataFrame, bucket_name: str) -> list[dict[str, Any]]:
    """
    Generate (via Gemini) and send or draft reminder emails for each invoice row.

    Parameters
    ----------
    decided_df : pd.DataFrame
        Rows after ``apply_decision`` with final review flags.
    bucket_name : str
        One of: initial, first, second, third, escalation.

    Returns
    -------
    list[dict[str, Any]]
        Rows suitable for ``action_log.csv`` aggregation.
    """
    if decided_df.empty:
        return []

    logger.info(
        f"generate_and_send_emails: bucket={bucket_name!r}, {len(decided_df)} row(s) to process"
    )

    drafts_dir = Path(DRAFTS_DIR)
    drafts_dir.mkdir(parents=True, exist_ok=True)

    action_rows: list[dict[str, Any]] = []

    for _, row in decided_df.iterrows():
        doc = str(row["document_number"])
        customer = str(row["customer_name"])
        email_to = str(row["customer_email"])
        ts = datetime.now(timezone.utc).isoformat()

        base_log = {
            "doc_number": doc,
            "customer_name": customer,
            "customer_email": email_to,
            "invoice_amount": float(row["invoice_amount"]),
            "due_date": pd.to_datetime(row["due_date"]).date().isoformat(),
            "aging_days": int(row["aging_days"]),
            "bucket": bucket_name,
            "reply_found": bool(row.get("reply_found", False)),
            "classification": _cell_str(row.get("classification")),
            "summary": _cell_str(row.get("classification_summary")),
            "human_review_final": bool(row.get("human_review_final", False)),
            "review_reason": str(row.get("review_reason", "")),
            "action": "",
            "email_subject": "",
            "timestamp": ts,
        }

        context_note = None
        if bool(row.get("human_review_final", False)) and bool(row.get("reply_found", False)):
            summary = row.get("classification_summary")
            if summary is not None and str(summary).strip():
                context_note = str(summary).strip()

        try:
            logger.info(
                f"{doc} | {customer} | {bucket_name} | Calling Gemini ({GEMINI_MODEL}) "
                "to compose reminder email"
            )
            content = _generate_email_content(
                customer_name=customer,
                document_number=doc,
                invoice_amount=float(row["invoice_amount"]),
                due_date=row["due_date"],
                bucket_name=bucket_name,
                context_note=context_note,
            )
        except Exception as exc:
            logger.exception(f"{doc} | {customer} | {bucket_name} | Email generation failed: {exc}")
            base_log["action"] = "failed"
            base_log["email_subject"] = ""
            action_rows.append(base_log)
            continue

        subject = content["subject"]
        body = content["body"]
        base_log["email_subject"] = subject
        logger.info(
            f"{doc} | {customer} | {bucket_name} | Gemini email OK - subject={subject[:80]!r}"
            f"{'...' if len(subject) > 80 else ''}"
        )

        human_review = bool(row.get("human_review_final", False))
        draft_path = drafts_dir / f"{doc}_{bucket_name}.json"

        if human_review:
            final_body = f"{_DRAFT_BANNER}{body}"
            _write_draft_json(
                draft_path,
                {
                    "to": email_to,
                    "subject": subject,
                    "body": final_body,
                    "bucket": bucket_name,
                    "document_number": doc,
                    "human_review": True,
                },
            )
            base_log["action"] = "drafted"
            action_rows.append(base_log)
            cls = row.get("classification")
            cls_label = "customer reply" if cls is None or str(cls).strip() == "" else str(cls)
            logger.info(
                f"{doc} | {customer} | {bucket_name} | DRAFT saved — {cls_label} reply requires human review"
            )
            continue

        if TEST_MODE:
            _write_draft_json(
                draft_path,
                {
                    "to": email_to,
                    "subject": subject,
                    "body": body,
                    "bucket": bucket_name,
                    "document_number": doc,
                    "human_review": False,
                    "simulated_send": True,
                },
            )
            base_log["action"] = "sent"
            action_rows.append(base_log)
            stage_human = _STAGE_LABELS[bucket_name]
            logger.info(
                f"{doc} | {customer} | {bucket_name} | [TEST MODE] Would send {stage_human} to {email_to} — saved to drafts/"
            )
            continue

        try:
            _send_smtp(email_to, subject, body)
        except Exception as exc:
            logger.exception(f"{doc} | {customer} | {bucket_name} | SMTP send failed: {exc}")
            base_log["action"] = "failed"
            base_log["email_subject"] = subject
            action_rows.append(base_log)
            continue

        base_log["action"] = "sent"
        action_rows.append(base_log)
        logger.info(f"{doc} | {customer} | {bucket_name} | Sent to {email_to}")

    return action_rows
