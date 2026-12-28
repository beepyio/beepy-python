# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Joystery Ltd
"""What `urllib` does not do by itself: refuse a redirect, and hold one time limit over a whole call."""

import asyncio
import errno
import socket
import ssl
import time
import traceback
from collections.abc import Coroutine
from contextlib import suppress
from functools import partial
from typing import Any

import pytest

from beepyio import AsyncBeepy, Beepy, BeepyApiError, BeepyError, BeepyNetworkError
from beepyio._http import _tls_context
from tests.conftest import Serve

KEY = "bpy_test_example"
OK = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{}"
REFUSED, RESET = (errno.errorcode[code] for code in (errno.ECONNREFUSED, errno.ECONNRESET))  # other names on Windows


def send(answer: bytes, connection: socket.socket, _request: bytes) -> None:
    connection.sendall(answer)


def reason_of(base_url: str, timeout: float = 5) -> str:
    with pytest.raises(BeepyNetworkError) as caught:
        Beepy(KEY, base_url=base_url, timeout=timeout, max_tries=1).key.get()
    return caught.value.reason


def test_a_redirect_is_refused_and_the_key_goes_nowhere(serve: Serve) -> None:
    seen: list[bytes] = []

    def target(connection: socket.socket, request: bytes) -> None:
        seen.append(request)
        connection.sendall(OK)

    location = serve(target)
    for status in (301, 302, 303, 307, 308):
        answer = f"HTTP/1.1 {status} Moved\r\nLocation: {location}\r\nContent-Length: 0\r\n\r\n".encode()
        assert reason_of(serve(partial(send, answer))) == "redirect"
    assert seen == []


@pytest.mark.parametrize("start", [b"HTTP/1.1 200 OK\r\nX-Slow: ", b"HTTP/1.1 200 OK\r\nContent-Length: 99\r\n\r\n"])
def test_an_answer_that_drips_in_ends_at_the_time_limit(serve: Serve, start: bytes) -> None:
    def drip(connection: socket.socket, _: bytes) -> None:
        connection.sendall(start)
        for _turn in range(40):
            time.sleep(0.05)
            connection.sendall(b"a")

    base_url = serve(drip)
    began = time.monotonic()
    assert reason_of(base_url, timeout=0.3) == "timeout"
    assert 0.25 < time.monotonic() - began < 1


def test_a_request_nobody_reads_ends_at_the_time_limit(serve: Serve) -> None:
    base_url = serve(lambda _connection, _request: time.sleep(2))
    began = time.monotonic()
    with pytest.raises(BeepyNetworkError) as caught:
        Beepy(KEY, base_url=base_url, timeout=0.3, max_tries=1).posts.create(title="Large", body="a" * 20_000_000)
    assert caught.value.reason == "timeout"
    assert time.monotonic() - began < 1


def test_a_silent_tls_handshake_ends_at_the_time_limit(serve: Serve) -> None:
    base_url = serve(lambda _connection, _request: time.sleep(2)).replace("http:", "https:")
    began = time.monotonic()
    assert reason_of(base_url, timeout=0.3) == "timeout"
    assert time.monotonic() - began < 1


def test_a_silent_address_leaves_time_for_the_next_one(serve: Serve, monkeypatch: pytest.MonkeyPatch) -> None:
    port = int(serve(lambda connection, _: connection.sendall(OK)).rpartition(":")[2])
    silent = 1

    class Socket(socket.socket):
        def connect(self, address: Any) -> None:
            if address[1] == silent:
                time.sleep(self.gettimeout() or 0)
                raise TimeoutError
            super().connect(address)

    def addresses(*_: object, **__: object) -> list[Any]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", p)) for p in (silent, port)]

    monkeypatch.setattr(socket, "getaddrinfo", addresses)
    monkeypatch.setattr(socket, "socket", Socket)
    assert Beepy(KEY, base_url="http://localhost", timeout=2, max_tries=1).key.get().id == ""


@pytest.mark.parametrize("kind", [Beepy, AsyncBeepy])
def test_no_call_goes_over_the_connection_of_an_earlier_one(serve: Serve, kind: type[Beepy | AsyncBeepy]) -> None:
    """One that is kept may be dead when the next call needs it, and nothing says so until the time is up."""
    seen: list[bytes] = []

    def answers_once(connection: socket.socket, request: bytes) -> None:
        seen.append(request)
        connection.sendall(OK.replace(b"\r\n\r\n", b"\r\nConnection: keep-alive\r\n\r\n"))
        connection.settimeout(3)
        with suppress(OSError):  # it stays open, and nobody answers on it any more
            while more := connection.recv(65_536):
                seen.append(more)

    client = kind(KEY, base_url=serve(answers_once), timeout=1, max_tries=1)

    async def calls() -> None:
        for _ in range(3):
            answer = client.request("GET", "/v1/key")
            assert (await answer if isinstance(answer, Coroutine) else answer).status == 200

    asyncio.run(calls())
    assert len(seen) == 3
    assert all(b"\r\nConnection: close\r\n" in request for request in seen)


def test_a_lost_answer_is_a_network_error(serve: Serve) -> None:
    half = b"HTTP/1.1 200 OK\r\nContent-Length: 20\r\n\r\n{"
    assert reason_of(serve(lambda _connection, _request: None)) in ("RemoteDisconnected", RESET)
    assert reason_of(serve(lambda connection, _: connection.sendall(half))) == "IncompleteRead"
    assert reason_of(serve(lambda connection, _: connection.sendall(b"no http\r\n\r\n"))) == "BadStatusLine"
    with socket.create_server(("127.0.0.1", 0)) as closed:
        port = closed.getsockname()[1]
    assert reason_of(f"http://127.0.0.1:{port}") == REFUSED


def test_certificates_are_checked() -> None:
    context = _tls_context()
    assert context.verify_mode is ssl.CERT_REQUIRED
    assert context.check_hostname


def test_an_error_leads_to_no_frame_of_urllib(serve: Serve) -> None:
    with pytest.raises(BeepyNetworkError) as caught:
        Beepy(KEY, base_url=serve(lambda _connection, _request: None), max_tries=1).key.get()
    error = caught.value
    assert error.__cause__ is None
    assert error.__context__ is None
    assert not [f for f in traceback.extract_tb(error.__traceback__) if "urllib" in f.filename]
    kept = [value for frame, _ in traceback.walk_tb(error.__traceback__) for value in frame.f_locals.values()]
    assert not [value for value in kept if isinstance(value, Exception) and value is not error]


class JobTimeLimit(BaseException):
    """What a job runner raises in the middle of a call."""


@pytest.mark.parametrize("during", ["_open_socket", "close"])  # the second one while another error is handled
@pytest.mark.parametrize("kind", [KeyboardInterrupt, JobTimeLimit, RuntimeError])
def test_a_call_that_is_interrupted_shows_no_key(
    monkeypatch: pytest.MonkeyPatch, kind: type[BaseException], during: str
) -> None:
    def interrupt(*_: object) -> None:
        raise kind("stop")

    monkeypatch.setattr(f"beepyio._http._HTTPConnection.{during}", interrupt)
    with pytest.raises(kind, match="stop") as caught:
        Beepy(KEY, base_url="http://127.0.0.1:1").key.get()
    reports = [caught.value, caught.value.__context__]
    frames = [f for error in reports if error for f, _ in traceback.walk_tb(error.__traceback__)]
    assert len(frames) > 2
    assert not [f for f in frames if KEY in repr(f.f_locals)]


def test_the_key_is_in_no_error(serve: Serve) -> None:
    def echo(connection: socket.socket, request: bytes) -> None:
        connection.sendall(b"HTTP/1.1 " + request.replace(b"\r\n", b" ") + b"\r\n\r\n")

    with pytest.raises(BeepyNetworkError) as caught:
        Beepy(KEY, base_url=serve(echo), max_tries=1).key.get()
    assert KEY not in f"{caught.value} {caught.value!r} {vars(caught.value)}"


@pytest.mark.parametrize("answer", [b"", b"HTTP/1.1 422 No\r\nContent-Length: 0\r\n\r\n", OK.replace(b"{}", b"[]")])
def test_the_key_is_in_no_variable_of_a_crash_report(serve: Serve, answer: bytes) -> None:
    client = Beepy(KEY, base_url=serve(partial(send, answer)), max_tries=1)
    with pytest.raises(BeepyError) as caught:
        client.key.get()
    frames = [frame for frame, _ in traceback.walk_tb(caught.value.__traceback__)]
    assert len(frames) > 2
    assert not [frame for frame in frames if KEY in repr(frame.f_locals)]


@pytest.mark.parametrize(
    ("header", "waits"), [("3", 3), ("0", 0), ("1.5", None), ("-1", None), ("9" * 5000, 2**63 - 1)]
)
def test_only_a_whole_number_is_a_retry_after(serve: Serve, header: str, waits: int | None) -> None:
    answer = f"HTTP/1.1 503 No\r\nRetry-After: {header}\r\nContent-Length: 0\r\n\r\n".encode()
    with pytest.raises(BeepyApiError) as caught:
        Beepy(KEY, base_url=serve(lambda connection, _: connection.sendall(answer)), max_tries=1).key.get()
    assert caught.value.code == "http_503"
    assert caught.value.retry_after_s == waits


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "LOCALHOST", "[::1]"])
@pytest.mark.parametrize("scheme", ["http", "https"])
def test_no_proxy_hears_of_a_call_to_this_computer(
    serve: Serve, monkeypatch: pytest.MonkeyPatch, scheme: str, host: str
) -> None:
    seen: list[bytes] = []
    proxy = serve(lambda _connection, request: seen.append(request))
    for name in ("no_proxy", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
    for name in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(name, proxy)
    with socket.create_server(("127.0.0.1", 0)) as closed:
        port = closed.getsockname()[1]
    assert reason_of(f"{scheme}://{host}:{port}") == REFUSED
    assert seen == []
