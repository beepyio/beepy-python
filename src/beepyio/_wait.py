# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Joystery Ltd
"""Waiting until an ask is answered, over as many calls as it takes."""

from collections.abc import Callable

from beepyio._errors import BeepyApiError, BeepyNetworkError
from beepyio._models import Ask, WaitResult

WAIT_CALL_S = 35.0  # the API holds a wait call for up to 20 seconds
LAST_READ_S = 10.0
_PAUSE_S = 1
_BUSY_PAUSE_S = 5


def _is_busy(error: BeepyApiError | BeepyNetworkError) -> bool:
    """Whether the ask may still get its answer although this call failed."""
    if isinstance(error, BeepyNetworkError):
        return error.reason != "redirect"
    return error.status == 429 or error.status >= 500


def until_answered(
    *,
    timeout: float,
    wait: Callable[[float], Ask],
    get: Callable[[], Ask],
    sleep: Callable[[float], None],
    now: Callable[[], float],
) -> WaitResult:
    """Calls `wait` with its time limit until the ask is no longer pending. When the time is up, `get` decides."""
    deadline = now() + timeout
    while (left := deadline - now()) > 0:
        try:
            ask = wait(min(WAIT_CALL_S, left))
        except (BeepyApiError, BeepyNetworkError) as error:
            if not _is_busy(error):
                raise
            pause = _BUSY_PAUSE_S
        else:
            if ask.status != "pending":
                return WaitResult(ask=ask, end=ask.status)
            pause = max(_PAUSE_S, ask.retry_after_s or 0)
        left = deadline - now()
        if left > 0:
            sleep(min(pause, left))
    ask = get()
    return WaitResult(ask=ask, end="open" if ask.status == "pending" else ask.status)
