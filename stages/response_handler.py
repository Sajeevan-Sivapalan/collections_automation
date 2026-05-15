"""
Stage 4: For each invoice, check for customer email reply thread(s).
If found, use Gemini to classify and summarise them.

When multiple Gmail messages exist for the same invoice (same or linked thread),
they are sorted by ``internalDate`` (oldest first), merged into one plain-text
context for the model with the **latest** message marked as primary, and earlier
bodies preserved as supporting context (assessment §4).

Gmail API integration:
- In TEST_MODE: calls ``get_mock_replies()`` from mock_gmail_data.py (chronological)
- In production: ``fetch_gmail_replies`` stub returns [] until a real list+get flow exists

Gemini classification output schema:
{
  "classification": one of [
    "payment_promised",
    "payment_made",
    "dispute_query",
    "request_copy",
    "out_of_office",
    "no_meaningful_response",
    "partial_payment"
  ],
  "summary": "one sentence business-friendly summary",
  "promised_date": "2026-05-20" or null,
  "human_review": true or false,
  "reason": "one sentence explaining the human_review decision"
}
"""

import base64
import json
import logging
import re
import time
from typing import Any

import google.generativeai as genai
import pandas as pd

from config import (
    GEMINI_API_KEY,
    GEMINI_MAX_RETRIES,
    GEMINI_MIN_INTERVAL_SEC,
    GEMINI_MODEL,
    GEMINI_RETRY_BASE_DELAY_SEC,
    TEST_MODE,
)
from mock_gmail_data import get_mock_replies
from stages.gemini_circuit_breaker import gemini_retry_transient

logger = logging.getLogger(__name__)

_CLASSIFICATION_CHOICES = [
    "payment_promised",
    "payment_made",
    "dispute_query",
    "request_copy",
    "out_of_office",
    "no_meaningful_response",
    "partial_payment",
]


def _decode_gmail_body(message: dict) -> str:
    """Decode the Gmail API payload body from base64url."""
    raw = message.get("payload", {}).get("body", {}).get("data")
    if not raw:
        return ""
    padded = raw + "=" * (-len(raw) % 4)
    try:
        return base64.urlsafe_b64decode(padded).decode("utf-8")
    except (ValueError, UnicodeDecodeError) as exc:
        logger.warning(f"Body decode failed: {exc}")
        return ""


def _gmail_header(message: dict, header_name: str) -> str:
    """Return the first matching MIME header value from a Gmail message resource."""
    headers = message.get("payload", {}).get("headers", [])
    for header in headers:
        if header.get("name", "").lower() == header_name.lower():
            return str(header.get("value", ""))
    return ""


def _internal_date_ms(message: dict) -> int:
    """Gmail ``internalDate`` as int milliseconds for stable chronological sort."""
    raw = message.get("internalDate", "0")
    try:
        return int(str(raw))
    except ValueError:
        return 0


def sort_gmail_messages_chronological(messages: list[dict]) -> list[dict]:
    """
    Sort Gmail message resources oldest → newest using ``internalDate``.

    Parameters
    ----------
    messages : list[dict]
        Message dicts from ``messages().get`` (or mock equivalents).

    Returns
    -------
    list[dict]
        New sorted list (input order is not mutated in place).
    """
    return sorted(messages, key=_internal_date_ms)


def merge_customer_thread_for_classification(messages: list[dict]) -> str:
    """
    Build one plain-text block for Gemini: older replies for context, latest marked PRIMARY.

    Parameters
    ----------
    messages : list[dict]
        Gmail-shaped messages; should already be sorted oldest → newest.

    Returns
    -------
    str
        Merged thread text (single message returns decoded body only).
    """
    if not messages:
        return ""

    ordered = sort_gmail_messages_chronological(messages)
    if len(ordered) == 1:
        return _decode_gmail_body(ordered[0])

    thread_id = str(ordered[0].get("threadId", "unknown"))
    parts: list[str] = [
        f"[Customer email thread: {len(ordered)} message(s), threadId={thread_id}]",
        "Earlier sections are supporting context only.",
        'The section titled "PRIMARY — Latest customer reply" is authoritative for intent, '
        "classification, and any promised payment date.\n",
    ]

    n = len(ordered)
    for i, msg in enumerate(ordered):
        date_h = _gmail_header(msg, "Date")
        is_last = i == n - 1
        label = "PRIMARY — Latest customer reply" if is_last else f"Earlier customer reply ({i + 1} of {n})"
        parts.append(f"--- {label} | Date: {date_h} | id={msg.get('id')} ---")
        parts.append(_decode_gmail_body(msg))
        parts.append("")

    return "\n".join(parts).strip()


def fetch_gmail_replies(doc_number: str, customer_email: str) -> list[dict]:
    """
    Production Gmail lookup: list matching messages, fetch full resources, sort.

    Not implemented here. A full implementation would typically:
    - ``users().messages().list(userId='me', q=...)`` scoped by customer and invoice,
    - ``users().messages().get(..., format='full')`` for each id,
    - sort results by ``internalDate`` ascending (oldest first) for merge/classification.

    Parameters
    ----------
    doc_number : str
        Invoice document number.
    customer_email : str
        Customer ``From`` address used in the search query.

    Returns
    -------
    list[dict]
        Empty list until integrated.
    """
    logger.warning(
        "Real Gmail API is not implemented; returning no replies. "
        f"(doc_number={doc_number}, customer_email={customer_email})"
    )
    return []


def fetch_customer_replies(doc_number: str, customer_email: str) -> list[dict]:
    """
    Return all Gmail message resources for customer replies on this invoice, oldest first.

    Parameters
    ----------
    doc_number : str
        Invoice document number.
    customer_email : str
        Customer email address.

    Returns
    -------
    list[dict]
        Chronologically sorted message dicts (may be empty).
    """
    if TEST_MODE:
        return get_mock_replies(doc_number, customer_email)
    return fetch_gmail_replies(doc_number, customer_email)


def _strip_json_fences(text: str) -> str:
    """Remove optional ```json code fences from model output."""
    s = text.strip()
    if s.startswith("```"):
        s = re.sub(r"^```(?:json)?\s*", "", s, flags=re.IGNORECASE | re.MULTILINE)
        s = re.sub(r"\s*```\s*$", "", s, flags=re.MULTILINE)
    return s.strip()


def _classify_with_gemini(
    invoice_number: str,
    customer_name: str,
    email_body: str,
    *,
    message_count: int,
) -> dict[str, Any]:
    """
    Call Gemini to classify customer email (possibly a merged thread). After the API call,
    waits ``GEMINI_MIN_INTERVAL_SEC`` (see ``config``).

    Returns
    -------
    dict
        Parsed JSON fields from the model.
    """
    if not GEMINI_API_KEY:
        raise ValueError("GEMINI_API_KEY is not set")

    genai.configure(api_key=GEMINI_API_KEY)
    model = genai.GenerativeModel(GEMINI_MODEL)

    thread_rules = ""
    if message_count > 1:
        thread_rules = (
            "\nThe customer text may contain multiple dated replies in one thread. "
            'Use only the section titled "PRIMARY — Latest customer reply" to decide '
            "classification, promised dates, and human_review. Treat earlier sections as "
            "background unless the latest message explicitly refers to them.\n"
        )

    prompt = f"""You are an accounts-receivable assistant.

Invoice context:
- Invoice number: {invoice_number}
- Customer name: {customer_name}
- Number of distinct customer email messages merged into the text below: {message_count}
{thread_rules}
Customer email (plain text; may be a single body or a merged thread):
---
{email_body}
---

Classify the email and respond with ONLY valid JSON (no markdown, no code fences).
Use exactly one value for "classification" from this list:
{json.dumps(_CLASSIFICATION_CHOICES)}

If you classify as "no_meaningful_response", set "human_review" to true when the text is
ambiguous, could plausibly relate to accounts payable, or a human should judge whether to
keep collecting. Set "human_review" to false only when the message is clearly unrelated
administrative noise with no plausible impact on collections.

Return a JSON object with these keys:
- "classification": one of the allowed strings
- "summary": one sentence, business-friendly
- "promised_date": ISO date string "YYYY-MM-DD" if the customer clearly promises a payment date, else null
- "human_review": boolean — true if a human should review before the next automated collection step
- "reason": one sentence explaining the human_review decision
"""

    def _do_generate():
        return model.generate_content(prompt)

    try:
        response = gemini_retry_transient(
            _do_generate,
            max_attempts=GEMINI_MAX_RETRIES,
            base_delay_sec=GEMINI_RETRY_BASE_DELAY_SEC,
            operation_name=f"Gemini classify {invoice_number}",
        )
    finally:
        time.sleep(GEMINI_MIN_INTERVAL_SEC)

    raw_text = (response.text or "").strip()
    cleaned = _strip_json_fences(raw_text)
    return json.loads(cleaned)


def process_replies(bucket_df: pd.DataFrame, bucket_name: str) -> pd.DataFrame:
    """
    Takes a bucket DataFrame, adds columns:
      reply_found (bool)
      reply_body (str or None)
      classification (str or None)
      classification_summary (str or None)
      promised_date (str or None)
      human_review_ai (bool)
      ai_reason (str or None)
      classification_failed (bool)

    ``reply_body`` stores the merged thread text passed to Gemini (audit trail).

    Returns the enriched DataFrame.
    """
    if bucket_df.empty:
        logger.info(f"process_replies(bucket={bucket_name!r}): empty DataFrame - nothing to do")
        return bucket_df.assign(
            reply_found=False,
            reply_body=None,
            classification=None,
            classification_summary=None,
            promised_date=None,
            human_review_ai=False,
            ai_reason=None,
            classification_failed=False,
        )

    out_rows: list[dict[str, Any]] = []

    logger.info(f"process_replies: bucket={bucket_name!r}, {len(bucket_df)} row(s)")

    for _, row in bucket_df.iterrows():
        doc = str(row["document_number"])
        cust_email = str(row["customer_email"])
        cust_name = str(row["customer_name"])

        messages = sort_gmail_messages_chronological(fetch_customer_replies(doc, cust_email))
        if not messages:
            logger.info(
                f"{doc} | {cust_name} | bucket={bucket_name} | No customer reply thread - "
                "skip Gemini classification"
            )
            out_rows.append(
                {
                    **row.to_dict(),
                    "reply_found": False,
                    "reply_body": None,
                    "classification": None,
                    "classification_summary": None,
                    "promised_date": None,
                    "human_review_ai": False,
                    "ai_reason": None,
                    "classification_failed": False,
                }
            )
            continue

        merged_body = merge_customer_thread_for_classification(messages)
        logger.info(
            f"{doc} | {cust_name} | bucket={bucket_name} | {len(messages)} reply message(s) - "
            f"calling Gemini ({GEMINI_MODEL}) for classification"
        )
        base = {
            **row.to_dict(),
            "reply_found": True,
            "reply_body": merged_body,
            "classification": None,
            "classification_summary": None,
            "promised_date": None,
            "human_review_ai": True,
            "ai_reason": None,
            "classification_failed": False,
        }

        try:
            parsed = _classify_with_gemini(
                doc,
                cust_name,
                merged_body,
                message_count=len(messages),
            )
            cls = parsed.get("classification")
            if cls not in _CLASSIFICATION_CHOICES:
                raise ValueError(f"Invalid classification from model: {cls!r}")
            base["classification"] = cls
            base["classification_summary"] = parsed.get("summary")
            base["promised_date"] = parsed.get("promised_date")
            base["human_review_ai"] = bool(parsed.get("human_review", True))
            base["ai_reason"] = parsed.get("reason")
            summ = base.get("classification_summary") or ""
            summ_short = (str(summ)[:120] + "...") if len(str(summ)) > 120 else str(summ)
            logger.info(
                f"{doc} | {cust_name} | bucket={bucket_name} | Gemini classification OK: "
                f"{cls!r} | human_review_ai={base['human_review_ai']} | summary={summ_short!r}"
            )
        except Exception as exc:
            logger.exception(f"{doc} | {cust_name} | {bucket_name} | Gemini classification failed: {exc}")
            logger.warning(
                f"{doc} | {cust_name} | bucket={bucket_name} | Continuing with classification_failed=True"
            )
            base["classification_failed"] = True
            base["classification"] = None
            base["classification_summary"] = None
            base["promised_date"] = None
            base["human_review_ai"] = True
            base["ai_reason"] = f"Classification error: {exc}"

        out_rows.append(base)

    return pd.DataFrame(out_rows)
