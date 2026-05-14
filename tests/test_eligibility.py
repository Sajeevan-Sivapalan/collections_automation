"""Unit tests for ``stages.eligibility.split_into_buckets``."""

from pathlib import Path

import pandas as pd
import pytest

import stages.eligibility as eligibility
from stages.eligibility import split_into_buckets


def _row(doc: str, aging: int) -> dict:
    return {
        "customer_name": "Cust",
        "customer_email": "c@example.com",
        "document_number": doc,
        "invoice_amount": 100.0,
        "issue_date": pd.Timestamp("2026-01-01"),
        "due_date": pd.Timestamp("2026-02-01"),
        "aging_days": aging,
    }


@pytest.fixture
def out_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    d = tmp_path / "out"
    monkeypatch.setattr(eligibility, "OUTPUT_DIR", str(d))
    return d


def test_bucket_assignment_all_keys(out_dir: Path) -> None:
    df = pd.DataFrame(
        [
            _row("INV-A", 4),
            _row("INV-B", 6),
            _row("INV-C", 8),
            _row("INV-D", 10),
            _row("INV-E", 11),
            _row("INV-F", 5),
        ]
    )
    buckets = split_into_buckets(df)
    assert set(buckets.keys()) == {"initial", "first", "second", "third", "escalation", "ignored"}
    assert len(buckets["initial"]) == 1
    assert buckets["initial"].iloc[0]["document_number"] == "INV-A"
    assert len(buckets["first"]) == 1
    assert len(buckets["second"]) == 1
    assert len(buckets["third"]) == 1
    assert len(buckets["escalation"]) == 1
    assert buckets["escalation"].iloc[0]["document_number"] == "INV-E"
    assert len(buckets["ignored"]) == 1
    assert buckets["ignored"].iloc[0]["document_number"] == "INV-F"


def test_writes_csv_snapshots(out_dir: Path) -> None:
    df = pd.DataFrame([_row("INV-Z", 4)])
    split_into_buckets(df)
    assert (out_dir / "initial_reminder.csv").is_file()
    assert (out_dir / "ignored.csv").is_file()


def test_partition_covers_all_rows(out_dir: Path) -> None:
    df = pd.DataFrame([_row(f"INV-{i}", ad) for i, ad in enumerate([4, 6, 7, 12, 3])])
    buckets = split_into_buckets(df)
    total = sum(len(buckets[k]) for k in buckets)
    assert total == len(df)
