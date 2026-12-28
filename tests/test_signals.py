# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Joystery Ltd
"""A script's own time limit, made with `signal`: it ends a call at once, whatever error its handler raises."""

import signal
import socket
import time
from collections.abc import Callable, Iterator
from functools import partial
from traceback import format_stack
from typing import Any
from urllib.error import URLError
from urllib.request import urlopen

import pytest

from beepyio import Beepy, BeepyNetworkError
from tests.conftest import Serve, http, in_turn

pytestmark = pytest.mark.skipif(not hasattr(signal, "setitimer"), reason="this platform has no alarm")

KEY = "bpy_test_example"
SOON = 0.2


@pytest.fixture
def alarm() -> Iterator[Callable[[Any, float], None]]:
    """`alarm(handler, seconds)` calls the handler once, after that time."""
    before = signal.getsignal(signal.SIGALRM)

    def start(handler: Any, seconds: float) -> None:
        signal.signal(signal.SIGALRM, handler)
        signal.setitimer(signal.ITIMER_REAL, seconds)

    yield start
    signal.setitimer(signal.ITIMER_REAL, 0)
    signal.signal(signal.SIGALRM, before)


Alarm = Callable[[Any, float], None]


def raising(error: BaseException) -> Callable[..., None]:
    def handler(_signal: int, _frame: object) -> None:
        raise error

    return handler


def silent(seen: list[bytes], begin: bytes = b"") -> Callable[[socket.socket, bytes], None]:
    """A server that notes each request, sends `begin` and then nothing."""

    def handler(connection: socket.socket, request: bytes) -> None:
        seen.append(request)
        connection.sendall(begin)
        time.sleep(3)

    return handler


@pytest.mark.parametrize("error", [TimeoutError("mine"), TimeoutError(), OSError("mine"), ValueError("mine")], ids=repr)
@pytest.mark.parametrize("begin", [b"", b"HTTP/1.1 200 OK\r\nContent-Length: 9\r\n\r\n{"], ids=["head", "body"])
def test_the_error_of_a_handler_ends_the_call(serve: Serve, alarm: Alarm, begin: bytes, error: Exception) -> None:
    seen: list[bytes] = []
    client = Beepy(KEY, base_url=serve(silent(seen, begin)))
    began = time.monotonic()
    alarm(raising(error), SOON)
    with pytest.raises(type(error)) as caught:
        client.posts.create(title="T")
    assert caught.value is error
    assert time.monotonic() - began < SOON + 0.5
    assert len(seen) == 1
    assert error.__context__ is None


def test_it_ends_a_wait(serve: Serve, alarm: Alarm) -> None:
    seen: list[bytes] = []
    client = Beepy(KEY, base_url=serve(silent(seen)))
    alarm(raising(TimeoutError("mine")), SOON)
    with pytest.raises(TimeoutError, match="mine"):
        client.asks.wait_for_answer("ask_1", 5)
    assert len(seen) == 1


def test_it_ends_a_tls_handshake(serve: Serve, alarm: Alarm) -> None:
    client = Beepy(KEY, base_url=serve(silent([])).replace("http:", "https:"))
    alarm(raising(TimeoutError("mine")), SOON)
    with pytest.raises(TimeoutError, match="mine"):
        client.key.get()


def test_it_ends_a_request_that_nobody_reads(serve: Serve, alarm: Alarm) -> None:
    client = Beepy(KEY, base_url=serve(silent([])))
    alarm(raising(TimeoutError("mine")), SOON)
    with pytest.raises(TimeoutError, match="mine"):
        client.posts.create(title="Large", body="a" * 20_000_000)


def test_it_leaves_the_other_addresses_alone(alarm: Alarm, monkeypatch: pytest.MonkeyPatch) -> None:
    tried: list[int] = []

    class Socket(socket.socket):
        def connect(self, address: Any) -> None:
            tried.append(address[1])
            time.sleep(self.gettimeout() or 0)
            raise TimeoutError("timed out")

    def addresses(*_: object, **__: object) -> list[Any]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", port)) for port in (1, 2)]

    monkeypatch.setattr(socket, "getaddrinfo", addresses)
    monkeypatch.setattr(socket, "socket", Socket)
    alarm(raising(TimeoutError("mine")), SOON)
    with pytest.raises(TimeoutError, match="mine"):
        Beepy(KEY, base_url="http://localhost", timeout=2).key.get()
    assert tried == [1]


class Limit:
    """Handlers of other kinds than a plain function."""

    def method(self, _signal: int, _frame: object) -> None:
        self.end()

    def __call__(self, *_: object) -> None:
        self.end()

    def end(self) -> None:
        raise TimeoutError("mine")

    def once(self, number: int, _frame: object) -> None:
        signal.signal(number, signal.SIG_DFL)
        self.end()

    def named(self, _name: str, _signal: int, _frame: object) -> None:
        self.end()


@pytest.mark.parametrize(
    "handler", [Limit().method, Limit(), Limit().once, partial(Limit().named, "job"), lambda *_: Limit().end()]
)
def test_any_kind_of_handler(serve: Serve, alarm: Alarm, handler: Any) -> None:
    seen: list[bytes] = []
    client = Beepy(KEY, base_url=serve(silent(seen)))
    alarm(handler, SOON)
    with pytest.raises(TimeoutError, match="mine"):
        client.key.get()
    assert len(seen) == 1


def lets_go(signal_number: int, frame: object) -> None:
    del signal_number, frame
    raise TimeoutError("mine")


def logs_the_stack(_signal: int, frame: Any) -> None:
    frame = format_stack(frame)
    raise TimeoutError("mine")


def walks_up(_signal: int, frame: Any) -> None:
    while frame:
        frame = frame.f_back
    raise OSError("mine")


class LetsGo:
    """The same as an object, a method and a class."""

    def __init__(self, *given: object) -> None:
        if given:
            del given
            raise TimeoutError("mine")

    def __call__(self, *given: object) -> None:
        del given
        raise TimeoutError("mine")

    def method(self, *given: object) -> None:
        del given
        raise TimeoutError("mine")


@pytest.mark.parametrize(
    "handler",
    [lets_go, logs_the_stack, walks_up, partial(lets_go), LetsGo(), LetsGo().method, LetsGo],
    ids=["del", "log", "walk", "partial", "object", "method", "class"],
)
def test_a_handler_that_lets_go_of_the_frame(serve: Serve, alarm: Alarm, handler: Any) -> None:
    seen: list[bytes] = []
    client = Beepy(KEY, base_url=serve(silent(seen)), timeout=2)
    began = time.monotonic()
    alarm(handler, SOON)
    with pytest.raises(OSError, match="mine"):
        client.asks.wait_for_answer("ask_1", 5)
    assert time.monotonic() - began < SOON + 0.5
    assert len(seen) == 1


def closed_port() -> str:
    """An address where nobody listens, so that a call is refused at once."""
    with socket.create_server(("127.0.0.1", 0)) as listener:
        return f"http://127.0.0.1:{listener.getsockname()[1]}"


def failing_urllib(url: str) -> None:
    urlopen(url, timeout=1)  # noqa: S310  the test made the address


def failing_beepy(url: str) -> None:
    Beepy(KEY, base_url=url, max_tries=1).posts.create(title="The job was too slow")


@pytest.mark.parametrize(("tell", "error"), [(failing_urllib, URLError), (failing_beepy, BeepyNetworkError)])
@pytest.mark.parametrize(
    "call", [lambda beepy: beepy.posts.create(title="T"), lambda beepy: beepy.asks.wait_for_answer("ask_1", 5)]
)
def test_a_handler_whose_own_call_fails(
    serve: Serve, alarm: Alarm, tell: Callable[[str], None], error: type[Exception], call: Callable[[Beepy], object]
) -> None:
    """It wants to tell somebody that the job was too slow, and the network is the reason for both."""
    seen: list[bytes] = []
    client = Beepy(KEY, base_url=serve(silent(seen)), timeout=2)
    refused = closed_port()
    began = time.monotonic()
    alarm(lambda *_: tell(refused), SOON)
    with pytest.raises(error) as caught:
        call(client)
    assert time.monotonic() - began < SOON + 0.5
    assert len(seen) == 1
    if isinstance(caught.value, BeepyNetworkError):
        assert caught.value.url == refused


def test_a_handler_whose_own_call_fails_in_a_pause(serve: Serve, alarm: Alarm) -> None:
    seen, handler = in_turn(http(503, {}))
    client = Beepy(KEY, base_url=serve(handler))

    def tell(*_: object) -> None:
        raise BeepyNetworkError("https://example.com", "timeout")

    alarm(tell, SOON * 2)
    with pytest.raises(BeepyNetworkError, match=r"example\.com"):
        client.asks.wait_for_answer("ask_1", 5)
    assert len(seen) == 1


@pytest.mark.parametrize("after", [-0.02, -0.005, -0.001, 0, 0.001, 0.005, 0.02])
def test_it_ends_the_call_close_to_the_limit_of_the_client(serve: Serve, alarm: Alarm, after: float) -> None:
    client = Beepy(KEY, base_url=serve(silent([])), timeout=SOON)
    began = time.monotonic()
    alarm(raising(TimeoutError("mine")), SOON + after)
    with pytest.raises(TimeoutError, match="mine"):
        client.key.get()
    assert time.monotonic() - began < SOON + 0.5


def test_it_ends_a_pause_that_the_signal_does_not_interrupt(serve: Serve, alarm: Alarm) -> None:
    """A signal that comes just before a sleep does not wake it. The same happens when another thread receives it."""
    client = Beepy(KEY, base_url=serve(silent([])), timeout=SOON)
    began = time.monotonic()
    signal.pthread_sigmask(signal.SIG_BLOCK, [signal.SIGALRM])  # in this thread: a thread of the server receives it
    try:
        alarm(raising(TimeoutError("mine")), SOON * 2)
        with pytest.raises(TimeoutError, match="mine"):
            client.key.get()
    finally:
        signal.pthread_sigmask(signal.SIG_UNBLOCK, [signal.SIGALRM])
    assert time.monotonic() - began < SOON * 2 + 0.5


@pytest.mark.parametrize("moment", ["connect", "close"])
def test_it_leaves_no_connection_open(serve: Serve, alarm: Alarm, monkeypatch: pytest.MonkeyPatch, moment: str) -> None:
    """Python may free an open one during a later call, and an error that a handler raises right then is lost."""
    interrupted: list[socket.socket] = []
    base_url = serve(silent([]))
    real = getattr(socket.socket, moment)

    def ring(sock: socket.socket, *args: Any) -> None:
        if not interrupted:
            interrupted.append(sock)
            signal.raise_signal(signal.SIGALRM)
        real(sock, *args)

    alarm(raising(ValueError("mine")), 0)
    monkeypatch.setattr(socket.socket, moment, ring, raising=False)
    with pytest.raises(ValueError, match="mine"):
        Beepy(KEY, base_url=base_url, timeout=SOON).key.get()
    assert [sock.fileno() for sock in interrupted] == [-1]


def test_the_limit_of_the_client_is_still_a_network_error(serve: Serve, alarm: Alarm) -> None:
    seen: list[bytes] = []
    rang: list[int] = []
    failures: list[object] = []
    client = Beepy(
        KEY, base_url=serve(silent(seen)), timeout=SOON, max_tries=2, on_retry=lambda error, *_: failures.append(error)
    )
    alarm(lambda number, _frame: rang.append(number), SOON / 2)  # a handler that raises nothing
    with pytest.raises(BeepyNetworkError) as caught:
        client.key.get()
    assert caught.value.reason == "timeout"
    assert [type(error) for error in failures] == [BeepyNetworkError]
    assert (len(seen), len(rang)) == (2, 1)


def test_a_call_goes_on_after_a_handler_that_raises_nothing(serve: Serve, alarm: Alarm) -> None:
    _, handler = in_turn(http(200, {"id": "k1"}))

    def slow(connection: socket.socket, request: bytes) -> None:
        time.sleep(SOON * 2)
        handler(connection, request)

    client = Beepy(KEY, base_url=serve(slow), max_tries=1)
    alarm(lambda *_: None, SOON)
    assert client.key.get().id == "k1"
