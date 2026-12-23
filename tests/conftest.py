# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Joystery Ltd
"""A small HTTP server that behaves as a test tells it to."""

import json
import re
import socket
import threading
from collections.abc import Callable, Iterator

import pytest

Handler = Callable[[socket.socket, bytes], None]
Serve = Callable[[Handler], str]


def http(status: int, body: object = b"", *headers: str) -> bytes:
    """An answer as it goes over the wire. A `body` that is not bytes is written as JSON."""
    content = body if isinstance(body, bytes) else json.dumps(body).encode()
    lines = [f"HTTP/1.1 {status} Text", f"Content-Length: {len(content)}", *headers]
    return "\r\n".join(lines).encode() + b"\r\n\r\n" + content


def in_turn(*answers: bytes) -> tuple[list[bytes], Handler]:
    """The requests that came, and a handler that gives one answer after the other, the last one again and again."""
    seen: list[bytes] = []

    def handler(connection: socket.socket, request: bytes) -> None:
        seen.append(request)
        connection.sendall(answers[min(len(seen), len(answers)) - 1])

    return seen, handler


def _read_request(connection: socket.socket) -> bytes:
    """Reads the body too, unless it is large: some platforms drop an answer when a part of the request is unread."""
    data = b""
    size = None
    while size is None or len(data) < size:
        more = connection.recv(65_536)
        if not more:
            break
        data += more
        head, end, _ = data.partition(b"\r\n\r\n")
        if end:
            length = re.search(rb"(?i)\r\ncontent-length: *(\d+)", head)
            body = int(length[1]) if length else 0
            size = len(head + end) + (body if body < 1_000_000 else 0)
    return data


@pytest.fixture
def serve() -> Iterator[Serve]:
    """`serve(handler)` starts a server and gives its address. The handler gets the connection and the request."""
    listeners: list[socket.socket] = []

    def answer(connection: socket.socket, handler: Handler) -> None:
        with connection:
            try:
                handler(connection, _read_request(connection))
            except OSError:
                return  # the client went away, as it should after a time-out

    def accept(listener: socket.socket, handler: Handler) -> None:
        while True:
            try:
                connection, _ = listener.accept()
            except OSError:
                return
            threading.Thread(target=answer, args=(connection, handler), daemon=True).start()

    def start(handler: Handler) -> str:
        listener = socket.create_server(("127.0.0.1", 0))
        listeners.append(listener)
        threading.Thread(target=accept, args=(listener, handler), daemon=True).start()
        return f"http://127.0.0.1:{listener.getsockname()[1]}"

    yield start
    for listener in listeners:
        listener.close()
