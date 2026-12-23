# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Joystery Ltd
"""`AsyncBeepy`, where the kit does not look: threads, event loops, and calls that are cancelled."""

import ast
import asyncio
import errno
import functools
import inspect
import json
import os
import re
import socket
import ssl
import subprocess
import sys
import threading
import time
import traceback
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any

import pytest

from beepyio import (
    AsyncBeepy,
    Beepy,
    BeepyApiError,
    BeepyConfigError,
    BeepyError,
    BeepyNetworkError,
    WaitResult,
    _client,
)
from tests.conftest import Serve, http, in_turn
from tests.test_tls import certificate  # noqa: F401  a fixture

KEY = "bpy_test_example"
QUESTIONS = [{"key": "confirm", "options": [{"key": "approve", "label": "Approve"}, {"key": "deny", "label": "Deny"}]}]
APPROVED = {"answers": {"confirm": {"options": ["approve"]}}}
AT_ONCE = 1  # second: a call that is not cut ends after 2 or more

Call = Callable[[AsyncBeepy], Coroutine[Any, Any, object]]


def our_threads() -> list[threading.Thread]:
    return [thread for thread in threading.enumerate() if thread.name == "beepy"]


def all_threads_end(within: float = 2) -> bool:
    end = time.monotonic() + within
    while our_threads() and time.monotonic() < end:
        time.sleep(0.005)
    return not our_threads()


class Silent:
    """A server that reads a request and then says nothing until the client goes away."""

    def __init__(self) -> None:
        self.requests: list[bytes] = []
        self.has_request = threading.Event()
        self.is_left = threading.Event()

    def __call__(self, connection: socket.socket, request: bytes) -> None:
        self.requests.append(request)
        self.has_request.set()
        connection.settimeout(5)
        try:
            while connection.recv(65_536):
                pass
        except TimeoutError:
            return
        except OSError:
            pass
        self.is_left.set()


async def cancelled(call: Coroutine[Any, Any, object], when: Callable[[], object]) -> float:
    """Cancels a call as soon as `when` returns, and gives the seconds until it ended."""
    task = asyncio.ensure_future(call)
    await asyncio.to_thread(when)
    began = time.monotonic()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    return time.monotonic() - began


# What a caller sees


def test_it_has_every_method_of_the_blocking_client() -> None:
    def methods(client: Beepy | AsyncBeepy) -> dict[str, Any]:
        parts = {"": client, **{name: part for name, part in vars(client).items() if not name.startswith("_")}}
        return {
            f"{part_name}.{name}": method
            for part_name, part in parts.items()
            for name, method in inspect.getmembers(part, inspect.ismethod)
            if not name.startswith("_") and name != "from_env"
        }

    blocking, awaited = methods(Beepy(KEY)), methods(AsyncBeepy(KEY))
    assert len(blocking) > 20
    assert awaited.keys() == blocking.keys()
    for name, method in awaited.items():
        assert inspect.iscoroutinefunction(method), name
        assert inspect.signature(method) == inspect.signature(blocking[name]), name
        assert method.__doc__ == blocking[name].__doc__, name


def test_every_part_of_both_clients_has_a_comment() -> None:
    tree = ast.parse(Path(_client.__file__).read_text("utf-8"))
    for made in [node for node in tree.body if isinstance(node, ast.ClassDef) and node.name in ("Beepy", "AsyncBeepy")]:
        setup = next(n for n in made.body if isinstance(n, ast.FunctionDef) and n.name == "_add_resources")
        kinds = [type(node) for node in setup.body]
        assert kinds == [ast.Assign, ast.Expr] * 5, made.name


def test_the_printed_client_holds_no_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BEEPY_API_KEY", KEY)
    monkeypatch.setenv("BEEPY_API_URL", "http://127.0.0.1:1")
    client = AsyncBeepy.from_env()
    assert repr(client) == "AsyncBeepy(base_url='http://127.0.0.1:1')"
    assert not [part for part in vars(client).values() if KEY in repr(part)]


def test_async_with_gives_the_client(serve: Serve) -> None:
    seen, handler = in_turn(http(201, {"id": "p1"}))

    async def main() -> str:
        async with AsyncBeepy(KEY, base_url=serve(handler)) as beepy:
            assert isinstance(beepy, AsyncBeepy)
            return (await beepy.posts.create(title="Deploy finished")).id

    assert asyncio.run(main()) == "p1"
    assert len(seen) == 1


def test_a_wrong_argument_raises_at_the_await_and_sends_nothing() -> None:
    beepy = AsyncBeepy(KEY, base_url="http://127.0.0.1:1")
    call = beepy.asks.create_and_wait(title="Ship it?", questions=QUESTIONS, timeout=0)
    with pytest.raises(BeepyConfigError, match="timeout"):
        asyncio.run(call)
    with pytest.raises(BeepyConfigError, match="post_id"):
        asyncio.run(beepy.posts.get(""))
    with pytest.raises(BeepyConfigError, match="path"):
        asyncio.run(beepy.request("GET", "/v2"))


def test_a_forgotten_await_is_no_approval(serve: Serve) -> None:
    seen, handler = in_turn(http(201, {"id": "a1", "status": "answered", "answer": APPROVED}))
    beepy = AsyncBeepy(KEY, base_url=serve(handler))
    call: Any = beepy.asks.create_and_wait(title="Ship it?", questions=QUESTIONS)
    with pytest.raises(AttributeError):
        call.approved()
    assert "AsyncAsks.create_and_wait" in repr(call)
    call.close()
    assert seen == []


@pytest.mark.parametrize(
    ("line", "fault"),
    [
        ("print(await beepy.posts.create(title='a').id)", "attr-defined"),
        ("print((await beepy.posts.create(title='a')).id)", None),
        ("print((await beepy.asks.create_and_wait(title='a', questions=[])).approved())", None),
        ("print(beepy.asks.create_and_wait(title='a', questions=[]).approved())", "attr-defined"),
        ("await beepy.posts.create(title=1)", "arg-type"),
        ("await beepy.posts.create(titel='a')", "call-arg"),
        ("beepy.posts.create(title='a')", "unused-coroutine"),
        ("post: str = await beepy.request('GET', '/v1/posts')", "assignment"),
        ("for post in (await beepy.posts.list(limit=2)).data: print(post.id.upper())", None),
    ],
)
def test_what_mypy_says(tmp_path: Path, line: str, fault: str | None) -> None:
    script = tmp_path / "script.py"
    start = "from beepyio import AsyncBeepy\n\nasync def main(beepy: AsyncBeepy) -> None:\n    "
    script.write_text(start + line + "\n", "utf-8")
    command = [sys.executable, "-m", "mypy", "--strict", "--config-file=", str(script)]
    done = subprocess.run(command, capture_output=True, text=True, check=False)  # noqa: S603
    assert re.findall(r"error: .*\[([\w-]+)\]", done.stdout) == ([fault] if fault else []), done.stdout


# Retries


def test_on_retry_is_called_in_the_event_loop(serve: Serve) -> None:
    seen, handler = in_turn(http(503, b"", "Retry-After: 0"), http(200, {"id": "key"}))
    heard: list[tuple[str, float, int, bool]] = []

    def on_retry(error: BeepyError, wait: float, next_try: int) -> None:
        heard.append((str(error), wait, next_try, asyncio.current_task() is not None))

    beepy = AsyncBeepy(KEY, base_url=serve(handler), on_retry=on_retry)
    assert asyncio.run(beepy.key.get()).id == "key"
    assert heard == [("http_503", 0, 2, True)]
    assert len(seen) == 2


async def hears(_error: BeepyError, _wait: float, _next_try: int) -> None:
    raise AssertionError


class Hears:
    async def __call__(self, _error: BeepyError, _wait: float, _next_try: int) -> None:
        raise AssertionError


@pytest.mark.parametrize("on_retry", [hears, Hears(), Hears().__call__, functools.partial(hears)])
def test_an_async_on_retry_is_refused(on_retry: Any) -> None:
    with pytest.raises(BeepyConfigError, match="on_retry"):
        AsyncBeepy(KEY, on_retry=on_retry)


@pytest.mark.parametrize("fails", [2, 9])
def test_no_thread_left_is_a_network_error_that_is_tried_again(
    serve: Serve, monkeypatch: pytest.MonkeyPatch, fails: int
) -> None:
    seen, handler = in_turn(http(201, {"id": "p1"}))
    starts, start = [], threading.Thread.start

    def refuse(thread: threading.Thread) -> None:
        if thread.name == "beepy":
            starts.append(thread)
            if len(starts) <= fails:
                raise RuntimeError("can't start new thread")
        start(thread)

    monkeypatch.setattr(threading.Thread, "start", refuse)
    beepy = AsyncBeepy(KEY, base_url=serve(handler))
    pauses: list[float] = []

    async def pause(wait: float) -> None:
        pauses.append(wait)

    beepy._http.sleep = pause
    if fails == 2:
        assert asyncio.run(beepy.posts.create(title="Deploy finished")).id == "p1"
    else:
        with pytest.raises(BeepyNetworkError) as caught:
            asyncio.run(beepy.posts.create(title="Deploy finished"))
        assert caught.value.reason == "no thread left"
    assert (len(starts), len(pauses), len(seen)) == (3, 2, 1 if fails == 2 else 0)


# Many calls, and event loops


def test_many_waits_at_once_each_get_their_own_answer(serve: Serve) -> None:
    count, are_all_there = 60, threading.Barrier(61)

    def handler(connection: socket.socket, request: bytes) -> None:
        path = request.split(b" ")[1].decode()
        if path == "/v1/asks":
            ref = re.search(rb"Idempotency-Key: (\w+)", request)
            assert ref is not None
            asked = {"title": "Ship it?", "questions": QUESTIONS}
            connection.sendall(http(201, asked | {"id": ref[1].decode(), "status": "pending"}))
        elif path == "/v1/posts":
            connection.sendall(http(201, {"id": "p1"}))
        else:
            are_all_there.wait(10)  # every wait call is held until the post is through
            connection.sendall(http(200, {"id": path.split("/")[3], "status": "answered", "answer": APPROVED}))

    beepy = AsyncBeepy(KEY, base_url=serve(handler))

    async def main() -> list[WaitResult]:
        waits = [
            asyncio.ensure_future(
                beepy.asks.create_and_wait(title="Ship it?", questions=QUESTIONS, idempotency_key=f"a{i}")
            )
            for i in range(count)
        ]
        while are_all_there.n_waiting < count:
            await asyncio.sleep(0.01)
        assert len(our_threads()) == count
        assert (await beepy.posts.create(title="Still here")).id == "p1"
        assert await asyncio.wait_for(asyncio.to_thread(lambda: "free"), 1) == "free"
        await asyncio.to_thread(are_all_there.wait, 10)
        return await asyncio.gather(*waits)

    results = asyncio.run(main())
    assert [result.ask.id for result in results] == [f"a{i}" for i in range(count)]
    assert all(result.approved() for result in results)
    assert all_threads_end()


def test_a_pause_holds_no_thread_and_the_event_loop_goes_on(serve: Serve) -> None:
    _seen, handler = in_turn(http(503, b"", "Retry-After: 1"), http(200, {"id": "key"}))
    beepy = AsyncBeepy(KEY, base_url=serve(handler))

    async def main() -> int:
        call = asyncio.ensure_future(beepy.key.get())
        turns_without_thread = 0
        while not call.done():
            await asyncio.sleep(0.01)
            turns_without_thread += not our_threads()
        assert (await call).id == "key"
        return turns_without_thread

    assert asyncio.run(main()) > 20


def test_one_client_serves_several_event_loops(serve: Serve) -> None:
    _seen, handler = in_turn(http(200, {"id": "key"}))
    beepy = AsyncBeepy(KEY, base_url=serve(handler))
    found: list[str] = []

    def program() -> None:
        found.append(asyncio.run(beepy.key.get()).id)

    program()
    threads = [threading.Thread(target=program) for _ in range(5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)
    assert found == ["key"] * 6


def test_the_blocking_client_works_while_an_event_loop_runs(serve: Serve) -> None:
    _seen, handler = in_turn(http(503, b"", "Retry-After: 0"), http(200, {"id": "key"}))

    async def main() -> str:
        return Beepy(KEY, base_url=serve(handler)).key.get().id

    assert asyncio.run(main()) == "key"


@pytest.mark.skipif(not Path("/dev/fd").is_dir(), reason="needs /dev/fd")
def test_no_handle_stays_open(serve: Serve) -> None:
    silent = Silent()
    good, bad = serve(in_turn(http(200, {"id": "key"}))[1]), serve(silent)

    async def main() -> None:
        for _ in range(5):
            await AsyncBeepy(KEY, base_url=good).key.get()
            silent.has_request.clear()
            silent.is_left.clear()
            await cancelled(AsyncBeepy(KEY, base_url=bad).key.get(), lambda: silent.has_request.wait(5))
            assert await asyncio.to_thread(silent.is_left.wait, 5)

    asyncio.run(main())
    assert all_threads_end()
    before = len(os.listdir("/dev/fd"))
    asyncio.run(main())
    assert all_threads_end()
    assert len(os.listdir("/dev/fd")) <= before + 1  # the server closes its last end a moment later


# Cancelling


class NeverConnected(socket.socket):
    """A second handle as Windows makes it before the connection is there: it can never end the connection."""

    def shutdown(self, _how: int, /) -> None:
        raise OSError(errno.ENOTCONN, "not connected")


NOT_WINDOWS = pytest.mark.skipif(sys.platform == "win32", reason="its own handles are like this")


@pytest.fixture(params=["of this platform", pytest.param("as on Windows", marks=NOT_WINDOWS)])
def handles(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Runs a test with the second handles of this platform, and with those of Windows."""
    if request.param == "of this platform":
        return
    dup = socket.socket.dup

    def dup_as_on_windows(sock: socket.socket) -> socket.socket:
        second = dup(sock)
        try:
            sock.getpeername()
        except OSError:
            return NeverConnected(fileno=second.detach())
        return second

    monkeypatch.setattr(socket.socket, "dup", dup_as_on_windows)


CALLS: dict[str, Call] = {
    "key.get": lambda beepy: beepy.key.get(),
    "posts.create": lambda beepy: beepy.posts.create(title="Deploy finished"),
    "asks.create_and_wait": lambda beepy: beepy.asks.create_and_wait(title="Ship it?", questions=QUESTIONS),
    "asks.wait_for_answer": lambda beepy: beepy.asks.wait_for_answer("a1"),
}


@pytest.mark.usefixtures("handles")
@pytest.mark.parametrize("name", CALLS)
def test_a_cancelled_call_ends_at_once_and_is_not_tried_again(serve: Serve, name: str) -> None:
    silent, heard, faults = Silent(), [], []
    beepy = AsyncBeepy(KEY, base_url=serve(silent), on_retry=lambda *given: heard.append(given))

    async def main() -> None:
        asyncio.get_running_loop().set_exception_handler(lambda _loop, fault: faults.append(fault))
        assert await cancelled(CALLS[name](beepy), lambda: silent.has_request.wait(5)) < AT_ONCE
        assert await asyncio.to_thread(silent.is_left.wait, 1), "the connection is still open"
        assert await asyncio.to_thread(all_threads_end, 1)
        await asyncio.sleep(0.01)  # what the thread has left for the event loop is done now

    asyncio.run(main())
    assert (len(silent.requests), heard, faults) == (1, [], [])


@pytest.mark.usefixtures("handles")
def test_a_time_limit_of_python_is_no_error_of_ours(serve: Serve) -> None:
    silent, passed = Silent(), []
    beepy = AsyncBeepy(KEY, base_url=serve(silent))

    async def main() -> None:
        async with asyncio.timeout(0.2):
            passed.append(await beepy.asks.create_and_wait(title="Ship it?", questions=QUESTIONS))

    began = time.monotonic()
    with pytest.raises(TimeoutError) as caught:
        asyncio.run(main())
    assert time.monotonic() - began < 1
    assert not isinstance(caught.value, BeepyError)
    assert passed == []
    assert all_threads_end(1)
    assert len(silent.requests) == 1


def test_a_call_that_is_cancelled_in_a_pause_sends_nothing_more(serve: Serve) -> None:
    seen, handler = in_turn(http(503, b"", "Retry-After: 2"), http(200, {"id": "key"}))
    is_paused = threading.Event()
    beepy = AsyncBeepy(KEY, base_url=serve(handler), on_retry=lambda *_: is_paused.set())

    async def main() -> None:
        assert await cancelled(beepy.key.get(), lambda: is_paused.wait(5)) < AT_ONCE
        await asyncio.sleep(2.2)

    asyncio.run(main())
    assert len(seen) == 1


@pytest.mark.parametrize("is_loop_gone", [False, True])
def test_a_call_that_is_cancelled_in_the_name_lookup_is_never_sent(
    serve: Serve, monkeypatch: pytest.MonkeyPatch, is_loop_gone: bool
) -> None:
    seen, handler = in_turn(http(201, {"id": "p1"}))
    base_url = serve(handler)
    is_looking, may_go_on, lookup = threading.Event(), threading.Event(), socket.getaddrinfo

    def slow(*given: Any, **options: Any) -> Any:
        is_looking.set()
        may_go_on.wait(5)
        return lookup(*given, **options)

    monkeypatch.setattr(socket, "getaddrinfo", slow)
    beepy = AsyncBeepy(KEY, base_url=base_url)

    async def main() -> None:
        assert await cancelled(beepy.posts.create(title="Deploy finished"), lambda: is_looking.wait(5)) < AT_ONCE
        if not is_loop_gone:
            may_go_on.set()
            assert await asyncio.to_thread(all_threads_end)

    asyncio.run(main())
    may_go_on.set()
    assert all_threads_end()
    assert seen == []


@pytest.mark.usefixtures("handles")
@pytest.mark.parametrize("scheme", ["http", "https"])
def test_a_call_that_is_cancelled_as_it_connects_sends_nothing(
    serve: Serve, monkeypatch: pytest.MonkeyPatch, scheme: str
) -> None:
    silent, is_connected, may_go_on = Silent(), threading.Event(), threading.Event()
    connect = socket.socket.connect

    def slow(sock: socket.socket, address: Any) -> None:
        connect(sock, address)
        is_connected.set()
        may_go_on.wait(5)

    monkeypatch.setattr(socket.socket, "connect", slow)
    beepy = AsyncBeepy(KEY, base_url=serve(silent).replace("http", scheme, 1))

    async def main() -> None:
        assert await cancelled(beepy.posts.create(title="Deploy finished"), lambda: is_connected.wait(5)) < AT_ONCE
        may_go_on.set()
        assert await asyncio.to_thread(all_threads_end, 1)
        assert await asyncio.to_thread(silent.has_request.wait, 1), "the connection is still open"

    asyncio.run(main())
    assert silent.requests == [b""]


@pytest.mark.usefixtures("handles")
@pytest.mark.parametrize("in_handshake", [True, False])
def test_a_cancelled_call_over_tls_ends_its_connection(
    monkeypatch: pytest.MonkeyPatch,
    certificate: tuple[Path, Path],  # noqa: F811
    in_handshake: bool,
) -> None:
    silent = Silent()
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(*certificate)
    listener = socket.create_server(("127.0.0.1", 0))

    def answer() -> None:
        with listener:
            connection, _ = listener.accept()
        with connection if in_handshake else context.wrap_socket(connection, server_side=True) as line:
            silent(line, line.recv(65_536))

    threading.Thread(target=answer, daemon=True).start()
    monkeypatch.setenv("SSL_CERT_FILE", str(certificate[0]))
    beepy = AsyncBeepy(KEY, base_url=f"https://127.0.0.1:{listener.getsockname()[1]}")

    async def main() -> None:
        assert await cancelled(beepy.key.get(), lambda: silent.has_request.wait(5)) < AT_ONCE
        assert await asyncio.to_thread(silent.is_left.wait, 1), "the connection is still open"
        assert await asyncio.to_thread(all_threads_end, 1)

    asyncio.run(main())
    assert [request.startswith(b"GET ") for request in silent.requests] == [not in_handshake]


@pytest.mark.usefixtures("handles")
def test_a_cancelled_call_leaves_a_silent_proxy(serve: Serve, monkeypatch: pytest.MonkeyPatch) -> None:
    silent = Silent()
    for name in ("https_proxy", "NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HTTPS_PROXY", serve(silent))
    beepy = AsyncBeepy(KEY, base_url="https://api.example.invalid")

    async def main() -> None:
        assert await cancelled(beepy.key.get(), lambda: silent.has_request.wait(5)) < AT_ONCE
        assert await asyncio.to_thread(silent.is_left.wait, 1), "the connection is still open"
        assert await asyncio.to_thread(all_threads_end, 1)

    asyncio.run(main())
    assert [request.split(b" ")[0] for request in silent.requests] == [b"CONNECT"]


def test_a_program_ends_although_a_cancelled_call_hangs(tmp_path: Path) -> None:
    script = tmp_path / "script.py"
    script.write_text(
        """
import asyncio, socket, time
from beepyio import AsyncBeepy

socket.getaddrinfo = lambda *_, **__: time.sleep(30)

async def main():
    beepy = AsyncBeepy("bpy_test_example", base_url="http://127.0.0.1:1")
    try:
        async with asyncio.timeout(0.1):
            await beepy.key.get()
    except TimeoutError:
        print("stopped")

asyncio.run(main())
""",
        "utf-8",
    )
    done = subprocess.run([sys.executable, script], capture_output=True, text=True, timeout=15, check=True)  # noqa: S603
    assert (done.stdout, done.stderr) == ("stopped\n", "")


# Secrets


@pytest.mark.parametrize("answer", [b"", http(422), http(200, []), http(302, b"", "Location: https://a.example")])
def test_the_key_is_in_no_variable_of_a_crash_report(serve: Serve, answer: bytes) -> None:
    beepy = AsyncBeepy(KEY, base_url=serve(in_turn(answer)[1]), max_tries=1)
    with pytest.raises((BeepyApiError, BeepyNetworkError)) as caught:
        asyncio.run(beepy.key.get())
    error = caught.value
    assert error.__cause__ is None
    assert error.__context__ is None
    frames = [frame for frame, _ in traceback.walk_tb(error.__traceback__)]
    assert [frame for frame in frames if frame.f_code.co_filename.endswith("_async.py")]
    assert not [frame for frame in frames if KEY in repr(frame.f_locals)]
    assert not [frame for frame in frames if "urllib" in frame.f_code.co_filename]


def test_a_cancelled_call_shows_no_key(serve: Serve) -> None:
    silent = Silent()
    beepy = AsyncBeepy(KEY, base_url=serve(silent))

    async def main() -> None:
        async with asyncio.timeout(0.1):
            await beepy.posts.create(title="Deploy finished")

    with pytest.raises(TimeoutError) as caught:
        asyncio.run(main())
    error: BaseException | None = caught.value
    frames = []
    while error is not None:
        frames += [frame for frame, _ in traceback.walk_tb(error.__traceback__)]
        error = error.__cause__ or error.__context__
    assert [frame for frame in frames if frame.f_code.co_filename.endswith("_async.py")]
    assert not [frame for frame in frames if KEY in repr(frame.f_locals)]


def test_a_body_is_sent_once_and_as_it_is(serve: Serve) -> None:
    bodies: list[bytes] = []

    def handler(connection: socket.socket, request: bytes) -> None:
        length = re.search(rb"Content-Length: (\d+)", request)
        _head, _, body = request.partition(b"\r\n\r\n")
        assert length is not None
        while len(body) < int(length[1]):
            body += connection.recv(65_536)
        bodies.append(body)
        connection.sendall(http(201, {"id": "p1"}))

    text = "\u00e9" * 300_000
    beepy = AsyncBeepy(KEY, base_url=serve(handler))
    assert asyncio.run(beepy.posts.create(title="Large", text=text)).id == "p1"
    assert [json.loads(body) for body in bodies] == [{"title": "Large", "text": text}]
