# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Joystery Ltd
"""How a call reaches the API and how its answer is read, on the standard library.

`urllib` alone follows redirects with the key in hand, and its time limit starts again with every packet. The classes
here follow no redirect and hold one time limit over the whole exchange.
"""

import errno
import importlib
import io
import json
import re
import socket
import ssl
import sys
import time
import traceback
import urllib.request
from collections.abc import Callable, Coroutine, Mapping
from contextlib import suppress
from dataclasses import dataclass
from email.message import Message
from http.client import CONTINUE, SWITCHING_PROTOCOLS, HTTPConnection, HTTPException, HTTPResponse, HTTPSConnection
from typing import Any, TypeVar
from urllib.error import URLError
from urllib.parse import urlencode

from beepyio._errors import BeepyApiError, BeepyConfigError, BeepyError, BeepyNetworkError
from beepyio._models import Page, Problem, WrongTypeError, read, read_page
from beepyio._retry import with_retries

R = TypeVar("R")
T = TypeVar("T")

_SEND_BYTES = 16_384
_LONGEST_SLEEP = 0.1
_LONGEST_SOCKET_TIMEOUT = 2_000_000.0  # the platform refuses more than 2**31 milliseconds
_LARGEST_BODY = 32 * 1024 * 1024  # no answer of the API comes near it, and a broken server could fill the memory
_LARGEST_WHOLE_NUMBER = 2**63 - 1


class Deadline:
    """The moment an exchange must be over."""

    def __init__(self, seconds: float) -> None:
        self._end = time.monotonic() + seconds
        self.connections: list[socket.socket] = []
        """Every one that was opened, for the end of the exchange."""

    def covers(self, sock: socket.socket) -> None:
        """Hears of every connection before it is opened, and again when it is open."""

    def left(self) -> float:
        """The seconds that are left; a `TimeoutError` when there are none."""
        left = self._end - time.monotonic()
        if left <= 0:
            raise TimeoutError
        return min(left, _LONGEST_SOCKET_TIMEOUT)


class _Request(urllib.request.Request):
    """A request that knows when it must be over."""

    deadline: Deadline


class _TimedReader(io.RawIOBase):
    """Reads from a socket, each time with only the time that is left."""

    def __init__(self, sock: socket.socket, deadline: Deadline) -> None:
        self._sock = sock
        self._raw = sock.makefile("rb", buffering=0)
        self._deadline = deadline

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int | None:
        self._sock.settimeout(self._deadline.left())
        return self._raw.readinto(buffer)

    def close(self) -> None:
        self._raw.close()
        super().close()


class _TimedSocket:
    """The one part of a socket that `HTTPResponse` uses."""

    def __init__(self, sock: socket.socket, deadline: Deadline) -> None:
        self._sock = sock
        self._deadline = deadline

    def makefile(self, _mode: str) -> io.BufferedReader:
        return io.BufferedReader(_TimedReader(self._sock, self._deadline))


class _HTTPResponse(HTTPResponse):
    """Skips every interim answer. The platform knows only `100` and takes a `103` for the answer itself."""

    def _read_status(self) -> tuple[str, int, str]:
        version, status, reason = super()._read_status()  # type: ignore[misc]  # not in the platform's type hints
        is_interim = 100 <= status < 200 and status != SWITCHING_PROTOCOLS
        return version, CONTINUE if is_interim else status, reason


class _HTTPConnection(HTTPConnection):
    """A connection whose `timeout` covers connecting, sending and reading together."""

    def __init__(self, host: str, port: int | None = None, timeout: float = 15.0, *args: Any, **options: Any) -> None:
        super().__init__(host, port, timeout, *args, **options)
        self.deadline = Deadline(timeout)
        self._create_connection = self._open_socket
        self.response_class = self._response  # type: ignore[assignment]

    def _open_socket(self, address: tuple[str, int], *_: object) -> socket.socket:
        """Tries each address of the host. One that is silent uses up only its share of the time."""
        found = socket.getaddrinfo(*address, type=socket.SOCK_STREAM)
        failure: OSError = OSError("no address")
        for i, (family, kind, protocol, _name, target) in enumerate(found):
            sock = None
            try:
                share = self.deadline.left() / (len(found) - i)
                sock = socket.socket(family, kind, protocol)
                self.deadline.connections.append(sock)
                self.deadline.covers(sock)
                sock.settimeout(share)
                sock.connect(target)
                self.deadline.covers(sock)
            except OSError as error:
                failure = error
                if sock is not None:
                    sock.close()
                if _from_signal_handler(error) is not None:
                    raise
            else:
                return sock
        raise failure

    def _response(self, sock: socket.socket, *args: Any, **options: Any) -> HTTPResponse:
        return _HTTPResponse(_TimedSocket(sock, self.deadline), *args, **options)  # type: ignore[arg-type]

    def connect(self) -> None:
        super().connect()
        self.sock.settimeout(self.deadline.left())  # for the TLS handshake that may follow

    def send(self, data: Any) -> None:
        if self.sock is None:
            self.connect()
        for start in range(0, len(data), _SEND_BYTES):
            self.sock.settimeout(self.deadline.left())
            super().send(data[start : start + _SEND_BYTES])


class _HTTPSConnection(HTTPSConnection, _HTTPConnection):
    """The same over TLS."""

    def connect(self) -> None:
        super().connect()
        self.deadline.connections.append(self.sock)  # TLS has put its own in the place of the first one


def _within(deadline: Deadline, kind: type[_HTTPConnection]) -> Callable[..., _HTTPConnection]:
    """Makes a connection of this kind that keeps to a deadline which has already begun."""

    def connection(host: str, **options: Any) -> _HTTPConnection:
        made = kind(host, **options)
        made.deadline = deadline
        return made

    return connection


class _HTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, request: _Request) -> HTTPResponse:  # type: ignore[override]  # nothing else is opened
        return self.do_open(_within(request.deadline, _HTTPConnection), request)


class _HTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, context: ssl.SSLContext) -> None:
        super().__init__(context=context)
        self._tls = context

    def https_open(self, request: _Request) -> HTTPResponse:  # type: ignore[override]
        return self.do_open(_within(request.deadline, _HTTPSConnection), request, context=self._tls)


def _tls_context() -> ssl.SSLContext:
    """The certificates of the platform, and those of `certifi` when it is installed."""
    context = ssl.create_default_context()
    context.set_alpn_protocols(["http/1.1"])
    try:
        certifi = importlib.import_module("certifi")
    except ImportError:
        return context
    context.load_verify_locations(certifi.where())
    return context


def _opener(*, proxies: bool) -> urllib.request.OpenerDirector:
    """Knows HTTP, HTTPS and, with `proxies`, the proxies of the platform. Redirects and cookies have no handler."""
    opener = urllib.request.OpenerDirector()
    opener.addheaders = []
    for handler in (
        urllib.request.ProxyHandler(None if proxies else {}),
        _HTTPHandler(),
        _HTTPSHandler(_tls_context()),
    ):
        opener.add_handler(handler)
    return opener


def _from_signal_handler(error: BaseException) -> BaseException | None:
    """The error that a signal handler of the program raised, such as one that ends a job after some time.

    Its class does not tell: a `TimeoutError` may be the network's. But only a handler is given the frame that it
    interrupted, which is the one before its own.
    """
    if isinstance(error, URLError) and isinstance(error.reason, BaseException):
        error = error.reason
    before = None
    for frame, _ in traceback.walk_tb(error.__traceback__):
        if before is not None:
            for value in frame.f_locals.values():
                # A handler that takes `*args` has it in a tuple. No `==`, which could be the program's own code.
                if any(item is before for item in (value if type(value) is tuple else (value,))):
                    return error
        before = frame
    return None


def _reason_of(error: BaseException) -> str:
    """A short code. An error of `http.client` may quote what was sent or received, so only its name is used."""
    if isinstance(error, URLError) and isinstance(error.reason, BaseException):
        error = error.reason
    if isinstance(error, TimeoutError):
        return "timeout"
    if isinstance(error, ssl.SSLError) and error.reason:
        return error.reason
    if isinstance(error, socket.gaierror) and error.strerror:
        return error.strerror
    if isinstance(error, OSError) and error.errno is not None and error.errno in errno.errorcode:
        return errno.errorcode[error.errno]
    if str(error).startswith("Tunnel connection failed"):
        return "Tunnel connection failed"
    return type(error).__name__


@dataclass(frozen=True)
class Answer:
    """An HTTP answer, whatever its status."""

    status: int
    headers: Message
    body: bytes
    is_readable: bool = True
    """False when it cannot be an answer of the API: it is too large, or packed, which nobody asked for."""


def _answer_of(response: HTTPResponse) -> Answer:
    """Reads the body, but never more than the largest one."""
    length = response.length
    if length is not None and length > _LARGEST_BODY:
        return Answer(response.status, response.headers, b"", is_readable=False)
    # With a known length, only a read without a limit notices that the body was cut off.
    body = response.read(_LARGEST_BODY + 1) if length is None else response.read()
    packing = ", ".join(response.headers.get_all("Content-Encoding", [])).strip().lower()
    is_readable = len(body) <= _LARGEST_BODY and (not body or packing in ("", "identity"))
    return Answer(response.status, response.headers, body if is_readable else b"", is_readable=is_readable)


class ApiKey:
    """The API key. A crash report may list the variables of every frame, so none of them holds the text of the key."""

    def __init__(self, text: object) -> None:
        self._text = text.strip() if isinstance(text, str) else ""

    def check(self) -> None:
        """Refuses a text that can be no key, without quoting it."""
        if not self._text:
            raise BeepyConfigError("api_key must be a text that is not empty")
        if re.search("[^!-~]", self._text):
            raise BeepyConfigError("api_key holds a character that an API key never has, such as a space")

    def authorization(self) -> str:
        """The value of the header."""
        return f"Bearer {self._text}"


class Transport:
    """Sends requests to one host. It keeps no connection and no cookie, so threads may share it."""

    def __init__(self, origin: str, api_key: ApiKey, *, proxies: bool) -> None:
        self.origin = origin
        self._api_key = api_key
        self._opener = _opener(proxies=proxies)

    def exchange(
        self,
        method: str,
        url: str,
        headers: Mapping[str, str],
        body: bytes | None,
        timeout: float,
        deadline: Deadline | None = None,
    ) -> Answer:
        """One request and its answer, or a `BeepyNetworkError`. A `deadline` that has begun is used as it is."""
        interruption: BaseException | None = None
        deadline = deadline or Deadline(timeout)
        try:
            request = _Request(url, data=body, method=method)
            request.deadline = deadline
            for name, value in headers.items():
                request.add_unredirected_header(name, value)
            request.add_unredirected_header("Authorization", self._api_key.authorization())
            with self._opener.open(request, timeout=timeout) as response:
                if not 300 <= response.status < 400:
                    return _answer_of(response)
            reason = "redirect"
        except (OSError, HTTPException, ValueError) as error:  # the last one for a length that is no number
            interruption = _from_signal_handler(error)
            reason = _reason_of(error)
        except BaseException as error:  # Ctrl+C, or the time limit of a job
            interruption = error
        finally:
            # The platform has done this, unless a signal handler raised in the middle of it. Python would then free the
            # connection at any later moment, and an error that a handler raises right then is lost.
            for connection in deadline.connections:
                handle = connection.detach()  # its own `close` waits for the reader of an answer
                if handle != -1:
                    socket.close(handle)
        # Raised out here so that the error does not lead back to frames of urllib that hold the key.
        if interruption is not None:
            interruption.__context__ = None
            raise interruption.with_traceback(None)
        raise BeepyNetworkError(self.origin, reason)


def as_it_is(result: Any) -> Any:
    """The result itself."""
    return result


def _sleep(wait: float) -> None:
    """Lets `wait` seconds pass, in short sleeps: a signal that comes just before a sleep does not wake it."""
    end = time.monotonic() + wait
    while (left := end - time.monotonic()) > 0:
        time.sleep(min(left, _LONGEST_SLEEP))


class Http:
    """Makes the calls of one client: the key, the headers, the retries, and the errors.

    `run`, `pause` and `send` are what the client for `async` code does in another way. Everything else is the same for
    both.
    """

    def __init__(
        self,
        *,
        api_key: ApiKey,
        base_url: str,
        origin: str,
        proxies: bool,
        user_agent: str,
        timeout: float,
        max_tries: int,
        on_retry: Callable[[BeepyError, float, int], None] | None,
    ) -> None:
        self._base_url = base_url
        self._user_agent = user_agent
        self.timeout = timeout
        self._max_tries = max_tries
        self._on_retry = on_retry
        self._transport = Transport(origin, api_key, proxies=proxies)
        # A test puts its own in the place of these two.
        self.sleep: Callable[[float], Any] = _sleep
        self.now: Callable[[], float] = time.monotonic

    def run(self, call: Coroutine[Any, Any, R], read: Callable[[R], T] = as_it_is) -> T:
        """What `read` makes of the result of `call`. Requests and pauses block here, so it ends in one step."""
        try:
            call.send(None)
        except StopIteration as end:
            result: R = end.value
        else:
            raise AssertionError("a call of the blocking client waited for an event loop")
        return read(result)

    async def pause(self, wait: float) -> None:
        """Lets `wait` seconds pass."""
        self.sleep(wait)

    async def send(self, method: str, url: str, headers: Mapping[str, str], body: bytes | None, limit: float) -> Answer:
        """One request and its answer, within `limit` seconds."""
        return self._transport.exchange(method, url, headers, body, limit)

    async def call(
        self,
        method: str,
        path: str,
        *,
        query: Mapping[str, object] | None = None,
        body: object = None,
        idempotency_key: str | None = None,
        returns_nothing: int | None = None,
        key_gone_is_done: bool = False,
        only_once: bool = False,
        timeout: float | None = None,
    ) -> Answer:
        """The `2xx` answer of a call, tried again where that can help, unless `only_once`.

        `returns_nothing` is the one `2xx` status of a call without a result: a web page with a `200` is not its answer.
        With `key_gone_is_done`, a refused key on a later try means that an earlier one did the work. `timeout` is used
        instead of the client's.
        """
        pairs = _pairs(query or {})
        url = self._base_url + path + (f"?{urlencode(pairs)}" if pairs else "")
        headers = {"User-Agent": self._user_agent}
        content = None if body is None else json_bytes(body)
        if content is not None:
            headers["Content-Type"] = "application/json"
        if idempotency_key is not None:
            headers["Idempotency-Key"] = idempotency_key

        async def attempt(number: int) -> Answer:
            answer = await self.send(method, url, headers, content, timeout or self.timeout)
            if 200 <= answer.status < 300 or not answer.is_readable:
                return answer
            error = _api_error(answer)
            if key_gone_is_done and number > 1 and error.status == 401 and error.code == "invalid_api_key":
                return answer
            raise error

        max_tries = 1 if only_once else self._max_tries
        answer = await with_retries(attempt, max_tries=max_tries, sleep=self.pause, on_retry=self._on_retry)
        is_other_success = (
            returns_nothing is not None and 200 <= answer.status < 300 and answer.status != returns_nothing
        )
        if is_other_success or not answer.is_readable:
            raise unreadable(answer)
        return answer


def unreadable(answer: Answer) -> BeepyApiError:
    """An answer that is not what the call returns. No other try can mend it: the work may be done."""
    return BeepyApiError(answer.status, f"http_{answer.status}", None, answer.headers.get("X-Request-Id"))


def object_of(model: type[T], answer: Answer, **ours: bool) -> T:
    """The object of `model` in a `2xx` answer. `ours` are the fields that are not the API's."""
    data = _json_object(answer.body)
    if data is not None:
        with suppress(WrongTypeError):
            return read(model, data, **ours)
    raise unreadable(answer)


def page_of(item: type[T], answer: Answer) -> Page[T]:
    """The page in a `2xx` answer. Its entries are of the type `item`."""
    data = _json_object(answer.body)
    if data is not None:
        with suppress(WrongTypeError):
            return read_page(item, data)
    raise unreadable(answer)


def json_of(answer: Answer) -> Any:
    """Whatever JSON a `2xx` answer holds, or None when it has no body."""
    if not answer.body:
        return None
    try:
        return parsed(answer.body)
    except (ValueError, RecursionError):
        raise unreadable(answer) from None


def headers_of(answer: Answer) -> dict[str, str]:
    """The headers by their names in small letters. One that came more than once is one text, with commas."""
    return {name.lower(): ", ".join(answer.headers.get_all(name, [])) for name in answer.headers}


def is_replayed(answer: Answer, idempotency_key: str | None) -> bool:
    """Whether this is the stored answer of an earlier call with the caller's own idempotency key.

    With a key that was made for this call it can only be the answer to an earlier try of the same call.
    """
    if idempotency_key is None:
        return False
    return str(answer.headers.get("Idempotent-Replayed", "")).strip().lower() == "true"


def plain(text: str) -> str:
    """The text itself, also of an enum member, which `str()` turns into its Python name."""
    return str.__str__(text)


def header_text(name: str, value: object) -> str:
    """`value`, when a header can carry it; the error does not quote it."""
    if not isinstance(value, str) or not value.strip():
        raise BeepyConfigError(f"{name} must be a text that is not empty")
    if re.search(r"[^\t\x20-\x7e\xa0-\xff]", value):
        raise BeepyConfigError(f"{name} holds a character that a header cannot carry")
    return plain(value)


def seconds(name: str, value: object) -> float:
    """`value`, when it is a time limit."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 < value <= sys.float_info.max:
        raise BeepyConfigError(f"{name} must be a number of seconds above 0")
    return float(value)


def json_bytes(body: object) -> bytes:
    """`body` as it is sent."""
    try:
        return json.dumps(body, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    except (TypeError, ValueError, RecursionError) as error:
        raise BeepyConfigError(f"the body cannot be written as JSON: {error}") from None


def parsed(body: bytes) -> Any:
    """The JSON in `body`, or a `ValueError` or a `RecursionError`."""
    return _printable(json.loads(body))


def _printable(value: Any) -> Any:
    """The same value; half an emoji, which nobody could print or save, becomes the sign for a broken character."""
    if isinstance(value, str):
        return re.sub("[\ud800-\udfff]", "\ufffd", value)
    if isinstance(value, list):
        return [_printable(item) for item in value]
    if isinstance(value, dict):
        return {_printable(name): _printable(item) for name, item in value.items()}
    return value


def _json_object(body: bytes) -> dict[str, Any] | None:
    try:
        data = parsed(body)
    except (ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def _pairs(query: Mapping[str, object]) -> list[tuple[str, str]]:
    """A list is sent as its name repeated, and None is not sent."""
    return [
        (name, _query_text(name, item))
        for name, value in query.items()
        for item in (value if isinstance(value, (list, tuple)) else [value])
        if item is not None
    ]


def _query_text(name: str, value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        text = plain(value)
    elif isinstance(value, (int, float)):
        text = str(int(value) if isinstance(value, int) else float(value))
    else:
        text = None
    if text is None or re.search("[\ud800-\udfff]", text):
        raise BeepyConfigError(f"{name} must be a text, a number, True or False, or a list of these")
    return text


def whole_number(text: str | None) -> int | None:
    """The number in a header, if it is one. One that is very large reads as the largest with 64 bits."""
    if text is None or not re.fullmatch("[0-9]+", text := text.strip()):
        return None
    return min(int(text.lstrip("0")[:20] or 0), _LARGEST_WHOLE_NUMBER)


def _api_error(answer: Answer) -> BeepyApiError:
    data = _json_object(answer.body) or {}
    is_problem = isinstance(data.get("code"), str) and data["code"] != "" and isinstance(data.get("title"), str)
    problem = read(Problem, data, strict=False) if is_problem else None
    wait = whole_number(answer.headers.get("Retry-After"))
    if wait is None and problem is not None and problem.retry_after_s is not None and problem.retry_after_s >= 0:
        wait = problem.retry_after_s
    return BeepyApiError(
        answer.status,
        f"http_{answer.status}" if problem is None else problem.code,
        problem,
        answer.headers.get("X-Request-Id") or (problem and problem.request_id) or None,
        wait,
    )
