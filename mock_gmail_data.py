"""
mock_gmail_data.py

Simulates the Google Gmail API response structure for customer email replies.

This file is used when config.TEST_MODE = True.
It replicates the exact JSON structure returned by:
  gmail.users().messages().get(userId='me', id=message_id, format='full')

Each mock reply is mapped to a real invoice from the dataset.

Reply scenarios covered (one per classification type):
  1. payment_promised    → INV-2026-10013  Delta Retail Inc        (100 days overdue)
  2. payment_made        → INV-2026-10001  Cedar Packaging Holdings (66 days overdue)
  3. dispute_query       → INV-2026-10004  Delta Supplies LLC       (103 days overdue)
  4. request_copy        → INV-2026-10051  Falcon Motors Ltd        (113 days overdue)
  5. out_of_office       → INV-2026-10037  Delta Supplies Group     (103 days overdue)
  6. no_meaningful_resp  → INV-2026-10030  Acorn Media Co.          (70 days overdue)
  7. partial_payment     → INV-2026-10041  Cedar Packaging Holdings (80 days overdue)
  8. two-reply thread    → INV-2026-10010  Lumen Retail LLC         (latest = payment promise)
  9. single reply        → INV-2026-10145  Ion Builders LLC         (request PDF copy)

All other invoices return an empty list from ``get_mock_replies`` (no replies).

``INV-2026-10001`` includes **two** messages in the same ``threadId`` (older acknowledgement,
then latest payment-already-made email) to exercise chronological ordering and thread merge
logic in ``response_handler``.

``INV-2026-10010`` (Lumen Retail LLC) adds **two** replies in one thread: a vague earlier note,
then a **latest** message with an explicit payment date for INV-2026-10010 (check that
classification follows **PRIMARY — Latest**).

``INV-2026-10145`` (Ion Builders LLC) has **one** mock reply only (request PDF copy).

Real Gmail API reference:
  https://developers.google.com/gmail/api/reference/rest/v1/users.messages#Message
"""

import base64

__all__ = ["get_mock_reply", "get_mock_replies"]


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _encode_body(text: str) -> str:
    """Encode plain text email body to base64url as Gmail API returns it."""
    return base64.urlsafe_b64encode(text.encode("utf-8")).decode("utf-8")


def _build_message(
    message_id: str,
    thread_id: str,
    from_name: str,
    from_email: str,
    to_email: str,
    subject: str,
    date_str: str,
    body_text: str,
    internal_date_ms: str,
    label_ids: list[str] = None,
) -> dict:
    """
    Build a Gmail API message resource dict that exactly mirrors
    what gmail.users().messages().get(format='full') returns.

    The real API always returns:
      - id and threadId as hex strings
      - labelIds as a list of strings
      - snippet as first ~200 chars of body (plain text)
      - payload.headers as list of {name, value} dicts
      - payload.mimeType as 'text/plain' for simple messages
      - payload.body.data as base64url-encoded body text
      - internalDate as Unix timestamp in milliseconds as a string
    """
    if label_ids is None:
        label_ids = ["INBOX"]

    encoded_body = _encode_body(body_text)
    snippet = body_text[:200].replace("\n", " ").strip()

    return {
        "id": message_id,
        "threadId": thread_id,
        "labelIds": label_ids,
        "snippet": snippet,
        "historyId": "1234567",
        "internalDate": internal_date_ms,
        "sizeEstimate": len(body_text),
        "payload": {
            "partId": "",
            "mimeType": "text/plain",
            "filename": "",
            "headers": [
                {"name": "Delivered-To", "value": to_email},
                {"name": "From", "value": f"{from_name} <{from_email}>"},
                {"name": "To", "value": to_email},
                {"name": "Subject", "value": subject},
                {"name": "Date", "value": date_str},
                {"name": "Message-ID", "value": f"<{message_id}@mail.gmail.com>"},
                {"name": "Content-Type", "value": "text/plain; charset=UTF-8"},
            ],
            "body": {
                "size": len(body_text),
                "data": encoded_body,
            },
        },
    }


# ---------------------------------------------------------------------------
# Mock reply definitions — one per invoice / classification type
# ---------------------------------------------------------------------------

# 1. PAYMENT PROMISED
# Invoice: INV-2026-10013 | Delta Retail Inc | $15,311.73 | 100 days overdue
_REPLY_INV_10013 = _build_message(
    message_id="18f4a2b3c1d0e5a1",
    thread_id="18f4a2b3c1d0e5a1",
    from_name="Accounts Payable",
    from_email="ar@deltaretailinc.example.com",
    to_email="ar@yourcompany.example.com",
    subject="Re: Final Payment Reminder - INV-2026-10013",
    date_str="Wed, 13 May 2026 14:32:45 +0000",
    internal_date_ms="1747143165000",
    label_ids=["INBOX", "UNREAD"],
    body_text=(
        "Hi,\n\n"
        "Apologies for the delay on invoice INV-2026-10013.\n\n"
        "Our payment run is scheduled for this Friday 16th May 2026. "
        "The full amount of $15,311.73 will be included in that batch transfer. "
        "You should see it clear by end of day Monday 19th May at the latest.\n\n"
        "Please let us know if you need a remittance advice.\n\n"
        "Kind regards,\n"
        "Sarah Mitchell\n"
        "Accounts Payable\n"
        "Delta Retail Inc\n"
        "Tel: +1 (555) 234-5678"
    ),
)

# 2. PAYMENT MADE (customer claims already paid) — two replies in one thread
# Invoice: INV-2026-10001 | Cedar Packaging Holdings | $8,609.00 | 66 days overdue
_THREAD_INV_10001 = "thread-cph-inv10001"

_REPLY_INV_10001_EARLIER = _build_message(
    message_id="18f4a2b3c1d0e5b0",
    thread_id=_THREAD_INV_10001,
    from_name="Finance Team",
    from_email="ar@cedarpackagingholdings.example.com",
    to_email="ar@yourcompany.example.com",
    subject="Re: Payment Reminder - INV-2026-10001",
    date_str="Mon, 11 May 2026 11:08:00 +0000",
    internal_date_ms="1746961680000",
    label_ids=["INBOX"],
    body_text=(
        "Hello,\n\n"
        "We acknowledge your reminder regarding INV-2026-10001. Our treasury team is "
        "reconciling this item against March bank statements and will respond with "
        "payment confirmation or supporting documentation by end of this week.\n\n"
        "Regards,\n"
        "James Okoye\n"
        "Finance Manager\n"
        "Cedar Packaging Holdings"
    ),
)

_REPLY_INV_10001 = _build_message(
    message_id="18f4a2b3c1d0e5b2",
    thread_id=_THREAD_INV_10001,
    from_name="Finance Team",
    from_email="ar@cedarpackagingholdings.example.com",
    to_email="ar@yourcompany.example.com",
    subject="Re: Payment Reminder - INV-2026-10001",
    date_str="Thu, 14 May 2026 09:15:22 +0000",
    internal_date_ms="1747217722000",
    label_ids=["INBOX"],
    body_text=(
        "Good morning,\n\n"
        "We are surprised to receive this reminder as we processed payment for "
        "INV-2026-10001 on 28th March 2026 via bank transfer (reference: BACS-CPH-20260328-001). "
        "The amount of $8,609.00 should have cleared into your account by 1st April 2026.\n\n"
        "Could you please check with your treasury team and confirm receipt? "
        "If there has been a misallocation we are happy to provide bank confirmation.\n\n"
        "Please do not continue to send reminders until this is investigated.\n\n"
        "Regards,\n"
        "James Okoye\n"
        "Finance Manager\n"
        "Cedar Packaging Holdings"
    ),
)

# 3. DISPUTE / QUERY
# Invoice: INV-2026-10004 | Delta Supplies LLC | $8,479.80 | 103 days overdue
_REPLY_INV_10004 = _build_message(
    message_id="18f4a2b3c1d0e5c3",
    thread_id="18f4a2b3c1d0e5c3",
    from_name="Procurement",
    from_email="ar@deltasuppliesllc.example.com",
    to_email="ar@yourcompany.example.com",
    subject="Re: Escalation Notice - INV-2026-10004",
    date_str="Tue, 12 May 2026 11:44:09 +0000",
    internal_date_ms="1747046649000",
    label_ids=["INBOX", "UNREAD"],
    body_text=(
        "To whom it may concern,\n\n"
        "We are formally disputing invoice INV-2026-10004 for the following reasons:\n\n"
        "1. The invoice amount of $8,479.80 does not match our purchase order "
        "   PO-DS-2026-0087 which was issued for $7,200.00.\n"
        "2. The delivery on 15th February 2026 was short — only 60% of the ordered "
        "   goods were received. We have attached our goods received note (GRN-2026-0213).\n"
        "3. We have raised this discrepancy with your sales team (ref: ticket #SR-4421) "
        "   but have not received a response in over 6 weeks.\n\n"
        "We request a credit note for the difference and ask that collection action "
        "be suspended pending resolution.\n\n"
        "Please respond within 5 business days.\n\n"
        "Yours sincerely,\n"
        "Patricia Lim\n"
        "Head of Procurement\n"
        "Delta Supplies LLC"
    ),
)

# 4. REQUEST FOR COPY / STATEMENT
# Invoice: INV-2026-10051 | Falcon Motors Ltd | $17,970.84 | 113 days overdue
_REPLY_INV_10051 = _build_message(
    message_id="18f4a2b3c1d0e5d4",
    thread_id="18f4a2b3c1d0e5d4",
    from_name="Accounts Team",
    from_email="ar@falconmotorsltd.example.com",
    to_email="ar@yourcompany.example.com",
    subject="Re: Escalation - INV-2026-10051",
    date_str="Mon, 11 May 2026 16:02:33 +0000",
    internal_date_ms="1746979353000",
    label_ids=["INBOX"],
    body_text=(
        "Hello,\n\n"
        "We have received your escalation notice regarding INV-2026-10051.\n\n"
        "Unfortunately we are unable to process payment at this time as we do not "
        "have a copy of the original invoice on file. Our records show this was "
        "originally sent to a previous contact (Michael Chen) who has since left "
        "the company, and the invoice was not forwarded to our accounts payable inbox.\n\n"
        "Could you please resend the invoice to ap@falconmotorsltd.example.com along "
        "with a full account statement showing all outstanding amounts?\n\n"
        "Once we have the documentation, we will prioritise processing.\n\n"
        "Thank you,\n"
        "Accounts Payable Team\n"
        "Falcon Motors Ltd"
    ),
)

# 5. OUT OF OFFICE / AUTO-REPLY
# Invoice: INV-2026-10037 | Delta Supplies Group | $6,945.43 | 103 days overdue
_REPLY_INV_10037 = _build_message(
    message_id="18f4a2b3c1d0e5e5",
    thread_id="18f4a2b3c1d0e5e5",
    from_name="Auto-Reply",
    from_email="ar@deltasuppliesgroup.example.com",
    to_email="ar@yourcompany.example.com",
    subject="Out of Office: Re: Escalation Notice - INV-2026-10037",
    date_str="Thu, 14 May 2026 08:01:17 +0000",
    internal_date_ms="1747213277000",
    label_ids=["INBOX"],
    body_text=(
        "Thank you for your email.\n\n"
        "I am currently out of the office on annual leave from 12th May to 23rd May 2026 "
        "and will have limited access to email during this period.\n\n"
        "For urgent accounts payable queries, please contact my colleague:\n"
        "  Rachel Torres | r.torres@deltasuppliesgroup.example.com | +1 (555) 345-9012\n\n"
        "I will respond to all other emails upon my return on 26th May 2026.\n\n"
        "Kind regards,\n"
        "David Hartley\n"
        "Senior Accounts Payable\n"
        "Delta Supplies Group"
    ),
)

# 6. NO MEANINGFUL RESPONSE
# Invoice: INV-2026-10030 | Acorn Media Co. | $13,530.82 | 70 days overdue
_REPLY_INV_10030 = _build_message(
    message_id="18f4a2b3c1d0e5f6",
    thread_id="18f4a2b3c1d0e5f6",
    from_name="info",
    from_email="ar@acornmediaco.example.com",
    to_email="ar@yourcompany.example.com",
    subject="Re: Payment Reminder - INV-2026-10030",
    date_str="Wed, 13 May 2026 17:55:04 +0000",
    internal_date_ms="1747158904000",
    label_ids=["INBOX"],
    body_text=(
        "Hi there,\n\n"
        "Thanks for reaching out. Could you please clarify who this email should "
        "be directed to? We have recently restructured our finance department and "
        "are still updating our contact directories.\n\n"
        "Best,\n"
        "Acorn Media Co. | info@acornmediaco.example.com"
    ),
)

# 7. PARTIAL PAYMENT ACKNOWLEDGED
# Invoice: INV-2026-10041 | Cedar Packaging Holdings | $20,849.09 | 80 days overdue
_REPLY_INV_10041 = _build_message(
    message_id="18f4a2b3c1d0e5g7",
    thread_id="18f4a2b3c1d0e5g7",
    from_name="Finance Team",
    from_email="ar@cedarpackagingholdings.example.com",
    to_email="ar@yourcompany.example.com",
    subject="Re: Escalation Notice - INV-2026-10041",
    date_str="Thu, 14 May 2026 10:30:00 +0000",
    internal_date_ms="1747222200000",
    label_ids=["INBOX", "UNREAD"],
    body_text=(
        "Dear Accounts Receivable,\n\n"
        "We acknowledge receipt of your escalation notice for INV-2026-10041 "
        "totalling $20,849.09.\n\n"
        "We are currently experiencing a cash flow constraint following a delayed "
        "payment from one of our major clients. We are able to make an immediate "
        "partial payment of $10,000.00 today and propose to settle the remaining "
        "balance of $10,849.09 in two equal instalments on 1st June and 1st July 2026.\n\n"
        "Please confirm if this arrangement is acceptable. We can provide a signed "
        "payment plan letter if required.\n\n"
        "We apologise for the inconvenience and appreciate your patience.\n\n"
        "Kind regards,\n"
        "James Okoye\n"
        "Finance Manager\n"
        "Cedar Packaging Holdings"
    ),
)

# 8. TWO-REPLY THREAD (latest wins) — Lumen Retail LLC / INV-2026-10010
_THREAD_INV_10010 = "thread-lumen-inv10010"

_REPLY_INV_10010_EARLIER = _build_message(
    message_id="18f4a2b3c1d0e5h0",
    thread_id=_THREAD_INV_10010,
    from_name="Accounts Payable",
    from_email="ar@lumenretailllc.example.com",
    to_email="ar@yourcompany.example.com",
    subject="Re: 1st Reminder - INV-2026-10010",
    date_str="Mon, 12 May 2026 10:22:00 +0000",
    internal_date_ms="1747045320000",
    label_ids=["INBOX"],
    body_text=(
        "Hi,\n\n"
        "We saw your reminder for INV-2026-10010. Our team is looking into it and will "
        "follow up shortly.\n\n"
        "Thanks,\n"
        "Lumen Retail LLC"
    ),
)

_REPLY_INV_10010_LATEST = _build_message(
    message_id="18f4a2b3c1d0e5h2",
    thread_id=_THREAD_INV_10010,
    from_name="Accounts Payable",
    from_email="ar@lumenretailllc.example.com",
    to_email="ar@yourcompany.example.com",
    subject="Re: 1st Reminder - INV-2026-10010",
    date_str="Thu, 14 May 2026 15:40:00 +0000",
    internal_date_ms="1747234800000",
    label_ids=["INBOX", "UNREAD"],
    body_text=(
        "Hello,\n\n"
        "This supersedes our earlier note. For invoice INV-2026-10010 we will wire the "
        "full balance of $13,722.73 on Friday 16 May 2026 before 5pm ET. "
        "Please expect remittance advice the same day.\n\n"
        "Regards,\n"
        "Maria Santos\n"
        "Accounts Payable\n"
        "Lumen Retail LLC"
    ),
)

# 9. SINGLE REPLY — Ion Builders LLC / INV-2026-10145
_REPLY_INV_10145 = _build_message(
    message_id="18f4a2b3c1d0e5i1",
    thread_id="18f4a2b3c1d0e5i1",
    from_name="AP Team",
    from_email="ar@ionbuildersllc.example.com",
    to_email="ar@yourcompany.example.com",
    subject="Re: 1st Reminder - INV-2026-10145",
    date_str="Wed, 13 May 2026 13:05:00 +0000",
    internal_date_ms="1747143900000",
    label_ids=["INBOX"],
    body_text=(
        "Good afternoon,\n\n"
        "Regarding INV-2026-10145 for $4,272.98 — please email a PDF copy of the "
        "original invoice to ap@ionbuildersllc.example.com. Once received we will "
        "schedule payment within 10 business days.\n\n"
        "Thank you,\n"
        "Ion Builders LLC | Accounts Payable"
    ),
)


# ---------------------------------------------------------------------------
# Mock reply lookup table
# Maps document_number → list of Gmail API message resources (same thread may have many)
# ---------------------------------------------------------------------------

def _internal_date_ms(message: dict) -> int:
    """Parse Gmail internalDate (ms since epoch, string) for sorting."""
    raw = message.get("internalDate", "0")
    try:
        return int(str(raw))
    except ValueError:
        return 0


_MOCK_REPLY_STORE: dict[str, list[dict]] = {
    "INV-2026-10013": [_REPLY_INV_10013],  # payment_promised
    "INV-2026-10001": [_REPLY_INV_10001_EARLIER, _REPLY_INV_10001],  # payment_made (thread)
    "INV-2026-10004": [_REPLY_INV_10004],  # dispute_query
    "INV-2026-10051": [_REPLY_INV_10051],  # request_copy
    "INV-2026-10037": [_REPLY_INV_10037],  # out_of_office
    "INV-2026-10030": [_REPLY_INV_10030],  # no_meaningful_response
    "INV-2026-10041": [_REPLY_INV_10041],  # partial_payment
    "INV-2026-10010": [_REPLY_INV_10010_EARLIER, _REPLY_INV_10010_LATEST],  # thread: latest = payment promise
    "INV-2026-10145": [_REPLY_INV_10145],  # single: request copy
}


# ---------------------------------------------------------------------------
# Public API — this is what response_handler.py calls
# ---------------------------------------------------------------------------

def get_mock_replies(doc_number: str, customer_email: str) -> list[dict]:
    """
    Return all mock Gmail message resources for this invoice, oldest first.

    Matches a production flow of ``messages().list`` followed by ``messages().get``
    for each id, then sorted by ``internalDate`` ascending (oldest → newest).

    Parameters
    ----------
    doc_number : str
        The invoice document number, e.g. 'INV-2026-10001'
    customer_email : str
        Customer email (reserved for production parity; mock matches on doc_number only).

    Returns
    -------
    list[dict]
        Gmail API-shaped message dicts, sorted chronologically. Empty if none.
    """
    _ = customer_email
    raw = list(_MOCK_REPLY_STORE.get(doc_number, []))
    return sorted(raw, key=_internal_date_ms)


def get_mock_reply(doc_number: str, customer_email: str) -> dict | None:
    """
    Return the **most recent** mock message for this invoice, or None if none.

    Convenience wrapper for code paths that only need a single resource; prefer
    ``get_mock_replies`` when merging thread context for classification.

    Parameters
    ----------
    doc_number : str
        The invoice document number, e.g. 'INV-2026-10001'
    customer_email : str
        The customer's email address (mock matches on doc_number only).

    Returns
    -------
    dict | None
        Latest message by ``internalDate``, or None if no reply found.
    """
    thread = get_mock_replies(doc_number, customer_email)
    return thread[-1] if thread else None


def _decode_body_local(gmail_message: dict) -> str:
    """Decode payload body for the optional CLI sanity check in this module."""
    try:
        encoded_data = gmail_message["payload"]["body"]["data"]
        decoded_bytes = base64.urlsafe_b64decode(encoded_data + "==")
        return decoded_bytes.decode("utf-8")
    except (KeyError, ValueError) as e:
        return f"[Body decode error: {e}]"


def _get_header_local(gmail_message: dict, header_name: str) -> str:
    headers = gmail_message.get("payload", {}).get("headers", [])
    for header in headers:
        if header.get("name", "").lower() == header_name.lower():
            return header.get("value", "")
    return ""


# ---------------------------------------------------------------------------
# Quick sanity check — run this file directly to inspect all mock replies
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    print("=== Mock Gmail Data — Sanity Check ===\n")
    for doc_num in sorted(_MOCK_REPLY_STORE.keys()):
        messages = get_mock_replies(doc_num, "")
        print(f"Invoice : {doc_num} ({len(messages)} message(s))")
        for i, message in enumerate(messages, start=1):
            body = _decode_body_local(message)
            sender = _get_header_local(message, "From")
            subject = _get_header_local(message, "Subject")
            date = _get_header_local(message, "Date")
            print(f"  [{i}] id={message.get('id')} internalDate={message.get('internalDate')}")
            print(f"      From    : {sender}")
            print(f"      Subject : {subject}")
            print(f"      Date    : {date}")
            print(f"      Snippet : {message['snippet'][:100]}...")
            print(f"      Body    :\n{body[:300]}")
        print("-" * 60)

    print(f"\nTotal mock invoices with replies : {len(_MOCK_REPLY_STORE)}")
    print("Invoices with NO reply           : all others (empty list)")
