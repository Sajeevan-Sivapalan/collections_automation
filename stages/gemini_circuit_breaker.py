"""
Process-wide circuit breaker for Gemini API calls.

Opens after ``GEMINI_CIRCUIT_FAILURE_THRESHOLD`` consecutive **transient** failures
(see ``is_transient_error``). While open, ``allow_or_raise`` fails fast so the run
does not hammer the API. After ``GEMINI_CIRCUIT_RECOVERY_SEC``, one trial request
is allowed (half-open); success closes the circuit, failure reopens it.

Set ``GEMINI_CIRCUIT_FAILURE_THRESHOLD=0`` in the environment to disable.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from enum import Enum, auto
from typing import TypeVar

from stages.retry_utils import is_transient_error, retry_transient

T = TypeVar("T")

logger = logging.getLogger(__name__)


class GeminiCircuitOpenError(RuntimeError):
    """Raised when the circuit is open and a Gemini call must not proceed."""

    def __init__(self, message: str, *, retry_after_sec: float) -> None:
        super().__init__(message)
        self.retry_after_sec = retry_after_sec


class _State(Enum):
    CLOSED = auto()
    OPEN = auto()
    HALF_OPEN = auto()


class GeminiCircuitBreaker:
    def __init__(self, *, failure_threshold: int, recovery_sec: float) -> None:
        # 0 = disabled (no fail-fast, no counting)
        self._failure_threshold = max(0, failure_threshold)
        self._recovery_sec = max(0.0, recovery_sec) if self._failure_threshold > 0 else 0.0
        self._lock = threading.Lock()
        self._state = _State.CLOSED
        self._consecutive_transient_failures = 0
        self._open_until = 0.0

    @classmethod
    def from_config(cls) -> GeminiCircuitBreaker:
        from config import (
            GEMINI_CIRCUIT_FAILURE_THRESHOLD,
            GEMINI_CIRCUIT_RECOVERY_SEC,
        )

        return cls(
            failure_threshold=GEMINI_CIRCUIT_FAILURE_THRESHOLD,
            recovery_sec=GEMINI_CIRCUIT_RECOVERY_SEC,
        )

    @property
    def enabled(self) -> bool:
        return self._failure_threshold > 0

    def allow_or_raise(self) -> None:
        if not self.enabled:
            return
        with self._lock:
            now = time.monotonic()
            if self._state == _State.OPEN:
                if now >= self._open_until:
                    self._state = _State.HALF_OPEN
                else:
                    wait = self._open_until - now
                    raise GeminiCircuitOpenError(
                        f"Gemini circuit breaker is OPEN; retry after {wait:.1f}s",
                        retry_after_sec=wait,
                    )

    def on_success(self) -> None:
        if not self.enabled:
            return
        with self._lock:
            self._consecutive_transient_failures = 0
            self._state = _State.CLOSED

    def on_failure(self, exc: BaseException) -> None:
        if not self.enabled:
            return
        if not is_transient_error(exc):
            return
        with self._lock:
            self._consecutive_transient_failures += 1
            if self._state == _State.HALF_OPEN:
                self._state = _State.OPEN
                self._open_until = time.monotonic() + self._recovery_sec
                logger.warning(
                    "Gemini circuit breaker: HALF_OPEN trial failed (%s); "
                    "OPEN for %.0fs",
                    type(exc).__name__,
                    self._recovery_sec,
                )
            elif self._consecutive_transient_failures >= self._failure_threshold:
                self._state = _State.OPEN
                self._open_until = time.monotonic() + self._recovery_sec
                logger.warning(
                    "Gemini circuit breaker: %s consecutive transient failures; "
                    "OPEN for %.0fs",
                    self._consecutive_transient_failures,
                    self._recovery_sec,
                )


_breaker: GeminiCircuitBreaker | None = None
_breaker_lock = threading.Lock()


def get_gemini_circuit_breaker() -> GeminiCircuitBreaker:
    global _breaker
    with _breaker_lock:
        if _breaker is None:
            _breaker = GeminiCircuitBreaker.from_config()
        return _breaker


def reset_gemini_circuit_breaker_for_tests() -> None:
    """Clear the lazy singleton (tests only)."""
    global _breaker
    with _breaker_lock:
        _breaker = None


def gemini_retry_transient(
    fn: Callable[[], T],
    *,
    max_attempts: int,
    base_delay_sec: float,
    operation_name: str,
) -> T:
    """
    Like ``retry_transient``, but coordinates with the process-wide Gemini circuit breaker.
    """
    b = get_gemini_circuit_breaker()
    b.allow_or_raise()
    try:
        return retry_transient(
            fn,
            max_attempts=max_attempts,
            base_delay_sec=base_delay_sec,
            operation_name=operation_name,
        )
    except BaseException as exc:
        b.on_failure(exc)
        raise
    else:
        b.on_success()
