"""Unit tests for ``stages.preprocessing`` (date conversion and Excel ingest rules)."""

from pathlib import Path

import pandas as pd
import pytest
from openpyxl import Workbook

import stages.preprocessing as preprocessing
from stages.preprocessing import _series_to_ar_dates, load_and_preprocess

_RENAME_KEYS = list(preprocessing._RENAME_MAP.keys())


def _write_minimal_xlsx(path: Path, rows: list[dict]) -> None:
    """Build a workbook with sheet AR_Data and columns matching _RENAME_MAP keys."""
    wb = Workbook()
    ws = wb.active
    ws.title = "AR_Data"
    ws.append(_RENAME_KEYS)
    for r in rows:
        ws.append([r.get(k, "") for k in _RENAME_KEYS])
    wb.save(path)


class TestSeriesToArDates:
    def test_datetime_column_roundtrip(self) -> None:
        s = pd.Series(pd.to_datetime(["2026-03-01", "2026-03-19"]))
        out = _series_to_ar_dates(s)
        assert out.notna().all()
        assert out.iloc[0].date().isoformat() == "2026-03-01"

    def test_excel_serial_numeric(self) -> None:
        # 45321 ≈ 2024-01-01 with origin 1899-12-30 (pandas convention)
        s = pd.Series([45321.0])
        out = _series_to_ar_dates(s)
        assert out.notna().all()

    def test_mixed_numeric_and_string(self) -> None:
        s = pd.Series([45321.0, "2026-05-01"])
        out = _series_to_ar_dates(s)
        assert out.notna().all()


class TestLoadAndPreprocess:
    def test_keeps_inv_overdue_drops_crd_and_aging_zero(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        xlsx = tmp_path / "ar.xlsx"
        _write_minimal_xlsx(
            xlsx,
            [
                {
                    "Customer Name": "A Co",
                    "Customer Email": "a@example.com",
                    "Document Number": "INV-1",
                    "Invoice Amount": 100.0,
                    "Issue Date": "2026-01-01",
                    "Due Date": "2026-02-01",
                    "Aging Days": 4,
                },
                {
                    "Customer Name": "B Co",
                    "Customer Email": "b@example.com",
                    "Document Number": "CRD-9",
                    "Invoice Amount": 50.0,
                    "Issue Date": "2026-01-01",
                    "Due Date": "2026-02-01",
                    "Aging Days": 4,
                },
                {
                    "Customer Name": "C Co",
                    "Customer Email": "c@example.com",
                    "Document Number": "INV-2",
                    "Invoice Amount": 200.0,
                    "Issue Date": "2026-01-01",
                    "Due Date": "2026-02-01",
                    "Aging Days": 0,
                },
            ],
        )
        monkeypatch.setattr(preprocessing, "EXCEL_FILE", str(xlsx))
        df = load_and_preprocess()
        assert len(df) == 1
        assert df.iloc[0]["document_number"] == "INV-1"
        assert int(df.iloc[0]["aging_days"]) == 4

    def test_drops_duplicate_document_number(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        xlsx = tmp_path / "ar.xlsx"
        row = {
            "Customer Name": "A",
            "Customer Email": "a@example.com",
            "Document Number": "INV-DUP",
            "Invoice Amount": 10.0,
            "Issue Date": "2026-01-01",
            "Due Date": "2026-02-01",
            "Aging Days": 4,
        }
        _write_minimal_xlsx(xlsx, [row, {**row, "Invoice Amount": 99.0}])
        monkeypatch.setattr(preprocessing, "EXCEL_FILE", str(xlsx))
        df = load_and_preprocess()
        assert len(df) == 1
        assert float(df.iloc[0]["invoice_amount"]) == 10.0

    def test_drops_missing_email(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        xlsx = tmp_path / "ar.xlsx"
        _write_minimal_xlsx(
            xlsx,
            [
                {
                    "Customer Name": "A",
                    "Customer Email": "",
                    "Document Number": "INV-X",
                    "Invoice Amount": 10.0,
                    "Issue Date": "2026-01-01",
                    "Due Date": "2026-02-01",
                    "Aging Days": 4,
                },
            ],
        )
        monkeypatch.setattr(preprocessing, "EXCEL_FILE", str(xlsx))
        df = load_and_preprocess()
        assert df.empty

    def test_file_not_found_wraps_runtime_error(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(preprocessing, "EXCEL_FILE", str(tmp_path / "missing.xlsx"))
        with pytest.raises(RuntimeError, match="Preprocessing failed"):
            load_and_preprocess()
