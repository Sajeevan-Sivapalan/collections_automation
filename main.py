"""
Main pipeline runner.

Order of execution:
1. Setup logging (file + console)
2. Create output directories
3. Stage 1+2: load_and_preprocess()
4. Stage 3: split_into_buckets()
5. For each bucket (initial, first, second, third, escalation):
   a. If ``RESUME_FROM_JOURNAL`` and journal already has a terminal ``sent``/``drafted`` row
      for this (doc_number, bucket), skip Gemini/SMTP and reuse the journal outcome.
   b. Else: Stage 4: process_replies → Stage 5: apply_decision → Stage 6: generate_and_send_emails
6. Ignored bucket: same resume rule for prior ``ignored`` journal rows (no email stage).
7. After each finished invoice (and after ignored rows), rewrite ``outputs/action_log.csv``
   from accumulated rows so a crash mid-run still leaves a current CSV snapshot.
8. Print summary to console: total processed, sent, drafted, ignored, failed

Each invoice in actionable buckets is wrapped in try/except so one failure does not
stop the batch. Each finished invoice row is appended immediately to
``action_log_journal.jsonl`` (append-only), and ``action_log.csv`` is rewritten from
all rows accumulated so far so both survive a mid-run exit. Resume skips reuse the journal row
for ``action_log.csv`` only and do **not** append a duplicate journal line.
"""

import json
import logging
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from config import (
    ACTION_LOG_JOURNAL,
    DRAFTS_DIR,
    EXCEL_FILE,
    GEMINI_API_KEY,
    GEMINI_MODEL,
    LOG_FILE,
    OUTPUT_DIR,
    RESUME_FROM_JOURNAL,
    TEST_MODE,
)
from stages.decision_engine import apply_decision
from stages.eligibility import split_into_buckets
from stages.email_generator import generate_and_send_emails
from stages.preprocessing import load_and_preprocess
from stages.response_handler import process_replies

_ACTION_LOG_COLUMNS = [
    "doc_number",
    "customer_name",
    "customer_email",
    "invoice_amount",
    "due_date",
    "aging_days",
    "bucket",
    "reply_found",
    "classification",
    "summary",
    "human_review_final",
    "review_reason",
    "action",
    "email_subject",
    "timestamp",
]

_ACTIONABLE_BUCKETS = ["initial", "first", "second", "third", "escalation"]
_ACTIONABLE_RESUME_ACTIONS = frozenset({"sent", "drafted"})
_JOURNAL_INDEX_ACTIONS = frozenset({"sent", "drafted", "ignored"})


def _coerce_bool(value: object) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes")
    return bool(value)


def _load_journal_last_terminal(journal_path: Path) -> dict[tuple[str, str], dict]:
    """
    Scan append-only JSONL; keep the last record per (doc_number, bucket) for terminal actions.

    Used to skip duplicate Gemini/SMTP work on reruns. ``failed`` is intentionally excluded
    so those rows can be retried.
    """
    last: dict[tuple[str, str], dict] = {}
    if not journal_path.is_file():
        return last
    with journal_path.open("r", encoding="utf-8") as fh:
        for line_no, raw in enumerate(fh, start=1):
            raw = raw.strip()
            if not raw:
                continue
            try:
                rec = json.loads(raw)
            except json.JSONDecodeError:
                logging.warning("Journal line %s: invalid JSON, skipping", line_no)
                continue
            action = str(rec.get("action", "")).strip().lower()
            if action not in _JOURNAL_INDEX_ACTIONS:
                continue
            doc = str(rec.get("doc_number", "")).strip()
            bucket = str(rec.get("bucket", "")).strip()
            if not doc or not bucket:
                continue
            last[(doc, bucket)] = rec
    return last


def _resume_row_for_csv(rec: dict, row: pd.Series, bucket_name: str) -> dict:
    """
    Build one ``action_log`` row: classification/outcome fields from ``rec``, identity
    fields refreshed from the current preprocess row so amounts/dates match today's sheet.
    """
    out: dict = {col: rec.get(col) for col in _ACTION_LOG_COLUMNS}
    out["doc_number"] = str(row["document_number"])
    out["customer_name"] = str(row["customer_name"])
    out["customer_email"] = str(row["customer_email"])
    out["invoice_amount"] = float(row["invoice_amount"])
    out["due_date"] = pd.to_datetime(row["due_date"]).date().isoformat()
    out["aging_days"] = int(row["aging_days"])
    out["bucket"] = bucket_name
    out["reply_found"] = _coerce_bool(out.get("reply_found"))
    out["human_review_final"] = _coerce_bool(out.get("human_review_final"))
    for col in ("classification", "summary", "review_reason", "action", "email_subject", "timestamp"):
        if out.get(col) is None:
            out[col] = ""
    return out


def _append_action_journal(record: dict, *, pipeline_run_id: str) -> None:
    """
    Persist one action row to the append-only JSONL journal (crash-safe audit).

    ``action_log.csv`` is rewritten incrementally via ``_flush_action_log_csv`` whenever
    ``action_rows`` grows, so outcomes are visible on disk even if the process exits early.
    """
    path = Path(ACTION_LOG_JOURNAL)
    path.parent.mkdir(parents=True, exist_ok=True)
    line = {**record, "pipeline_run_id": pipeline_run_id}
    with path.open("a", encoding="utf-8") as fh:
        fh.write(f"{json.dumps(line, default=str)}\n")


def _flush_action_log_csv(action_rows: list[dict]) -> None:
    """
    Rewrite ``outputs/action_log.csv`` from the current in-memory action rows.

    Called after each invoice (or resume skip) completes so partial runs still produce
    a usable CSV if the process is interrupted before ``main()`` returns.
    """
    if not action_rows:
        return
    path = Path(OUTPUT_DIR) / "action_log.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        log_df = pd.DataFrame(action_rows)[_ACTION_LOG_COLUMNS]
        log_df.to_csv(path, index=False)
    except Exception as exc:
        logging.warning("Incremental write to action_log.csv failed: %s", exc, exc_info=True)


def _failure_action_row(row: pd.Series, bucket_name: str, error_message: str) -> dict:
    """
    Build a minimal action_log row when a whole-invoice pipeline step fails unexpectedly.

    Parameters
    ----------
    row : pd.Series
        Original invoice row from preprocessing.
    bucket_name : str
        Active reminder bucket key.
    error_message : str
        Exception text for the review reason.

    Returns
    -------
    dict
        One action_log record with action ``failed``.
    """
    ts = datetime.now(timezone.utc).isoformat()
    return {
        "doc_number": str(row["document_number"]),
        "customer_name": str(row["customer_name"]),
        "customer_email": str(row["customer_email"]),
        "invoice_amount": float(row["invoice_amount"]),
        "due_date": pd.to_datetime(row["due_date"]).date().isoformat(),
        "aging_days": int(row["aging_days"]),
        "bucket": bucket_name,
        "reply_found": False,
        "classification": "",
        "summary": "",
        "human_review_final": True,
        "review_reason": f"Pipeline error - defaulting to human review: {error_message}",
        "action": "failed",
        "email_subject": "",
        "timestamp": ts,
    }


def _ignored_bucket_row(row: pd.Series) -> dict:
    """Build an action_log row for invoices in the ignored eligibility bucket (no email stage)."""
    ts = datetime.now(timezone.utc).isoformat()
    return {
        "doc_number": str(row["document_number"]),
        "customer_name": str(row["customer_name"]),
        "customer_email": str(row["customer_email"]),
        "invoice_amount": float(row["invoice_amount"]),
        "due_date": pd.to_datetime(row["due_date"]).date().isoformat(),
        "aging_days": int(row["aging_days"]),
        "bucket": "ignored",
        "reply_found": False,
        "classification": "",
        "summary": "",
        "human_review_final": False,
        "review_reason": "No reminder stage for this aging day in the current run.",
        "action": "ignored",
        "email_subject": "",
        "timestamp": ts,
    }


def run_pipeline(
    *,
    excel_path: str | Path | None = None,
    setup_logging: bool = True,
    log_file_mode: str = "a",
) -> dict[str, object]:
    """
    Run preprocess → buckets → replies/classify → decision → email for all rows.

    Parameters
    ----------
    excel_path : str | Path | None
        Workbook to load; defaults to ``EXCEL_FILE`` from config.
    setup_logging : bool
        If True, configure root logging (CLI). Web API sets False when logging is already set.
    log_file_mode : str
        ``"a"`` append (API) or ``"w"`` truncate (CLI ``main()``).

    Returns
    -------
    dict
        Summary with pipeline_run_id, row counts, and action value counts.
    """
    if setup_logging:
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s | %(levelname)s | %(message)s",
            handlers=[
                logging.FileHandler(LOG_FILE, mode=log_file_mode, encoding="utf-8"),
                logging.StreamHandler(),
            ],
            force=True,
        )

    Path(OUTPUT_DIR).mkdir(parents=True, exist_ok=True)
    Path(DRAFTS_DIR).mkdir(parents=True, exist_ok=True)

    source = Path(excel_path) if excel_path is not None else Path(EXCEL_FILE)
    pipeline_run_id = str(uuid.uuid4())
    logging.info(f"Pipeline run id: {pipeline_run_id}")
    logging.info(
        f"Config: excel={source} | TEST_MODE={TEST_MODE} | GEMINI_MODEL={GEMINI_MODEL} | "
        f"GEMINI_API_KEY={'set' if bool(GEMINI_API_KEY) else 'MISSING'}"
    )

    df = load_and_preprocess(excel_path=source)
    logging.info(f"Preprocessing complete - {len(df)} eligible overdue invoice row(s).")

    preview_rows: list[dict] = []
    if not df.empty:
        sample = df.head(10).copy()
        for col in ("issue_date", "due_date"):
            if col in sample.columns:
                sample[col] = pd.to_datetime(sample[col]).dt.date.astype(str)
        preview_rows = sample.to_dict(orient="records")

    buckets = split_into_buckets(df)
    actionable_total = sum(len(buckets[b]) for b in _ACTIONABLE_BUCKETS)
    logging.info(
        f"Buckets ready: {actionable_total} invoice(s) across actionable stages "
        f"(initial/first/second/third/escalation); ignored={len(buckets['ignored'])}"
    )

    journal_path = Path(ACTION_LOG_JOURNAL)
    journal_terminal: dict[tuple[str, str], dict] = {}
    if RESUME_FROM_JOURNAL:
        journal_terminal = _load_journal_last_terminal(journal_path)
        logging.info(
            "Resume from journal: enabled (%s), %s (doc,bucket) terminal record(s)",
            journal_path,
            len(journal_terminal),
        )
    else:
        logging.info("Resume from journal: disabled — full pipeline for every row")

    resume_skip_actionable = 0
    resume_skip_ignored = 0

    action_rows: list[dict] = []

    for bucket_name in _ACTIONABLE_BUCKETS:
        bucket_df = buckets[bucket_name]
        if bucket_df.empty:
            logging.info(f"Bucket '{bucket_name}': empty - skipping")
            continue

        n_bucket = len(bucket_df)
        logging.info(f"--- Bucket '{bucket_name}': processing {n_bucket} invoice(s) ---")
        for pos, (idx, row) in enumerate(bucket_df.iterrows(), start=1):
            doc = str(row["document_number"])
            cust = str(row["customer_name"])
            resume_key = (doc, bucket_name)
            if RESUME_FROM_JOURNAL:
                rec = journal_terminal.get(resume_key)
                if rec is not None:
                    act = str(rec.get("action", "")).strip().lower()
                    if act in _ACTIONABLE_RESUME_ACTIONS:
                        action_rows.append(_resume_row_for_csv(rec, row, bucket_name))
                        resume_skip_actionable += 1
                        _flush_action_log_csv(action_rows)
                        logging.info(
                            f"[{bucket_name} {pos}/{n_bucket}] {doc} | {cust} | "
                            f"resume skip (journal action={act})"
                        )
                        continue

            logging.info(
                f"[{bucket_name} {pos}/{n_bucket}] {doc} | {cust} | "
                "replies -> decision -> email"
            )
            one = bucket_df.loc[[idx]]
            try:
                enriched = process_replies(one, bucket_name)
                decided = apply_decision(enriched)
                rows = generate_and_send_emails(decided, bucket_name)
                action_rows.extend(rows)
                for r in rows:
                    _append_action_journal(r, pipeline_run_id=pipeline_run_id)
                _flush_action_log_csv(action_rows)
                actions = ", ".join(str(r.get("action", "?")) for r in rows) if rows else "(no rows)"
                logging.info(
                    f"[{bucket_name} {pos}/{n_bucket}] {doc} | {cust} | finished ({actions})"
                )
            except Exception as exc:
                logging.exception(
                    f"{row['document_number']} | {row['customer_name']} | {bucket_name} | "
                    f"Pipeline error on invoice: {exc}"
                )
                fail_row = _failure_action_row(row, bucket_name, str(exc))
                action_rows.append(fail_row)
                _append_action_journal(fail_row, pipeline_run_id=pipeline_run_id)
                _flush_action_log_csv(action_rows)

    ignored_df = buckets["ignored"]
    if not ignored_df.empty:
        logging.info(
            f"Ignored eligibility: {len(ignored_df)} row(s) - no reminder/Gemini for these aging days "
            f"(see outputs/ignored.csv)"
        )
    for _, row in ignored_df.iterrows():
        doc = str(row["document_number"])
        if RESUME_FROM_JOURNAL:
            rec = journal_terminal.get((doc, "ignored"))
            if rec is not None and str(rec.get("action", "")).strip().lower() == "ignored":
                action_rows.append(_resume_row_for_csv(rec, row, "ignored"))
                resume_skip_ignored += 1
                _flush_action_log_csv(action_rows)
                logging.info("%s | ignored | resume skip (journal)", doc)
                continue
        ign = _ignored_bucket_row(row)
        action_rows.append(ign)
        _append_action_journal(ign, pipeline_run_id=pipeline_run_id)
        _flush_action_log_csv(action_rows)

    log_df = pd.DataFrame(action_rows)
    if log_df.empty:
        logging.warning("No action log rows produced - check input data.")
    else:
        _flush_action_log_csv(action_rows)
        logging.info(
            f"Wrote action log with {len(log_df)} row(s) to outputs/action_log.csv; "
            f"journal: {ACTION_LOG_JOURNAL}"
        )

    if RESUME_FROM_JOURNAL and (resume_skip_actionable or resume_skip_ignored):
        logging.info(
            "Resume summary: skipped %s actionable + %s ignored row(s) (terminal journal match)",
            resume_skip_actionable,
            resume_skip_ignored,
        )

    action_counts: dict[str, int] = {}
    if action_rows:
        action_counts = (
            pd.DataFrame(action_rows)["action"]
            .fillna("unknown")
            .value_counts()
            .astype(int)
            .to_dict()
        )

    bucket_counts = {name: len(buckets[name]) for name in buckets}

    summary: dict[str, object] = {
        "pipeline_run_id": pipeline_run_id,
        "excel_path": str(source.resolve()),
        "rows_preprocessed": len(df),
        "preview": preview_rows,
        "buckets": bucket_counts,
        "action_counts": action_counts,
        "total_action_rows": len(action_rows),
        "action_log_csv": str(Path(OUTPUT_DIR) / "action_log.csv"),
        "resume_skipped_actionable": resume_skip_actionable,
        "resume_skipped_ignored": resume_skip_ignored,
    }
    return summary


def main() -> None:
    """Run the full AR collections pipeline end-to-end (CLI)."""
    summary = run_pipeline(setup_logging=True, log_file_mode="w")

    print("\n=== Collections run summary ===")
    if summary["total_action_rows"] == 0:
        print("(no rows)")
        print("\nTotal invoices in action log: 0")
        return

    counts = summary["action_counts"]
    if isinstance(counts, dict):
        for action, count in sorted(counts.items()):
            print(f"{action}    {count}")
    print(f"\nTotal invoices in action log: {summary['total_action_rows']}")


if __name__ == "__main__":
    main()
