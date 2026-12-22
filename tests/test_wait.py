# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Joystery Ltd
"""The wait for an answer, where the kit does not look: the time limit of each call, and an API that misbehaves."""

import asyncio
import json
import socket
from collections.abc import Callable
from typing import Any

import pytest

from beepyio import Ask, Beepy, BeepyApiError, BeepyConfigError, BeepyNetworkError, WaitResult
from beepyio._models import read
from beepyio._wait import until_answered
from tests.conftest import Serve

KEY = "bpy_test_example"
PENDING = read(Ask, {"id": "a1", "status": "pending"})
ANSWERED = read(Ask, {"id": "a1", "status": "answered"})


class Script:
    """Plays one outcome per wait call, on a clock that only the calls and the pauses move."""

    def __init__(self, *outcomes: Ask | Exception, call_takes: float = 0) -> None:
        self.outcomes = list(outcomes)
        self.call_takes = call_takes
        self.time = 1000.0
        self.limits: list[float] = []
        self.pauses: list[float] = []

    async def wait(self, limit: float) -> Ask:
        self.limits.append(limit)
        self.time += min(self.call_takes, limit)
        outcome = self.outcomes.pop(0) if len(self.outcomes) > 1 else self.outcomes[0]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    async def sleep(self, seconds: float) -> None:
        self.pauses.append(seconds)
        self.time += seconds

    def run(self, timeout: float, last: Ask = PENDING) -> WaitResult:
        async def read_last() -> Ask:
            return last

        return asyncio.run(
            until_answered(timeout=timeout, wait=self.wait, get=read_last, sleep=self.sleep, now=lambda: self.time)
        )


def test_no_call_may_outlast_the_wait() -> None:
    script = Script(PENDING, call_takes=20)
    assert script.run(60).end == "open"
    assert script.limits == [35, 35, 18]
    assert script.pauses == [1, 1]
    assert script.time == 1060


def test_an_answer_at_the_last_moment_counts() -> None:
    assert Script(PENDING).run(1, last=ANSWERED).end == "answered"


@pytest.mark.parametrize("named", [0, -5, None])
def test_a_pause_is_never_shorter_than_a_second(named: int | None) -> None:
    script = Script(read(Ask, {"status": "pending", "retry_after_s": named}), ANSWERED)
    script.run(60)
    assert script.pauses == [1]


def test_a_very_long_pause_ends_with_the_wait() -> None:
    script = Script(read(Ask, {"status": "pending", "retry_after_s": 10**30}))
    script.run(60)
    assert script.pauses == [60]


@pytest.mark.parametrize(
    "error",
    [
        BeepyNetworkError("https://a", "redirect"),
        BeepyApiError(401, "invalid_api_key"),
        BeepyApiError(200, "http_200"),
    ],
)
def test_an_error_that_stays_ends_the_wait(error: Exception) -> None:
    script = Script(error)
    with pytest.raises(type(error)) as caught:
        script.run(60)
    assert caught.value is error
    assert (len(script.limits), script.pauses) == (1, [])


@pytest.mark.parametrize(
    "error",
    [
        BeepyNetworkError("https://a", "timeout"),
        BeepyApiError(503, "feature_paused", retry_after_s=60),
        BeepyApiError(429, "limit_exceeded"),
    ],
)
def test_a_busy_api_is_called_again_after_five_seconds(error: Exception) -> None:
    script = Script(error, ANSWERED)
    assert script.run(60).end == "answered"
    assert script.pauses == [5]


def answers(*bodies: dict[str, Any]) -> tuple[list[bytes], Callable[[socket.socket, bytes], None]]:
    """The first line of each request, and a handler that gives one body after the other."""
    seen: list[bytes] = []

    def handler(connection: socket.socket, request: bytes) -> None:
        body = json.dumps(bodies[len(seen)]).encode()
        seen.append(request.split(b"\r\n")[0])
        connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n%s" % (len(body), body))

    return seen, handler


def test_an_ask_that_is_answered_needs_no_call() -> None:
    assert Beepy(KEY, base_url="http://127.0.0.1:1").asks.wait_for_answer(ANSWERED) == WaitResult(
        ask=ANSWERED, end="answered"
    )


def test_an_ask_that_is_pending_is_waited_for_by_its_id(serve: Serve) -> None:
    seen, handler = answers({"id": "a1", "status": "expired"})
    assert Beepy(KEY, base_url=serve(handler)).asks.wait_for_answer(PENDING).end == "expired"
    assert seen == [b"GET /v1/asks/a1/wait HTTP/1.1"]


@pytest.mark.parametrize("timeout", [0, -1, float("nan"), float("inf"), "60", None])
def test_a_bad_time_limit_is_refused_before_the_ask_is_sent(timeout: Any) -> None:
    asks = Beepy(KEY, base_url="http://127.0.0.1:1").asks
    with pytest.raises(BeepyConfigError, match="timeout"):
        asks.create_and_wait(title="Ship it?", questions=[{"key": "confirm"}], timeout=timeout)
    with pytest.raises(BeepyConfigError, match="timeout"):
        asks.wait_for_answer(ANSWERED, timeout)
