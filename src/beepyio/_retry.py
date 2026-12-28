# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Joystery Ltd
"""When another try can help, and how long to wait before it."""

import random
from collections.abc import Awaitable, Callable
from typing import TypeVar

from beepyio._errors import BeepyApiError, BeepyError, BeepyNetworkError
from beepyio._signals import from_signal_handler

T = TypeVar("T")

_LONGEST_WAIT_S = 10


def can_help(error: BeepyApiError | BeepyNetworkError) -> bool:
    """Whether the same request may get another answer."""
    if isinstance(error, BeepyNetworkError):
        return error.reason != "redirect"
    if error.status >= 500:
        return error.code != "feature_paused"
    if error.status == 429:
        return error.problem is None or error.code == "rate_limited"
    return error.status == 409 and error.code == "idempotency_in_progress"


def wait_before(next_try: int, error: BeepyApiError | BeepyNetworkError) -> float:
    """The seconds the API named, else 1 or 2 and up to a quarter more, so that callers do not come back together."""
    if isinstance(error, BeepyApiError) and error.retry_after_s is not None:
        return error.retry_after_s
    return (1 if next_try == 2 else 2) * (1 + random.random() / 4)  # noqa: S311  spreads load, hides nothing


async def with_retries(
    attempt: Callable[[int], Awaitable[T]],
    *,
    max_tries: int,
    sleep: Callable[[float], Awaitable[None]],
    on_retry: Callable[[BeepyError, float, int], None] | None,
    time_left: Callable[[], float],
) -> T:
    """Calls `attempt` with the number of the try until it returns, or until another try cannot help.

    A wait that would not end in the seconds of `time_left` is not begun.
    """
    number = 1
    while True:
        try:
            return await attempt(number)
        except (BeepyApiError, BeepyNetworkError) as error:
            if from_signal_handler(error) is not None:
                raise
            wait = wait_before(number + 1, error)
            if number >= max_tries or wait > min(_LONGEST_WAIT_S, time_left()) or not can_help(error):
                raise
            failure = error
        number += 1
        if on_retry is not None:
            on_retry(failure, wait, number)
        await sleep(wait)
