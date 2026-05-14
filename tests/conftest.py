"""Pytest configuration: quiet noisy loggers during unit tests."""

import logging

import pytest


@pytest.fixture(autouse=True)
def _quiet_stage_loggers() -> None:
    logging.getLogger("stages.decision_engine").setLevel(logging.CRITICAL)
    logging.getLogger("stages.preprocessing").setLevel(logging.CRITICAL)
    logging.getLogger("stages.eligibility").setLevel(logging.CRITICAL)
