# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Joystery Ltd
"""A small HTTP server that behaves as a test tells it to."""

import socket
import threading
from collections.abc import Callable, Iterator

import pytest

Handler = Callable[[socket.socket, bytes], None]
Serve = Callable[[Handler], str]


def _read_request(connection: socket.socket) -> bytes:
    data = b""
    while b"\r\n\r\n" not in data:
        more = connection.recv(65_536)
        if not more:
            break
        data += more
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
