"""Unit tests for ``stages.decision_engine.apply_decision``."""

import pandas as pd
import pytest

from stages.decision_engine import apply_decision


def _base_row(**kwargs: object) -> dict:
    base = {
        "document_number": "INV-1",
        "customer_name": "X",
        "reply_found": False,
        "classification_failed": False,
        "classification": None,
        "human_review_ai": None,
        "ai_reason": None,
    }
    base.update(kwargs)
    return base


def test_empty_input_adds_columns() -> None:
    df = pd.DataFrame()
    out = apply_decision(df)
    assert "human_review_final" in out.columns
    assert "review_reason" in out.columns
    assert len(out) == 0


def test_no_reply_auto_proceed() -> None:
    df = pd.DataFrame([_base_row(reply_found=False)])
    out = apply_decision(df)
    assert not out.iloc[0]["human_review_final"]
    assert "proceed automatically" in out.iloc[0]["review_reason"]


def test_classification_failed() -> None:
    df = pd.DataFrame([_base_row(reply_found=True, classification_failed=True)])
    out = apply_decision(df)
    assert out.iloc[0]["human_review_final"]
    assert "Classification failed" in out.iloc[0]["review_reason"]


def test_no_meaningful_response_defaults_to_review_when_flag_missing() -> None:
    df = pd.DataFrame(
        [
            _base_row(
                reply_found=True,
                classification="no_meaningful_response",
                human_review_ai=None,
                ai_reason=None,
            )
        ]
    )
    out = apply_decision(df)
    assert out.iloc[0]["human_review_final"]
    assert "Low-signal" in out.iloc[0]["review_reason"]


def test_no_meaningful_response_human_review_false_proceeds() -> None:
    df = pd.DataFrame(
        [
            _base_row(
                reply_found=True,
                classification="no_meaningful_response",
                human_review_ai=False,
                ai_reason="Spam unrelated to AP.",
            )
        ]
    )
    out = apply_decision(df)
    assert not out.iloc[0]["human_review_final"]
    assert "Spam unrelated" in out.iloc[0]["review_reason"]


def test_payment_promised_requires_human_review() -> None:
    df = pd.DataFrame(
        [
            _base_row(
                reply_found=True,
                classification="payment_promised",
                ai_reason="Customer promised Friday payment.",
            )
        ]
    )
    out = apply_decision(df)
    assert out.iloc[0]["human_review_final"]
    assert "Friday" in out.iloc[0]["review_reason"]


def test_missing_classification_string_treated_as_failure() -> None:
    df = pd.DataFrame([_base_row(reply_found=True, classification="", classification_failed=False)])
    out = apply_decision(df)
    assert out.iloc[0]["human_review_final"]
    assert "Classification failed" in out.iloc[0]["review_reason"]
