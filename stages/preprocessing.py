"""
Stage 1 + 2: Load Excel file, clean and filter to eligible invoices only.

Assumptions documented:
- Records with Document Number NOT starting with 'INV-' are silently dropped
  (CRD- prefix = credit memos, DEB- prefix = debit memos)
- Aging Days = 0 means not yet overdue — excluded
- Issue Date and Due Date may be Excel serial integers or native Excel datetimes — both are
  converted to datetime; rows with missing dates after conversion are dropped with a warning.
- Invoice Amount floating point noise rounded to 2dp
- Duplicate Document Numbers: keep first occurrence, log a warning
- Missing Customer Email or Invoice Amount: drop row, log a warning
- Reminder cadence uses exact aging days (4, 6, 8, 10) plus escalation (>10).
  Other positive aging values (for example 5, 7, 9) are excluded from this run's
  reminders and are written to the ``ignored`` eligibility bucket.
"""

import logging
from pathlib import Path

import pandas as pd

from config import EXCEL_FILE, SHEET_NAME

logger = logging.getLogger(__name__)

_RENAME_MAP = {
    "Customer Name": "customer_name",
    "Customer Email": "customer_email",
    "Document Number": "document_number",
    "Invoice Amount": "invoice_amount",
    "Issue Date": "issue_date",
    "Due Date": "due_date",
    "Aging Days": "aging_days",
}


def _series_to_ar_dates(series: pd.Series) -> pd.Series:
    """
    Convert a column to timezone-naive datetimes.

    Supports Excel day serials (numeric with ``unit='D'``, ``origin='1899-12-30'``) and
    values already stored as datetimes or parseable date strings (typical ``read_excel``).
    """
    if pd.api.types.is_datetime64_any_dtype(series):
        return pd.to_datetime(series, errors="coerce")

    numeric = pd.to_numeric(series, errors="coerce")
    num_mask = numeric.notna()
    out = pd.Series(pd.NaT, index=series.index, dtype="datetime64[ns]")
    if num_mask.any():
        out.loc[num_mask] = pd.to_datetime(
            numeric.loc[num_mask], unit="D", origin="1899-12-30", errors="coerce"
        )
    rest = ~num_mask
    if rest.any():
        out.loc[rest] = pd.to_datetime(series.loc[rest], errors="coerce")
    return out


def load_and_preprocess(
    *,
    excel_path: str | Path | None = None,
    sheet_name: str | None = None,
) -> pd.DataFrame:
    """
    Load the AR Excel sheet, normalize columns, and return overdue INV- rows only.

    Parameters
    ----------
    excel_path : str | Path | None
        Workbook path; defaults to ``EXCEL_FILE`` from config.
    sheet_name : str | None
        Sheet name; defaults to ``SHEET_NAME`` from config.

    Returns
    -------
    pd.DataFrame
        Cleaned data with snake_case columns and datetime dates.

    Raises
    ------
    RuntimeError
        If the file cannot be read, required columns are missing, or conversion fails.
    """
    path = Path(excel_path if excel_path is not None else EXCEL_FILE)
    sheet = sheet_name if sheet_name is not None else SHEET_NAME

    try:
        if not path.is_file():
            raise FileNotFoundError(f"Excel file not found: {path.resolve()}")

        logger.info(f"Loading Excel: {path.resolve()} (sheet={sheet!r})")
        df = pd.read_excel(path, sheet_name=sheet, engine="openpyxl")
        missing = [c for c in _RENAME_MAP if c not in df.columns]
        if missing:
            raise ValueError(f"Missing expected columns: {missing}")

        df = df.rename(columns=_RENAME_MAP)

        before_inv = len(df)
        df = df[df["document_number"].astype(str).str.startswith("INV-")].copy()
        dropped_non_inv = before_inv - len(df)
        if dropped_non_inv:
            logger.info(f"Dropped {dropped_non_inv} non-INV document rows (e.g. CRD-, DEB-).")

        before_overdue = len(df)
        df = df[df["aging_days"].astype(int) != 0].copy()
        dropped_not_overdue = before_overdue - len(df)
        if dropped_not_overdue:
            logger.info(f"Dropped {dropped_not_overdue} rows with Aging Days == 0 (not overdue).")

        df["invoice_amount"] = pd.to_numeric(df["invoice_amount"], errors="coerce").round(2)

        df["issue_date"] = _series_to_ar_dates(df["issue_date"])
        df["due_date"] = _series_to_ar_dates(df["due_date"])

        bad_dates = df["issue_date"].isna() | df["due_date"].isna()
        if bad_dates.any():
            n_bad_dt = int(bad_dates.sum())
            logger.warning(
                f"Dropping {n_bad_dt} row(s) with invalid or unparseable Issue Date or Due Date "
                f"after Excel serial conversion."
            )
            df = df[~bad_dates].copy()

        dup_mask = df["document_number"].duplicated(keep="first")
        if dup_mask.any():
            n_dup = int(dup_mask.sum())
            dup_docs = df.loc[dup_mask, "document_number"].tolist()
            logger.warning(
                f"Duplicate document_number: dropping {n_dup} duplicate row(s) after first "
                f"occurrence. Examples: {dup_docs[:5]}"
            )
            df = df[~df["document_number"].duplicated(keep="first")].copy()

        missing_email = df["customer_email"].isna() | (df["customer_email"].astype(str).str.strip() == "")
        missing_amount = df["invoice_amount"].isna()
        drop_idx = missing_email | missing_amount
        if drop_idx.any():
            n_bad = int(drop_idx.sum())
            logger.warning(f"Dropping {n_bad} row(s) with missing customer_email or invoice_amount.")
            df = df[~drop_idx].copy()

        keep_cols = [
            "customer_name",
            "customer_email",
            "document_number",
            "invoice_amount",
            "issue_date",
            "due_date",
            "aging_days",
        ]
        df = df[keep_cols].reset_index(drop=True)
        logger.info(
            f"Preprocess done: {len(df)} eligible overdue INV- row(s) "
            f"(columns: {', '.join(keep_cols)})"
        )
        return df

    except Exception as exc:
        raise RuntimeError(f"Preprocessing failed: {exc}") from exc
