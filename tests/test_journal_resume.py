"""Unit tests for journal scan and resume row merge (``main`` helpers)."""

from pathlib import Path

import pandas as pd
import pytest

import main as main_mod


def test_load_journal_missing_file(tmp_path: Path) -> None:
    assert main_mod._load_journal_last_terminal(tmp_path / "nope.jsonl") == {}


def test_load_journal_last_terminal_wins_per_doc_bucket(tmp_path: Path) -> None:
    path = tmp_path / "j.jsonl"
    lines = [
        '{"doc_number": "INV-1", "bucket": "first", "action": "drafted", "summary": "a"}',
        '{"doc_number": "INV-1", "bucket": "first", "action": "sent", "summary": "b"}',
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    last = main_mod._load_journal_last_terminal(path)
    assert last[("INV-1", "first")]["action"] == "sent"
    assert last[("INV-1", "first")]["summary"] == "b"


def test_load_journal_ignores_failed_lines(tmp_path: Path) -> None:
    path = tmp_path / "j.jsonl"
    path.write_text(
        "\n".join(
            [
                '{"doc_number": "INV-2", "bucket": "initial", "action": "failed"}',
                '{"doc_number": "INV-2", "bucket": "initial", "action": "sent"}',
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    last = main_mod._load_journal_last_terminal(path)
    assert last[("INV-2", "initial")]["action"] == "sent"


def test_load_journal_skips_bad_json(tmp_path: Path) -> None:
    path = tmp_path / "j.jsonl"
    path.write_text('not json\n{"doc_number": "INV-3", "bucket": "third", "action": "ignored"}\n', encoding="utf-8")
    last = main_mod._load_journal_last_terminal(path)
    assert last[("INV-3", "third")]["action"] == "ignored"


def test_resume_row_refreshes_identity_from_preprocess_row() -> None:
    rec = {
        "doc_number": "OLD",
        "customer_name": "Old",
        "customer_email": "old@example.com",
        "invoice_amount": 1.0,
        "due_date": "2020-01-01",
        "aging_days": 99,
        "bucket": "first",
        "reply_found": True,
        "classification": "payment_promised",
        "summary": "keep me",
        "human_review_final": True,
        "review_reason": "r",
        "action": "drafted",
        "email_subject": "subj",
        "timestamp": "2026-01-01T00:00:00+00:00",
    }
    row = pd.Series(
        {
            "document_number": "INV-NEW",
            "customer_name": "New Co",
            "customer_email": "new@example.com",
            "invoice_amount": 500.5,
            "due_date": pd.Timestamp("2026-06-15"),
            "aging_days": 6,
        }
    )
    out = main_mod._resume_row_for_csv(rec, row, "first")
    assert out["doc_number"] == "INV-NEW"
    assert out["customer_email"] == "new@example.com"
    assert out["invoice_amount"] == 500.5
    assert out["due_date"] == "2026-06-15"
    assert out["aging_days"] == 6
    assert out["bucket"] == "first"
    assert out["classification"] == "payment_promised"
    assert out["summary"] == "keep me"
    assert out["action"] == "drafted"


def test_flush_action_log_csv_writes_columns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(main_mod, "OUTPUT_DIR", str(tmp_path))
    rows = [
        {
            "doc_number": "INV-1",
            "customer_name": "A",
            "customer_email": "a@e.com",
            "invoice_amount": 10.0,
            "due_date": "2026-01-01",
            "aging_days": 4,
            "bucket": "initial",
            "reply_found": False,
            "classification": "",
            "summary": "",
            "human_review_final": False,
            "review_reason": "x",
            "action": "sent",
            "email_subject": "S",
            "timestamp": "2026-01-01T00:00:00+00:00",
        }
    ]
    main_mod._flush_action_log_csv(rows)
    csv_path = tmp_path / "action_log.csv"
    assert csv_path.is_file()
    read = pd.read_csv(csv_path)
    assert list(read.columns) == main_mod._ACTION_LOG_COLUMNS
    assert len(read) == 1


def test_flush_noop_on_empty_rows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(main_mod, "OUTPUT_DIR", str(tmp_path))
    main_mod._flush_action_log_csv([])
    assert not (tmp_path / "action_log.csv").exists()
