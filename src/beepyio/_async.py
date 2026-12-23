# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Joystery Ltd
"""The same calls for `async` code: each request runs in a thread of its own, each pause in the event loop."""

import asyncio
import functools
import inspect
import math
import socket
import threading
from collections.abc import Awaitable, Callable, Coroutine, Mapping
from contextlib import suppress
from typing import Any, Concatenate, ParamSpec, TypeVar, cast

from beepyio._errors import BeepyConfigError, BeepyNetworkError
from beepyio._http import Answer, Deadline, Http, as_it_is
from beepyio._resources import Asks, Channels, Key, Posts, Runs

P = ParamSpec("P")
R = TypeVar("R")
T = TypeVar("T")


class _Line(Deadline):
    """The deadline of a request whose caller may leave before the answer is there."""

    def __init__(self, seconds: float) -> None:
        super().__init__(seconds)
        self._sock: socket.socket | None = None
        self._lock = threading.Lock()  # a handle that is closed while it is cut may be another connection's by then

    def covers(self, sock: socket.socket) -> None:
        """Keeps a second handle of the connection, because TLS takes over the first one.

        One from before the connection was open can end the connecting, but on Windows never the connection. When the
        cut comes before the new handle is there, no time is left, and so nothing is sent.
        """
        self.close()
        with self._lock:
            self._sock = sock.dup()

    def cut(self) -> None:
        """Ends the exchange: nothing is sent after this, and a read that waits is over."""
        self._end = -math.inf
        with self._lock:
            if self._sock is not None:
                with suppress(OSError):  # it is not connected yet, or not any more
                    self._sock.shutdown(socket.SHUT_RDWR)

    def close(self) -> None:
        """Lets go of the second handle."""
        with self._lock:
            if self._sock is not None:
                self._sock.close()
                self._sock = None


class AsyncHttp(Http):
    """Makes the calls of an `AsyncBeepy`."""

    def __init__(self, **options: Any) -> None:
        super().__init__(**options)
        if _is_async(self._on_retry):
            raise BeepyConfigError("on_retry must be a plain function: nobody would await an async one")
        self.sleep = asyncio.sleep

    async def run(  # type: ignore[override]  # what the methods return is awaited: see `awaited`
        self, call: Coroutine[Any, Any, R], read: Callable[[R], T] = as_it_is
    ) -> T:
        """What `read` makes of the result of `call`."""
        return read(await call)

    async def pause(self, wait: float) -> None:
        """Lets `wait` seconds pass, while the event loop goes on."""
        await self.sleep(wait)

    async def send(self, method: str, url: str, headers: Mapping[str, str], body: bytes | None, limit: float) -> Answer:
        """One request in a thread. When the caller stops waiting, the connection is cut and nothing more is sent.

        The thread is none of the event loop's own: those are few, and the caller's code needs them too. It never keeps
        a program from ending.
        """
        loop = asyncio.get_running_loop()
        done: asyncio.Future[Answer] = loop.create_future()
        line = _Line(limit)

        def settle(answer: Answer | None, failure: BaseException | None) -> None:
            if done.done():  # the caller is gone
                return
            if failure is not None:
                done.set_exception(failure)
            else:
                done.set_result(cast(Answer, answer))

        def work() -> None:
            answer, failure = None, None
            try:
                answer = self._transport.exchange(method, url, headers, body, limit, line)
            except BaseException as error:
                failure = error
            finally:
                line.close()
            with suppress(RuntimeError):  # the event loop is closed
                loop.call_soon_threadsafe(settle, answer, failure)

        try:
            threading.Thread(target=work, name="beepy", daemon=True).start()
        except RuntimeError:
            raise BeepyNetworkError(self._transport.origin, "no thread left") from None
        try:
            return await done
        finally:
            line.cut()


def _is_async(function: object) -> bool:
    """Whether a call of it must be awaited, also for an object with an async `__call__`."""
    return inspect.iscoroutinefunction(function) or inspect.iscoroutinefunction(type(function).__call__)


def awaited(method: Callable[Concatenate[Any, P], T]) -> Callable[Concatenate[Any, P], Coroutine[Any, Any, T]]:
    """The same method for an `AsyncHttp`: its arguments, checks and result are those of the blocking one."""

    @functools.wraps(method)
    async def call(self: Any, /, *args: P.args, **options: P.kwargs) -> T:
        return await cast(Awaitable[T], method(self, *args, **options))

    call.__qualname__ = f"Async{method.__qualname__}"  # what Python prints when an `await` is forgotten
    return call


class _Resource:
    def __init__(self, http: Http) -> None:
        self._http = http


class AsyncKey(_Resource):
    """The API key of this client."""

    get = awaited(Key.get)
    revoke = awaited(Key.revoke)


class AsyncPosts(_Resource):
    """Posts: messages to a channel."""

    create = awaited(Posts.create)
    get = awaited(Posts.get)
    list = awaited(Posts.list)
    resolve = awaited(Posts.resolve)
    retract = awaited(Posts.retract)


class AsyncAsks(_Resource):
    """Asks: questions that wait for an answer."""

    create = awaited(Asks.create)
    get = awaited(Asks.get)
    list = awaited(Asks.list)
    cancel = awaited(Asks.cancel)
    wait = awaited(Asks.wait)
    wait_for_answer = awaited(Asks.wait_for_answer)
    create_and_wait = awaited(Asks.create_and_wait)


class AsyncRuns(_Resource):
    """Runs: jobs that report their progress.

    `run` is the ID of a run or its `run_key`. A key for several channels cannot use the `run_key`: take the ID that
    `start` returned.
    """

    start = awaited(Runs.start)
    get = awaited(Runs.get)
    update = awaited(Runs.update)
    heartbeat = awaited(Runs.heartbeat)
    end = awaited(Runs.end)


class AsyncChannels(_Resource):
    """The channels this key reaches."""

    list = awaited(Channels.list)
    get = awaited(Channels.get)
