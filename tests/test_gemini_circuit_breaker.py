"""Unit tests for the Gemini circuit breaker (no live API)."""

import time

import pytest

from stages.gemini_circuit_breaker import (
    GeminiCircuitBreaker,
    GeminiCircuitOpenError,
    gemini_retry_transient,
    reset_gemini_circuit_breaker_for_tests,
)
from stages.retry_utils import is_transient_error


def test_disabled_breaker_never_opens() -> None:
    b = GeminiCircuitBreaker(failure_threshold=0, recovery_sec=60)
    for _ in range(20):
        b.allow_or_raise()
        b.on_failure(RuntimeError("503 unavailable"))
    b.on_success()


def test_opens_after_consecutive_transient_failures() -> None:
    b = GeminiCircuitBreaker(failure_threshold=3, recovery_sec=30)
    exc = RuntimeError("429 too many requests")
    assert is_transient_error(exc)
    b.allow_or_raise()
    b.on_failure(exc)
    b.allow_or_raise()
    b.on_failure(exc)
    b.allow_or_raise()
    b.on_failure(exc)
    with pytest.raises(GeminiCircuitOpenError) as ei:
        b.allow_or_raise()
    assert ei.value.retry_after_sec > 0


def test_success_resets_failure_count() -> None:
    b = GeminiCircuitBreaker(failure_threshold=2, recovery_sec=30)
    exc = RuntimeError("503")
    b.on_failure(exc)
    b.on_success()
    b.on_failure(exc)
    b.allow_or_raise()
    b.on_failure(exc)
    with pytest.raises(GeminiCircuitOpenError):
        b.allow_or_raise()


def test_non_transient_failure_does_not_count() -> None:
    b = GeminiCircuitBreaker(failure_threshold=2, recovery_sec=30)
    b.on_failure(ValueError("bad json"))
    b.on_failure(ValueError("bad json"))
    b.allow_or_raise()


def test_gemini_retry_transient_success_uses_shared_breaker() -> None:
    reset_gemini_circuit_breaker_for_tests()

    def ok():
        return 7

    assert (
        gemini_retry_transient(
            ok,
            max_attempts=1,
            base_delay_sec=0.01,
            operation_name="unit",
        )
        == 7
    )


def test_recovery_half_open_then_close() -> None:
    b = GeminiCircuitBreaker(failure_threshold=2, recovery_sec=0.05)
    exc = RuntimeError("503")
    b.on_failure(exc)
    b.on_failure(exc)
    with pytest.raises(GeminiCircuitOpenError):
        b.allow_or_raise()
    time.sleep(0.07)
    b.allow_or_raise()
    b.on_success()
    b.allow_or_raise()
