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
import time
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from email.message import Message
from http.client import HTTPConnection, HTTPException, HTTPResponse, HTTPSConnection
from typing import Any, TypeVar
from urllib.error import URLError
from urllib.parse import urlencode

from beepyio._errors import BeepyApiError, BeepyConfigError, BeepyError, BeepyNetworkError
from beepyio._models import Problem, read
from beepyio._retry import with_retries

T = TypeVar("T")

_SEND_BYTES = 16_384
_LONGEST_SOCKET_TIMEOUT = 2_000_000.0  # the platform refuses more than 2**31 milliseconds


class _Deadline:
    """The moment an exchange must be over."""

    def __init__(self, seconds: float) -> None:
        self._end = time.monotonic() + seconds

    def left(self) -> float:
        """The seconds that are left; a `TimeoutError` when there are none."""
        left = self._end - time.monotonic()
        if left <= 0:
            raise TimeoutError
        return min(left, _LONGEST_SOCKET_TIMEOUT)


class _TimedReader(io.RawIOBase):
    """Reads from a socket, each time with only the time that is left."""

    def __init__(self, sock: socket.socket, deadline: _Deadline) -> None:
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

    def __init__(self, sock: socket.socket, deadline: _Deadline) -> None:
        self._sock = sock
        self._deadline = deadline

    def makefile(self, _mode: str) -> io.BufferedReader:
        return io.BufferedReader(_TimedReader(self._sock, self._deadline))


class _HTTPConnection(HTTPConnection):
    """A connection whose `timeout` covers connecting, sending and reading together."""

    def __init__(self, host: str, port: int | None = None, timeout: float = 15.0, *args: Any, **options: Any) -> None:
        super().__init__(host, port, timeout, *args, **options)
        self._deadline = _Deadline(timeout)
        self._create_connection = self._open_socket
        self.response_class = self._response  # type: ignore[assignment]

    def _open_socket(self, address: tuple[str, int], *_: object) -> socket.socket:
        """Tries each address of the host. One that is silent uses up only its share of the time."""
        found = socket.getaddrinfo(*address, type=socket.SOCK_STREAM)
        failure: OSError = OSError("no address")
        for i, (family, kind, protocol, _name, target) in enumerate(found):
            sock = None
            try:
                share = self._deadline.left() / (len(found) - i)
                sock = socket.socket(family, kind, protocol)
                sock.settimeout(share)
                sock.connect(target)
            except OSError as error:
                failure = error
                if sock is not None:
                    sock.close()
            else:
                return sock
        raise failure

    def _response(self, sock: socket.socket, *args: Any, **options: Any) -> HTTPResponse:
        return HTTPResponse(_TimedSocket(sock, self._deadline), *args, **options)  # type: ignore[arg-type]

    def connect(self) -> None:
        super().connect()
        self.sock.settimeout(self._deadline.left())  # for the TLS handshake that may follow

    def send(self, data: Any) -> None:
        if self.sock is None:
            self.connect()
        for start in range(0, len(data), _SEND_BYTES):
            self.sock.settimeout(self._deadline.left())
            super().send(data[start : start + _SEND_BYTES])


class _HTTPSConnection(HTTPSConnection, _HTTPConnection):
    """The same over TLS."""


class _HTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, request: urllib.request.Request) -> HTTPResponse:
        return self.do_open(_HTTPConnection, request)


class _HTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, context: ssl.SSLContext) -> None:
        super().__init__(context=context)
        self._tls = context

    def https_open(self, request: urllib.request.Request) -> HTTPResponse:
        return self.do_open(_HTTPSConnection, request, context=self._tls)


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


def _opener() -> urllib.request.OpenerDirector:
    """Knows HTTP, HTTPS and the platform's proxies. Redirects, cookies, files and FTP have no handler here."""
    opener = urllib.request.OpenerDirector()
    opener.addheaders = []
    for handler in (urllib.request.ProxyHandler(), _HTTPHandler(), _HTTPSHandler(_tls_context())):
        opener.add_handler(handler)
    return opener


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


class Transport:
    """Sends requests to one host. It keeps no connection and no cookie, so threads may share it.

    The key is added here, straight into the request: a crash report that lists the variables of each frame has no key.
    """

    def __init__(self, origin: str, api_key: str) -> None:
        self._origin = origin
        self._api_key = api_key
        self._opener = _opener()

    def exchange(self, method: str, url: str, headers: Mapping[str, str], body: bytes | None, timeout: float) -> Answer:
        """One request and its answer, or a `BeepyNetworkError`."""
        try:
            request = urllib.request.Request(url, data=body, method=method)  # noqa: S310  the client checked the scheme
            for name, value in headers.items():
                request.add_unredirected_header(name, value)
            request.add_unredirected_header("Authorization", f"Bearer {self._api_key}")
            with self._opener.open(request, timeout=timeout) as response:
                answer = Answer(response.status, response.headers, response.read())
        except (OSError, HTTPException) as error:
            reason = _reason_of(error)
        else:
            if not 300 <= answer.status < 400:
                return answer
            reason = "redirect"
        # Raised out here so that the error does not lead back to frames of urllib that hold the key.
        raise BeepyNetworkError(self._origin, reason)


class Http:
    """Makes the calls of one client: the key, the headers, the retries, and the errors."""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        origin: str,
        user_agent: str,
        timeout: float,
        max_tries: int,
        on_retry: Callable[[BeepyError, float, int], None] | None,
    ) -> None:
        self._base_url = base_url
        self._user_agent = user_agent
        self._timeout = timeout
        self._max_tries = max_tries
        self._on_retry = on_retry
        self._transport = Transport(origin, api_key)
        self.sleep: Callable[[float], None] = time.sleep  # a test puts its own here

    def call(
        self,
        method: str,
        path: str,
        *,
        query: Mapping[str, object] | None = None,
        body: object = None,
        idempotency_key: str | None = None,
        key_gone_is_done: bool = False,
    ) -> Answer:
        """The `2xx` answer of a call, tried again where that can help.

        With `key_gone_is_done`, a refused key on a later try means that an earlier one did the work.
        """
        url = self._base_url + path + (f"?{urlencode(_pairs(query))}" if query else "")
        headers = {"User-Agent": self._user_agent}
        content = None if body is None else _json_bytes(body)
        if content is not None:
            headers["Content-Type"] = "application/json"
        if idempotency_key is not None:
            headers["Idempotency-Key"] = idempotency_key

        def attempt(number: int) -> Answer:
            answer = self._transport.exchange(method, url, headers, content, self._timeout)
            if 200 <= answer.status < 300:
                return answer
            error = _api_error(answer)
            if key_gone_is_done and number > 1 and error.status == 401 and error.code == "invalid_api_key":
                return answer
            raise error

        return with_retries(attempt, max_tries=self._max_tries, sleep=self.sleep, on_retry=self._on_retry)


def object_of(answer: Answer) -> dict[str, Any]:
    """The JSON object of a `2xx` answer. Anything else is an error that no other try can mend: the work may be done."""
    data = _json_object(answer.body)
    if data is None:
        raise BeepyApiError(answer.status, f"http_{answer.status}", None, answer.headers.get("X-Request-Id"))
    return data


def is_replayed(answer: Answer) -> bool:
    """Whether this is the stored answer of an earlier call with the same idempotency key."""
    return str(answer.headers.get("Idempotent-Replayed", "")).strip().lower() == "true"


def header_text(name: str, value: object) -> str:
    """`value`, when a header can carry it; the error does not quote it."""
    if not isinstance(value, str) or not value.strip():
        raise BeepyConfigError(f"{name} must be a text that is not empty")
    if re.search(r"[^\t\x20-\x7e\xa0-\xff]", value):
        raise BeepyConfigError(f"{name} holds a character that a header cannot carry")
    return value


def _json_bytes(body: object) -> bytes:
    try:
        return json.dumps(body, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    except (TypeError, ValueError, RecursionError) as error:
        raise BeepyConfigError(f"the body cannot be written as JSON: {error}") from None


def _json_object(body: bytes) -> dict[str, Any] | None:
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def _pairs(query: Mapping[str, object]) -> list[tuple[str, object]]:
    """A list is sent as its name repeated."""
    return [
        (name, item)
        for name, value in query.items()
        for item in (value if isinstance(value, (list, tuple)) else [value])
    ]


def _whole_number(text: str | None) -> int | None:
    return int(text) if text is not None and re.fullmatch(r"[0-9]{1,15}", text := text.strip()) else None


def _api_error(answer: Answer) -> BeepyApiError:
    data = _json_object(answer.body) or {}
    problem = read(Problem, data) if isinstance(data.get("code"), str) and isinstance(data.get("title"), str) else None
    wait = _whole_number(answer.headers.get("Retry-After"))
    if wait is None and problem is not None and problem.retry_after_s is not None and problem.retry_after_s >= 0:
        wait = problem.retry_after_s
    return BeepyApiError(
        answer.status,
        f"http_{answer.status}" if problem is None else problem.code,
        problem,
        answer.headers.get("X-Request-Id") or (problem and problem.request_id) or None,
        wait,
    )
