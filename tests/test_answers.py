# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Joystery Ltd
"""Answers that are not what the API promises: a gateway's page, another ask, a broken length, a flood of bytes."""

import copy
import json
import socket
import time
from collections.abc import Callable
from contextlib import suppress
from enum import StrEnum
from typing import Any

import pytest

from beepyio import Ask, Beepy, BeepyApiError, BeepyError, BeepyNetworkError
from beepyio._models import read
from tests.conftest import Handler, Serve, http, in_turn

KEY = "bpy_test_example"
QUESTIONS = [{"key": "confirm", "options": [{"key": "approve", "label": "Approve"}]}]
APPROVE = {"answers": {"confirm": {"options": ["approve"]}}}
MB = 1024 * 1024

Call = Callable[[Beepy], object]


def client_at(base_url: str, **options: Any) -> Beepy:
    """A client that does not really sleep."""
    client = Beepy(KEY, base_url=base_url, **options)
    client._http.sleep = lambda _seconds: None
    return client


def ask(ask_id: str | None, status: str = "answered") -> dict[str, Any]:
    asked = {"title": "Ship it?", "questions": QUESTIONS}
    return asked | {"status": status, "answer": APPROVE} | ({} if ask_id is None else {"id": ask_id})


def failure_of(serve: Serve, call: Call, *answers: bytes) -> tuple[BeepyApiError, int]:
    """The API error of a call, and how many requests were made."""
    seen, handler = in_turn(*answers)
    client = client_at(serve(handler))
    with pytest.raises(BeepyApiError) as caught:
        call(client)
    return caught.value, len(seen)


def is_final(serve: Serve, call: Call, *answers: bytes, code: str = "http_200", requests: int = 1) -> bool:
    error, made = failure_of(serve, call, *answers)
    return (error.code, error.problem, made) == (code, None, requests)


NOTHING: dict[str, tuple[int, Call]] = {
    "key.revoke": (204, lambda b: b.key.revoke()),
    "posts.retract": (204, lambda b: b.posts.retract("p1")),
    "runs.update": (202, lambda b: b.runs.update("r1", progress=5)),
    "runs.heartbeat": (202, lambda b: b.runs.heartbeat("r1")),
}


@pytest.mark.parametrize("name", NOTHING)
def test_a_call_that_returns_nothing_takes_only_its_own_status(serve: Serve, name: str) -> None:
    right, call = NOTHING[name]
    call(client_at(serve(in_turn(http(right))[1])))
    for status in {200, 201, 202, 204} - {right}:
        page = b"" if status == 204 else b"<html>Please sign in</html>"
        assert is_final(serve, call, http(status, page), code=f"http_{status}")


ABOUT_ONE_ASK: dict[str, Call] = {
    "get": lambda b: b.asks.get("a1"),
    "wait": lambda b: b.asks.wait("a1"),
    "cancel": lambda b: b.asks.cancel("a1"),
    "wait_for_answer": lambda b: b.asks.wait_for_answer("a1"),
    "wait_for_answer, given an ask": lambda b: b.asks.wait_for_answer(read(Ask, {"id": "a1", "status": "pending"})),
}


@pytest.mark.parametrize("name", ABOUT_ONE_ASK)
@pytest.mark.parametrize("other", ["a2", "", None, "a1 "])
def test_another_ask_is_never_the_answer(serve: Serve, name: str, other: str | None) -> None:
    assert is_final(serve, ABOUT_ONE_ASK[name], http(200, ask(other)))


@pytest.mark.parametrize("name", ABOUT_ONE_ASK)
def test_an_id_in_other_capitals_is_the_same_ask(serve: Serve, name: str) -> None:
    ABOUT_ONE_ASK[name](client_at(serve(in_turn(http(200, ask("A1")))[1])))


def test_another_ask_does_not_end_the_wait_after_create(serve: Serve) -> None:
    def call(client: Beepy) -> object:
        return client.asks.create_and_wait(title="Ship it?", questions=QUESTIONS)

    assert is_final(serve, call, http(201, ask("a1", "pending")), http(200, ask("a2")), requests=2)


def test_another_ask_in_the_last_read_is_never_the_answer(serve: Serve) -> None:
    def call(client: Beepy) -> object:
        times = iter([0.0, 0.0, 9.0, 9.0])
        client._http.now = lambda: next(times)
        return client.asks.wait_for_answer("a1", timeout=5)

    assert is_final(serve, call, http(200, ask("a1", "pending")), http(200, ask("a2")), requests=2)


Asked = dict[str, Any]

SENT: Asked = {
    "title": "Ship it?",
    "questions": [*QUESTIONS, {"key": "note", "allow_text": True}],
}
NEW_ASK: dict[str, Callable[[Beepy, Asked], object]] = {
    "create": lambda b, sent: b.asks.create(**sent),
    "create_and_wait": lambda b, sent: b.asks.create_and_wait(**sent, timeout=0.05),
}


def new_ask(serve: Serve, name: str, sent: Asked, back: Asked, status: str = "answered") -> object:
    """What a call returns that sent one ask and got `back` as the new one."""
    return NEW_ASK[name](client_at(serve(in_turn(http(201, ask("a1", status) | back))[1])), sent)


@pytest.mark.parametrize("name", NEW_ASK)
@pytest.mark.parametrize("status", ["answered", "pending", "cancelled"])
@pytest.mark.parametrize(
    "other",
    [
        {"title": "Ship it"},
        {"title": "ship it?"},
        {"title": ""},
        {"title": None},
        {"questions": QUESTIONS},
        {"questions": SENT["questions"][::-1]},
        {"questions": [*QUESTIONS, {"key": "note ", "allow_text": True}]},
        {"questions": [*QUESTIONS, {"key": "note", "options": [{"key": "yes", "label": "Yes"}]}]},
        {"questions": []},
        {"questions": None},
    ],
)
def test_a_new_ask_is_the_one_that_was_sent(serve: Serve, name: str, status: str, other: Asked) -> None:
    back = ask("a1", status) | SENT | other
    assert is_final(serve, lambda b: NEW_ASK[name](b, SENT), http(201, back), code="http_201")


@pytest.mark.parametrize("name", NEW_ASK)
def test_what_the_api_may_change_in_an_ask_is_not_compared(serve: Serve, name: str) -> None:
    reworded = [{"key": "approve", "label": "Yes", "description": "Now", "recommended": True}]
    questions = [{"key": "confirm", "text": "Sure?", "options": reworded}, {"key": "note", "options": []}]
    assert (
        new_ask(serve, name, SENT, {"title": "Ship it?", "questions": questions, "text": "New", "kind": "deploy"})
        is not None
    )
    assert new_ask(serve, name, SENT | {"questions": questions}, SENT) is not None


DROPPED = [
    *range(0x21),
    *range(0x7F, 0xA1),
    *range(0x2000, 0x2010),
    *range(0x2028, 0x2030),
    *range(0x205F, 0x2070),
    0x3000,
    0xFEFF,
]
KEPT = [0x21, 0x7E, 0xA1, 0x1FFF, 0x2010, 0x2027, 0x2030, 0x205E, 0x2070, 0x2FFF, 0x3001, 0xFEFE, 0xFF00, 0x1F680]


def test_control_characters_and_spaces_of_a_title_are_not_compared(serve: Serve) -> None:
    dirty = "".join(f"{chr(c)}x" for c in DROPPED)
    clean = "x" * len(DROPPED)
    assert new_ask(serve, "create", SENT | {"title": dirty}, SENT | {"title": clean}) is not None
    assert new_ask(serve, "create", SENT | {"title": clean}, SENT | {"title": dirty}) is not None


@pytest.mark.parametrize("character", KEPT)
def test_every_other_character_of_a_title_is_compared(serve: Serve, character: int) -> None:
    for sent, back in ((f"a{chr(character)}b", "ab"), ("ab", f"a{chr(character)}b")):
        with pytest.raises(BeepyApiError, match="http_201"):
            new_ask(serve, "create", SENT | {"title": sent}, SENT | {"title": back})


def test_a_title_of_nothing_but_spaces_cannot_be_compared(serve: Serve) -> None:
    with pytest.raises(BeepyApiError, match="http_201"):
        new_ask(serve, "create", SENT | {"title": " \u200b"}, SENT | {"title": " \u200b"})


def test_an_ask_is_compared_as_it_was_written(serve: Serve) -> None:
    class Title(StrEnum):
        SHIP = "Ship it?"

    questions = tuple({**question, "options": tuple(question.get("options", ()))} for question in SENT["questions"])
    assert new_ask(serve, "create", {"title": Title.SHIP, "questions": questions}, SENT) is not None


def test_a_change_to_the_questions_during_the_call_changes_nothing(serve: Serve) -> None:
    sent = copy.deepcopy(SENT)
    seen, handler = in_turn(b"", http(201, ask("a1") | SENT))
    client = client_at(serve(handler), on_retry=lambda *_: sent["questions"].clear())
    assert client.asks.create(**sent).id == "a1"
    assert len(seen) == 2


def test_the_ask_in_a_refused_cancel_is_not_compared(serve: Serve) -> None:
    problem = {"code": "ask_not_pending", "title": "Answered.", "ask": ask("a2")}
    error, _ = failure_of(serve, lambda b: b.asks.cancel("a1"), http(409, problem))
    assert error.code == "ask_not_pending"
    assert error.problem is not None
    assert error.problem.ask is not None
    assert error.problem.ask.id == "a2"


WRITES: dict[str, Call] = {
    "asks.create": lambda b: b.asks.create(title="Ship it?", questions=QUESTIONS),
    "asks.create_and_wait": lambda b: b.asks.create_and_wait(title="Ship it?", questions=QUESTIONS),
    "posts.create": lambda b: b.posts.create(title="Deploy finished"),
    "posts.resolve": lambda b: b.posts.resolve("p1"),
    "runs.start": lambda b: b.runs.start(run_key="backup", title="Backup"),
    "runs.end": lambda b: b.runs.end("r1", result="succeeded"),
}


@pytest.mark.parametrize("name", WRITES)
@pytest.mark.parametrize("body", [{"message": "Service is starting"}, {"id": ""}, {"id": None}, ask(None)])
def test_a_write_that_names_nothing_did_not_work(serve: Serve, name: str, body: dict[str, Any]) -> None:
    assert is_final(serve, WRITES[name], http(201, body), code="http_201")


REPLAYED = "Idempotent-Replayed: true"
WITH_A_KEY: dict[str, Callable[[Beepy, str | None], Any]] = {
    "posts.create": lambda b, key: b.posts.create(title="Deploy finished", idempotency_key=key),
    "asks.create": lambda b, key: b.asks.create(title="Ship it?", questions=QUESTIONS, idempotency_key=key),
    "asks.create_and_wait": lambda b, key: b.asks.create_and_wait(
        title="Ship it?", questions=QUESTIONS, idempotency_key=key
    ),
    "runs.start": lambda b, key: b.runs.start(run_key="backup", title="Backup", idempotency_key=key),
    "runs.end": lambda b, key: b.runs.end("r1", result="succeeded", idempotency_key=key),
}


@pytest.mark.parametrize("name", WITH_A_KEY)
def test_the_second_try_of_a_call_is_no_earlier_call(serve: Serve, name: str) -> None:
    for key, replayed in ((None, False), ("deploy-1", True)):
        seen, handler = in_turn(b"", http(201, ask("x1"), REPLAYED))
        assert WITH_A_KEY[name](client_at(serve(handler)), key).replayed is replayed
        assert len(seen) == 2


def test_a_run_that_was_there_already_is_replayed_without_a_key(serve: Serve) -> None:
    base_url = serve(in_turn(http(200, {"id": "r1"}))[1])
    assert client_at(base_url).runs.start(run_key="backup", title="Backup").replayed is True


def test_the_last_read_of_a_wait_is_one_short_try(serve: Serve) -> None:
    seen: list[bytes] = []

    def silent(_connection: socket.socket, request: bytes) -> None:
        seen.append(request.split(b" ")[1])
        time.sleep(3)

    began = time.monotonic()
    with pytest.raises(BeepyNetworkError):
        client_at(serve(silent), timeout=0.3).asks.wait_for_answer("a1", timeout=0.2)
    assert seen == [b"/v1/asks/a1/wait", b"/v1/asks/a1"]
    assert time.monotonic() - began < 2


@pytest.mark.parametrize(("own", "last"), [(15.0, 10.0), (60.0, 10.0), (4.0, 4.0)])
def test_the_last_read_of_a_wait_takes_ten_seconds_at_most(
    monkeypatch: pytest.MonkeyPatch, own: float, last: float
) -> None:
    client = client_at("http://127.0.0.1:1", timeout=own)
    limits: list[float] = []

    def exchange(*given: Any) -> None:
        limits.append(given[-1])
        raise BeepyApiError(503, "http_503")

    times = iter([0.0, 0.0, 90.0, 90.0])
    client._http.now = lambda: next(times)
    monkeypatch.setattr(client._http._transport, "exchange", exchange)
    with pytest.raises(BeepyApiError):
        client.asks.wait_for_answer("a1", timeout=60)
    assert limits == [35.0, last]


def in_chunks(connection: socket.socket, _request: bytes) -> None:
    connection.sendall(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n")
    for _ in range(40):
        connection.sendall(b"%x\r\n%s\r\n" % (MB, b" " * MB))
    connection.sendall(b"2\r\n{}\r\n0\r\n\r\n")


def until_the_end(connection: socket.socket, _request: bytes) -> None:
    connection.sendall(b"HTTP/1.1 200 OK\r\n\r\n" + b" " * 40 * MB + b"{}")


def announced(connection: socket.socket, _request: bytes) -> None:
    connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n{" % (32 * MB + 1))
    time.sleep(1)


def without_an_end(connection: socket.socket, _request: bytes) -> None:
    connection.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
    while True:
        connection.sendall(b" " * MB)


@pytest.mark.parametrize("handler", [in_chunks, until_the_end, announced, without_an_end])
def test_an_answer_that_is_too_large_is_final(serve: Serve, handler: Handler) -> None:
    began = time.monotonic()
    with pytest.raises(BeepyApiError, match="http_200"):
        client_at(serve(handler), timeout=5).key.get()
    assert time.monotonic() - began < 3


def test_the_largest_answer_is_read(serve: Serve) -> None:
    body = b'{"id": "k1"}'.ljust(32 * MB)
    assert client_at(serve(in_turn(http(200, body))[1])).key.get().id == "k1"


@pytest.mark.parametrize("status", [200, 503])
@pytest.mark.parametrize("packing", ["gzip", "br", "identity, gzip"])
def test_a_packed_answer_is_final(serve: Serve, status: int, packing: str) -> None:
    answer = http(status, {"id": "k1"}, f"Content-Encoding: {packing}")
    assert is_final(serve, lambda b: b.key.get(), answer, code=f"http_{status}")


def test_an_answer_that_says_it_is_not_packed_is_read(serve: Serve) -> None:
    answer = http(200, {"id": "k1"}, "Content-Encoding: Identity")
    assert client_at(serve(in_turn(answer)[1])).key.get().id == "k1"
    client_at(serve(in_turn(http(204, b"", "Content-Encoding: gzip"))[1])).key.revoke()


@pytest.mark.parametrize("body", [b"", b"half of it"])
def test_a_redirect_is_one_before_its_body_is_read(serve: Serve, body: bytes) -> None:
    seen: list[bytes] = []

    def handler(connection: socket.socket, request: bytes) -> None:
        seen.append(request)
        connection.sendall(b"HTTP/1.1 302 Found\r\nLocation: /\r\nContent-Length: 99\r\n\r\n" + body)
        if not body:
            time.sleep(1)  # then the answer is cut off, which is another error

    with pytest.raises(BeepyNetworkError) as caught:
        client_at(serve(handler), timeout=5).key.get()
    assert (caught.value.reason, len(seen)) == ("redirect", 1)


def test_an_empty_code_is_none(serve: Serve) -> None:
    problem = http(429, {"code": "", "title": "Slow down."})
    seen, handler = in_turn(problem, http(200, {"id": "k1"}))
    assert client_at(serve(handler)).key.get().id == "k1"
    assert len(seen) == 2
    assert is_final(serve, lambda b: b.key.get(), http(422, {"code": "", "title": "No."}), code="http_422")


@pytest.mark.parametrize("status", [100, 102, 103, 199])
def test_an_interim_answer_is_skipped(serve: Serve, status: int) -> None:
    interim = f"HTTP/1.1 {status} Wait\r\nLink: </a>\r\n\r\n".encode()
    seen, handler = in_turn(interim * 2 + http(201, {"id": "p1"}))
    assert client_at(serve(handler)).posts.create(title="Deploy finished").id == "p1"
    assert len(seen) == 1


def test_interim_answers_without_an_end_stop_inside_the_time_limit(serve: Serve) -> None:
    def handler(connection: socket.socket, _request: bytes) -> None:
        while True:
            connection.sendall(b"HTTP/1.1 103 Early Hints\r\n\r\n" * 100)

    began = time.monotonic()
    with pytest.raises(BeepyNetworkError):  # some versions of Python give up after 100
        client_at(serve(handler), timeout=0.3, max_tries=1).key.get()
    assert time.monotonic() - began < 1


@pytest.mark.parametrize("stays_open", [True, False])
def test_a_change_of_protocol_is_an_error_inside_the_time_limit(serve: Serve, stays_open: bool) -> None:
    def handler(connection: socket.socket, _request: bytes) -> None:
        connection.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: other\r\n\r\n")
        if stays_open:
            time.sleep(3)

    began = time.monotonic()
    with pytest.raises(BeepyApiError, match="http_101"):
        client_at(serve(handler), timeout=2, max_tries=1).key.get()
    assert time.monotonic() - began < 2


@pytest.mark.parametrize(
    ("sent", "is_read_as"), [("3.0", 3), ("3e2", 300), ("-0.0", 0), ("9007199254740993", 2**53 + 1)]
)
def test_a_whole_number_may_have_a_point(serve: Serve, sent: str, is_read_as: int) -> None:
    body = b'{"id": "p1", "revision": %s}' % sent.encode()
    revision = client_at(serve(in_turn(http(200, body))[1])).posts.get("p1").revision
    assert (type(revision), revision) == (int, is_read_as)


@pytest.mark.parametrize("sent", ["3.5", "1e999", "NaN", "true", '"3"'])
def test_another_number_is_a_wrong_type(serve: Serve, sent: str) -> None:
    body = b'{"id": "p1", "revision": %s}' % sent.encode()
    assert is_final(serve, lambda b: b.posts.get("p1"), http(200, body))


@pytest.mark.parametrize("digits", ["9" * 16, "9" * 5000, "0" * 5000 + "11"])
def test_a_very_long_retry_after_is_not_waited_for(serve: Serve, digits: str) -> None:
    error, requests = failure_of(serve, lambda b: b.key.get(), http(503, b"", f"Retry-After: {digits}"))
    assert requests == 1
    assert error.retry_after_s == min(int(digits.lstrip("0")[:30]), 2**63 - 1)


def test_a_large_whole_number_comes_back_unchanged(serve: Serve) -> None:
    metadata = {"largest": 2**63 - 1, "smallest": -(2**63), "deep": [{"n": 2**53 + 1}]}
    base_url = serve(in_turn(http(200, ask("a1") | {"metadata": metadata}))[1])
    assert client_at(base_url).asks.get("a1").metadata == metadata


def test_a_broken_length_is_a_network_error(serve: Serve) -> None:
    broken = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n-5\r\n{}\r\n"
    seen, handler = in_turn(broken, http(200, ask("a1")))
    assert client_at(serve(handler)).asks.wait_for_answer("a1").end == "answered"
    assert len(seen) == 2
    with pytest.raises(BeepyNetworkError):
        client_at(serve(in_turn(broken)[1])).key.get()


def test_a_length_of_thousands_of_digits_is_an_error_of_ours(serve: Serve) -> None:
    answer = b"HTTP/1.1 200 OK\r\nContent-Length: " + b"9" * 5000 + b"\r\n\r\n"
    with pytest.raises(BeepyError):
        client_at(serve(in_turn(answer)[1])).key.get()


HALF = "\ud83d"  # the first half of an emoji


def test_half_an_emoji_can_be_printed(serve: Serve) -> None:
    body = {"id": "p1", "title": f"Done {HALF}", "tags": [HALF, "\U0001f680"], "new": {f"a{HALF}": [HALF]}}
    client = client_at(serve(in_turn(http(200, body))[1]))
    post = client.posts.get("p1")
    assert (post.title, post.tags) == ("Done \ufffd", ["\ufffd", "\U0001f680"])
    assert post.extra == {"new": {"a\ufffd": ["\ufffd"]}}
    raw = client.request("GET", "/v1/posts/p1")
    f"{post}{raw}".encode()
    error, _ = failure_of(serve, lambda b: b.key.get(), http(422, {"code": "bad", "title": HALF}))
    assert error.problem is not None
    assert error.problem.title == "\ufffd"


def test_half_an_emoji_in_a_page_can_be_printed(serve: Serve) -> None:
    body = {"data": [{"id": "p1", "title": HALF}], "next_cursor": HALF, f"new {HALF}": {HALF: HALF}}
    page = client_at(serve(in_turn(http(200, body))[1])).posts.list()
    assert (page.data[0].title, page.next_cursor, page.extra) == (
        "\ufffd",
        "\ufffd",
        {"new \ufffd": {"\ufffd": "\ufffd"}},
    )


@pytest.mark.parametrize("name", ["title", "new"])
@pytest.mark.parametrize("depth", [900, 5_000, 100_000])
def test_an_answer_that_is_too_deep_is_an_error_of_ours(serve: Serve, name: str, depth: int) -> None:
    deep = b"[" * depth + b"]" * depth
    post = b'{"id":"p1","%b":%b}' % (name.encode(), deep)
    problem = b'{"code":"bad","title":"Bad.","%b":%b}' % (name.encode() + b"_", deep)
    calls: list[tuple[bytes, Callable[[Beepy], object]]] = [
        (post, lambda b: b.posts.get("p1")),
        (b'{"data":[%b]}' % post, lambda b: b.posts.list()),
        (post, lambda b: b.request("GET", "/v1/posts/p1")),
    ]
    for body, call in calls:
        with suppress(BeepyApiError):
            call(client_at(serve(in_turn(http(200, body))[1])))
    error, _ = failure_of(serve, lambda b: b.key.get(), http(422, problem))
    assert error.code in ("bad", "http_422")


def test_half_an_emoji_in_bytes_can_be_printed(serve: Serve) -> None:
    body = json.dumps({"id": "p1", "title": HALF}, ensure_ascii=False).encode(errors="surrogatepass")
    client_at(serve(in_turn(http(200, body))[1])).posts.get("p1").title.encode()


@pytest.mark.parametrize("status", ["superseded", "Answered", "approved", ""])
def test_a_status_that_is_new_is_no_approval(serve: Serve, status: str) -> None:
    result = client_at(serve(in_turn(http(200, ask("a1", status)))[1])).asks.wait_for_answer("a1")
    assert (result.end, result.approved(), result.ask.approved()) == (status, False, False)
