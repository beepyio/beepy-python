# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Joystery Ltd
"""The raw request: what it refuses, and how a query and the headers of an answer are written."""

import socket
from typing import Any

import pytest

from beepyio import Beepy, BeepyConfigError
from tests.conftest import Serve

KEY = "bpy_test_example"


@pytest.mark.parametrize(
    "path",
    [
        None,
        "",
        "/",
        "v1/posts",
        "@example.invalid/v1/posts",
        ".example.invalid/v1/posts",
        "https://example.invalid/v1/posts",
        "/v2/posts",
        "/v1/../oauth/token",
        "/v1/posts/.",
        "/v1/%2e%2E/oauth/token",
        "/v1/posts?limit=2",
        "/v1/posts#a",
        "/v1/posts\\a",
        "/v1/posts a",
        "/v1/posts\r\nX-Other: 1",
        "/v1/posts/é",
    ],
)
def test_a_path_that_leaves_the_api_is_refused(path: Any) -> None:
    with pytest.raises(BeepyConfigError, match="path"):
        Beepy(KEY).request("GET", path)


@pytest.mark.parametrize("method", [None, "", "get", "GET ", "GET\r\nX-Other: 1", "GET\n"])
def test_a_method_that_is_none_is_refused(method: Any) -> None:
    with pytest.raises(BeepyConfigError, match="method"):
        Beepy(KEY).request(method, "/v1/posts")


@pytest.mark.parametrize("value", [{"a": 1}, b"a", object(), "\ud800", [["a"]]])
def test_a_query_value_that_is_no_text_is_refused(value: Any) -> None:
    with pytest.raises(BeepyConfigError, match="cursor"):
        Beepy(KEY).request("GET", "/v1/posts", query={"cursor": value})
    with pytest.raises(BeepyConfigError, match="cursor"):
        Beepy(KEY).posts.list(cursor=value)


@pytest.mark.parametrize(
    ("query", "sent"),
    [
        ({"tag": ["a b", "c&d"], "limit": 2}, "?tag=a+b&tag=c%26d&limit=2"),
        ({"open": True, "test": False, "cursor": None}, "?open=true&test=false"),
        ({"cursor": None, "tag": []}, ""),
        ({}, ""),
    ],
)
def test_how_a_query_is_sent(serve: Serve, query: dict[str, Any], sent: str) -> None:
    lines: list[str] = []

    def handler(connection: socket.socket, request: bytes) -> None:
        lines.append(request.decode().split("\r\n")[0])
        connection.sendall(b"HTTP/1.1 200 OK\r\nX-Part: a\r\nx-part: b\r\nContent-Length: 4\r\n\r\nnull")

    answer = Beepy(KEY, base_url=serve(handler)).request("GET", "/v1/posts", query=query)
    assert lines == [f"GET /v1/posts{sent} HTTP/1.1"]
    assert (answer.status, answer.json) == (200, None)
    assert answer.headers == {"x-part": "a, b", "content-length": "4"}


@pytest.mark.parametrize("body", [{"at": object()}, float("nan"), "\ud800"])
def test_a_json_that_is_none_is_refused(body: Any) -> None:
    with pytest.raises(BeepyConfigError, match="JSON"):
        Beepy(KEY).request("POST", "/v1/posts", json=body)
