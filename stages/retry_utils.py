"""
Transient-error retry helpers for external calls (Gemini, SMTP).

Retries only errors that are commonly transient (rate limits, timeouts, brief
service errors). Logic errors and authentication failures are not retried.
For 429 responses that include ``Please retry in Xs``, the wait uses at least
that suggested delay (plus a small buffer) when it can be parsed from the error text.
"""

from __future__ import annotations

import logging
import re
import socket
import smtplib
import time
from collections.abc import Callable
from typing import TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")

_RETRY_IN_SECONDS = re.compile(r"retry in ([\d.]+)\s*s", re.IGNORECASE)


def suggested_retry_delay_sec(exc: BaseException) -> float | None:
    """
    Parse Google's suggested wait from a 429 / ResourceExhausted body, if present.

    Example detail text: ``Please retry in 17.295596641s.``
    """
    m = _RETRY_IN_SECONDS.search(str(exc))
    if not m:
        return None
    try:
        return float(m.group(1))
    except ValueError:
        return None


def is_transient_error(exc: BaseException) -> bool:
    """
    Return True if ``exc`` is likely worth retrying (network or overload).

    Parameters
    ----------
    exc : BaseException
        The exception raised by the callee.

    Returns
    -------
    bool
        Whether to schedule another attempt.
    """
    if isinstance(
        exc,
        (
            TimeoutError,
            ConnectionError,
            BrokenPipeError,
            socket.timeout,
        ),
    ):
        return True

    if isinstance(exc, OSError) and getattr(exc, "errno", None) in (
        11,  # EAGAIN
        10035,  # WSAEWOULDBLOCK (Windows)
        110,  # ETIMEDOUT (Linux)
    ):
        return True

    if isinstance(exc, (smtplib.SMTPServerDisconnected, smtplib.SMTPConnectError)):
        return True

    try:
        import google.api_core.exceptions as ge

        if isinstance(
            exc,
            (
                ge.TooManyRequests,
                ge.ResourceExhausted,
                ge.ServiceUnavailable,
                ge.DeadlineExceeded,
                ge.InternalServerError,
                ge.Aborted,
            ),
        ):
            return True
    except ImportError:
        pass

    name = type(exc).__name__
    if name in (
        "TooManyRequests",
        "ResourceExhausted",
        "ServiceUnavailable",
        "DeadlineExceeded",
        "InternalServerError",
        "Aborted",
    ):
        return True

    text = str(exc).lower()
    if "429" in text or "503" in text or "502" in text:
        return True
    if "timed out" in text or "timeout" in text or "temporarily" in text:
        return True
    return False


def retry_transient(
    fn: Callable[[], T],
    *,
    max_attempts: int,
    base_delay_sec: float,
    operation_name: str,
) -> T:
    """
    Run ``fn`` until success or retries are exhausted.

    Parameters
    ----------
    fn : Callable[[], T]
        Zero-argument callable (use a lambda to close over arguments).
    max_attempts : int
        Minimum 1; total tries including the first.
    base_delay_sec : float
        Initial backoff before the second try; doubles after each transient failure.
    operation_name : str
        Short label for logs (e.g. ``Gemini classify INV-…``).

    Returns
    -------
    T
        Return value of ``fn``.

    Raises
    ------
    BaseException
        Re-raises the last error if not transient or retries exhausted.
    """
    if max_attempts < 1:
        max_attempts = 1

    last: BaseException | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            return fn()
        except BaseException as exc:
            last = exc
            transient = is_transient_error(exc)
            if attempt >= max_attempts or not transient:
                raise
            exp_backoff = base_delay_sec * (2 ** (attempt - 1))
            suggested = suggested_retry_delay_sec(exc)
            if suggested is not None:
                delay = max(exp_backoff, suggested + 0.5)
            else:
                delay = exp_backoff
            logger.warning(
                f"{operation_name}: attempt {attempt}/{max_attempts} failed "
                f"({type(exc).__name__}: {exc}); retrying in {delay:.1f}s"
            )
            time.sleep(delay)
