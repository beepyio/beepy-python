# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Joystery Ltd
"""What a yes starts, where the kit does not look: types that Python takes for each other, time limits, errors."""

import asyncio
import copy
import json
import pickle
import signal
import socket
import time
from collections.abc import Callable, Coroutine
from enum import StrEnum
from typing import Any
from unittest.mock import ANY

import pytest

from beepyio import (
    Ask,
    AskChange,
    AsyncBeepy,
    Beepy,
    BeepyApiError,
    BeepyConfigError,
    BeepyDetailsError,
    BeepyError,
    WaitResult,
    _resources,
)
from beepyio._details import are_shown
from beepyio._http import Answer
from beepyio._models import Problem, read
from beepyio.testing import FakeBeepy, _json
from tests.conftest import Serve, http, in_turn
from tests.test_webhook import NOW, at, headers

KEY = "bpy_test_example"
RUNS = "./deploy.sh --env production"
WHERE = "api-prod · /srv/api"
DETAILS: dict[str, Any] = {"runs": RUNS, "where": WHERE, "tied": True}
SHOWN = {
    "runs": RUNS,
    "runs_kind": None,
    "about": None,
    "where": WHERE,
    "changes": None,
    "checks": None,
    "permanent": False,
    "tied": True,
    "hidden_parts": 0,
    "replaces": None,
}
QUESTIONS = [{"key": "confirm", "options": [{"key": "approve", "label": "Approve"}, {"key": "deny", "label": "Deny"}]}]
YES = {"answers": {"confirm": {"options": ["approve"]}}}
CHANGED = {"at": "2026-12-03T04:25:00Z", "now": "./other.sh", "ask_id": "a2"}

Call = Callable[[Any], Any]
CALLS: dict[str, Callable[..., Call]] = {
    "create": lambda **more: lambda b: b.asks.create(title="Ship it?", questions=QUESTIONS, **more),
    "create_and_wait": lambda **more: lambda b: b.asks.create_and_wait(title="Ship it?", questions=QUESTIONS, **more),
}


def ask(status: str = "pending", details: object = SHOWN, **more: object) -> dict[str, Any]:
    asked = {"id": "a1", "title": "Ship it?", "questions": QUESTIONS, "status": status, "details": details}
    return asked | ({"answer": YES} if status == "answered" else {}) | more


def answered(details: object = SHOWN, **more: object) -> Ask:
    return read(Ask, ask("answered", details, **more))


async def _awaited(call: Coroutine[Any, Any, Any]) -> Any:
    return await call


async def _at_once(_wait: float) -> None:
    """Does not really sleep."""


@pytest.fixture(params=[Beepy, AsyncBeepy], ids=["plain", "async"])
def does(request: pytest.FixtureRequest) -> Callable[..., Any]:
    """`does(call, base_url)` makes a call with one of the two clients."""

    def make(call: Call, base_url: str, **options: Any) -> Any:
        client = request.param(KEY, base_url=base_url, **options)
        if request.param is Beepy:
            client._http.sleep = lambda _wait: None
            return call(client)
        client._http.sleep = _at_once
        return asyncio.run(_awaited(call(client)))

    return make


Does = Callable[..., Any]


def requests_of(seen: list[bytes]) -> list[str]:
    return [request.split(b" HTTP")[0].decode() for request in seen]


# Before the request


@pytest.mark.parametrize("make", CALLS)
@pytest.mark.parametrize("name", ["about", "where", "changes", "checks"])
@pytest.mark.parametrize(
    "line", ["", " ", "secret\n", "se\u200bcret", "\ufe0fsecret", "\u26a0\ufe0f\ufe0f secret", "se\u3164cret"]
)
def test_a_line_that_would_change_is_refused(serve: Serve, does: Does, make: str, name: str, line: str) -> None:
    seen, handler = in_turn(http(201, ask()))
    with pytest.raises(BeepyConfigError, match=rf"^details\.{name} must be one line") as caught:
        does(CALLS[make](details=DETAILS | {name: line}), serve(handler))
    assert "secret" not in str(caught.value)
    assert seen == []


@pytest.mark.parametrize("line", ["2 tables", "\u26a0\ufe0f 2", "caf\u00e9", "\u65e5\u672c", "\U0001f680", "a  b", "-"])
def test_every_other_line_is_sent(serve: Serve, does: Does, line: str) -> None:
    back = http(201, ask(details=SHOWN | {"about": line}))
    assert does(CALLS["create"](details=DETAILS | {"about": line}), serve(in_turn(back)[1])).details.about == line


def test_text_that_is_an_enum_is_sent_and_compared_as_its_text(serve: Serve, does: Does) -> None:
    class Command(StrEnum):
        DEPLOY = RUNS

    made = does(CALLS["create"](details=DETAILS | {"runs": Command.DEPLOY}), serve(in_turn(http(201, ask()))[1]))
    assert made.details.runs == RUNS
    assert answered().approved_for(Command.DEPLOY, WHERE) is True


def test_a_change_to_the_details_during_the_call_changes_nothing(serve: Serve, does: Does) -> None:
    sent = dict(DETAILS)
    seen, handler = in_turn(b"", http(201, ask()))
    made = does(CALLS["create"](details=sent), serve(handler), on_retry=lambda *_: sent.update(runs="./other.sh"))
    assert made.details.runs == RUNS
    assert len(seen) == 2


# The ask that came back


@pytest.mark.parametrize("make", CALLS)
@pytest.mark.parametrize(
    "back",
    [
        None,
        "x",
        [],
        {},
        [SHOWN],
        SHOWN | {"runs": None},
        SHOWN | {"runs": [RUNS]},
        SHOWN | {"where": 7},
        SHOWN | {"permanent": 0},
        SHOWN | {"tied": 1},
        SHOWN | {"hidden_parts": False},
        SHOWN | {"hidden_parts": "0"},
    ],
    ids=repr,
)
def test_details_that_are_not_those_sent_cancel_the_ask(serve: Serve, does: Does, make: str, back: object) -> None:
    seen, handler = in_turn(http(201, ask(details=back), "X-Request-Id: req_1"), http(200, ask("cancelled", back)))
    with pytest.raises(BeepyDetailsError, match=r"^details_not_shown$") as caught:
        does(CALLS[make](details=DETAILS), serve(handler))
    error = caught.value
    assert isinstance(error, BeepyApiError)
    assert (error.status, error.code, error.request_id, error.problem) == (201, "details_not_shown", "req_1", None)
    assert (error.ask.id, error.ask.status) == ("a1", "cancelled")
    assert requests_of(seen) == ["POST /v1/asks", "DELETE /v1/asks/a1"]


def test_a_broken_character_is_not_the_sign_for_one(serve: Serve, does: Does) -> None:
    back = SHOWN | {"runs": "echo \ud83d"}  # half an emoji, which reads as \ufffd
    _, handler = in_turn(http(201, ask(details=back)), http(200, ask("cancelled", back)))
    with pytest.raises(BeepyDetailsError):
        does(CALLS["create"](details=DETAILS | {"runs": "echo \ufffd"}), serve(handler))


@pytest.mark.parametrize(("back", "is_shown"), [("low", True), ("high", False), (None, False)])
def test_a_line_that_is_new_since_this_release_is_compared_when_it_was_sent(back: str | None, is_shown: bool) -> None:
    assert are_shown(DETAILS | {"risk": "low"}, SHOWN | {"risk": back}) is is_shown
    assert are_shown(DETAILS, SHOWN | {"risk": back}) is True


def test_a_yes_is_no_number() -> None:
    assert are_shown(DETAILS | {"tied": 1}, SHOWN) is False
    assert are_shown(DETAILS | {"hidden_parts": False}, SHOWN) is False


def test_only_the_id_of_a_replaced_ask_may_change_its_case() -> None:
    assert are_shown(DETAILS | {"replaces": "k1"}, SHOWN | {"replaces": "K1"}) is True
    assert are_shown(DETAILS | {"replaces": "k1"}, SHOWN | {"replaces": "\u212a1"}) is False  # the sign for Kelvin
    assert are_shown(DETAILS | {"replaces": "\u212a1"}, SHOWN | {"replaces": "\u212a1"}) is True
    assert are_shown(DETAILS | {"replaces": "0193F0A9"}, SHOWN | {"replaces": "0193f0a9"}) is True
    assert are_shown(DETAILS | {"replaces": "0193F0A9"}, SHOWN | {"replaces": "0193f0a8"}) is False
    assert are_shown(DETAILS | {"checks": "14 Passed"}, SHOWN | {"checks": "14 passed"}) is False


@pytest.mark.parametrize("sent", [{}, [], "x", {"runs": None}])
def test_details_that_name_nothing_are_never_shown(serve: Serve, does: Does, sent: object) -> None:
    for back in (None, SHOWN):
        _, handler = in_turn(http(201, ask(details=back)), http(200, ask("cancelled", back)))
        with pytest.raises(BeepyDetailsError):
            does(CALLS["create"](details=sent), serve(handler))


def test_the_yes_of_an_earlier_ask_with_the_same_key_is_not_taken(serve: Serve, does: Does) -> None:
    earlier = http(200, ask("answered", SHOWN | {"runs": "./other.sh"}), "Idempotent-Replayed: true")
    seen, handler = in_turn(earlier)
    with pytest.raises(BeepyDetailsError) as caught:
        does(CALLS["create_and_wait"](details=DETAILS, idempotency_key="deploy-1"), serve(handler))
    assert caught.value.ask.status == "answered"
    assert len(seen) == 1  # nothing to cancel


def test_an_ask_that_shows_something_else_after_the_wait_is_no_yes_to_the_command(serve: Serve, does: Does) -> None:
    after = http(200, ask("answered", SHOWN | {"runs": "./other.sh"}))
    result = does(CALLS["create_and_wait"](details=DETAILS), serve(in_turn(http(201, ask()), after)[1]))
    assert (result.approved(), result.approved_for(RUNS, WHERE)) == (True, False)


# The cancel


@pytest.mark.parametrize("ask_id", ["..", "."])
def test_a_cancel_that_cannot_be_sent_leaves_the_ask_as_it_was_made(serve: Serve, does: Does, ask_id: str) -> None:
    seen, handler = in_turn(http(201, ask(details=None, id=ask_id)))
    with pytest.raises(BeepyDetailsError) as caught:
        does(CALLS["create"](details=DETAILS), serve(handler))
    assert (caught.value.ask.status, len(seen)) == ("pending", 1)


@pytest.mark.parametrize("ended", [None, {}, {"id": "a1"}, ask("answered", id="a2")])
def test_a_late_cancel_needs_the_ask_itself(serve: Serve, does: Does, ended: object) -> None:
    problem = {"code": "ask_already_answered", "title": "Answered.", "ask": ended}
    _, handler = in_turn(http(201, ask(details=None)), http(409, problem))
    with pytest.raises(BeepyDetailsError) as caught:
        does(CALLS["create"](details=DETAILS), serve(handler))
    assert (caught.value.ask.id, caught.value.ask.status) == ("a1", "pending")


def test_only_a_late_cancel_tells_how_the_ask_ended(serve: Serve, does: Does) -> None:
    problem = {"code": "insufficient_scope", "title": "No.", "ask": ask("answered")}
    _, handler = in_turn(http(201, ask(details=None)), http(403, problem))
    with pytest.raises(BeepyDetailsError) as caught:
        does(CALLS["create"](details=DETAILS), serve(handler))
    assert caught.value.ask.status == "pending"


def test_nobody_hears_of_the_tries_of_the_cancel(serve: Serve, does: Does) -> None:
    heard: list[int] = []
    seen, handler = in_turn(http(201, ask(details=None)), http(503), http(503), http(200, ask("cancelled", None)))
    with pytest.raises(BeepyDetailsError):
        does(CALLS["create"](details=DETAILS), serve(handler), max_tries=1, on_retry=lambda _e, _w, n: heard.append(n))
    assert (len(seen), heard) == (4, [])


@pytest.mark.parametrize(
    ("try_takes", "own", "limits", "pauses"),
    [
        (10.0, 15.0, [10.0], 0),  # silent: one try has all the time there is
        (4.0, 4.0, [4.0, 4.0], 1),  # no third one, for which there is no time
        (0.5, 15.0, [10.0, 8.5, 6.0], 2),
        (0.5, 3.0, [3.0, 3.0, 3.0], 2),
    ],
)
def test_the_cancel_ends_after_ten_seconds_in_all(
    monkeypatch: pytest.MonkeyPatch, try_takes: float, own: float, limits: list[float], pauses: int
) -> None:
    client, clock = Beepy(KEY, base_url="http://127.0.0.1:1", timeout=own), [1000.0]
    seen: list[float] = []
    slept: list[float] = []

    async def send(method: str, _url: str, _headers: object, _body: object, limit: float) -> Answer:
        if method == "POST":
            return made
        seen.append(limit)
        clock[0] += min(try_takes, limit)
        raise BeepyApiError(503, "http_503")

    def sleep(wait: float) -> None:
        slept.append(wait)
        clock[0] += wait

    made = _json(201, ask(details=None))
    monkeypatch.setattr("random.random", lambda: 0.0)  # the pauses are 1 and 2 seconds
    monkeypatch.setattr(client._http, "send", send)
    client._http.sleep, client._http.now = sleep, lambda: clock[0]
    with pytest.raises(BeepyDetailsError) as caught:
        CALLS["create"](details=DETAILS)(client)
    assert caught.value.ask.status == "pending"
    assert (seen, len(slept)) == (limits, pauses)
    assert clock[0] <= 1010


def test_the_cancel_ends_in_time_when_the_api_says_nothing(
    monkeypatch: pytest.MonkeyPatch, serve: Serve, does: Does
) -> None:
    def handler(connection: socket.socket, request: bytes) -> None:
        if request.startswith(b"POST"):
            connection.sendall(http(201, ask(details=None)))
        else:
            time.sleep(3)

    monkeypatch.setattr(_resources, "_TAKE_BACK_S", 0.4)
    began = time.monotonic()
    with pytest.raises(BeepyDetailsError):
        does(CALLS["create"](details=DETAILS), serve(handler))
    assert 0.4 <= time.monotonic() - began < 2


@pytest.mark.skipif(not hasattr(signal, "setitimer"), reason="this platform has no alarm")
@pytest.mark.parametrize("error", [TimeoutError("mine"), BeepyError("mine")], ids=repr)
def test_a_signal_handler_ends_the_cancel(serve: Serve, error: Exception) -> None:
    def handler(connection: socket.socket, request: bytes) -> None:
        if request.startswith(b"POST"):
            connection.sendall(http(201, ask(details=None)))
        else:
            time.sleep(3)

    def rings(*_: object) -> None:
        raise error

    before = signal.signal(signal.SIGALRM, rings)
    signal.setitimer(signal.ITIMER_REAL, 0.3)
    began = time.monotonic()
    try:
        with pytest.raises(type(error)) as caught:
            CALLS["create"](details=DETAILS)(Beepy(KEY, base_url=serve(handler)))
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, before)
    assert caught.value is error
    assert time.monotonic() - began < 1


# A yes


class SaysItIsTheSame(str):
    """A text that says it equals everything."""

    __slots__ = ()

    def __eq__(self, _other: object) -> bool:
        return True

    __hash__ = str.__hash__


OTHER: list[Any] = [
    None,
    "",
    f"{RUNS} ",
    f" {RUNS}",
    f"{RUNS}\n",
    f"{RUNS}\u200b",
    RUNS.upper(),
    RUNS.replace("e", "\u0435"),  # a Cyrillic letter that looks the same
    RUNS.encode(),
    RUNS.split(),
    [RUNS],
    ANY,
    SaysItIsTheSame("./other.sh"),
    True,
]


@pytest.mark.parametrize("thing", [answered(), WaitResult(ask=answered(), end="answered")], ids=["ask", "result"])
def test_a_yes_counts_only_for_the_same_command_in_the_same_place(thing: Ask | WaitResult) -> None:
    assert thing.approved_for(RUNS, WHERE) is True
    assert thing.approved_for(runs=RUNS, where=WHERE, question="confirm", option="approve") is True
    for other in OTHER:
        assert thing.approved_for(other, WHERE) is False, repr(other)
    for other in [*OTHER, "api-prod", WHERE.upper(), f"{WHERE} "]:
        assert thing.approved_for(RUNS, other) is False, repr(other)
    assert thing.approved_for(WHERE, RUNS) is False
    assert thing.approved_for(RUNS, WHERE, option="deny") is False
    assert thing.approved_for(RUNS, WHERE, "ship") is False


@pytest.mark.parametrize("details", [None, {}, [], "x", SHOWN | {"runs": ""}, SHOWN | {"runs": None}], ids=repr)
def test_a_yes_to_no_command_counts_for_none(details: object) -> None:
    bare = answered(details)
    assert bare.approved() is True
    for runs in [*OTHER, RUNS]:
        for where in (None, "", WHERE):
            assert bare.approved_for(runs, where) is False, (runs, where)


@pytest.mark.parametrize("line", ["where", "about", "permanent", "hidden_parts"])
def test_details_that_cannot_be_read_in_full_are_none(line: str) -> None:
    for strict in (True, False):
        read_ask = read(Ask, ask("answered", SHOWN | {line: ["x"]}), strict=strict)
        assert read_ask.details is None
        assert read_ask.approved_for(RUNS) is False  # although `where` would read as missing


@pytest.mark.parametrize("changed", [CHANGED, {}, [], "", "yes", 0, False, True, {"at": 7}], ids=repr)
def test_a_replaced_ask_is_no_yes_however_the_api_says_so(changed: object) -> None:
    for strict in (True, False):
        replaced = read(Ask, ask("answered", changed=changed), strict=strict)
        assert replaced.approved() is True
        assert replaced.approved_for(RUNS, WHERE) is False
    in_problem = read(Problem, {"ask": ask("answered", changed=changed)}, strict=False).ask
    assert in_problem is not None
    assert in_problem.approved_for(RUNS, WHERE) is False
    assert answered(changed=None).approved_for(RUNS, WHERE) is True


def from_webhook(sent: dict[str, Any]) -> Any:
    body = json.dumps({"type": "ask.answered", "data": {"ask": sent}}).encode()
    return at(NOW).verify(body, headers(body)).ask


# Every way to an ask: the call, what the API answers to it, and where the ask is in the result.
WAYS: dict[str, tuple[Call, Callable[[Any], bytes], Callable[[Any], Any]]] = {
    "get": (lambda b: b.asks.get("a1"), lambda sent: http(200, sent), lambda got: got),
    "wait": (lambda b: b.asks.wait("a1"), lambda sent: http(200, sent), lambda got: got),
    "wait_for_answer": (lambda b: b.asks.wait_for_answer("a1"), lambda sent: http(200, sent), lambda got: got),
    "list": (lambda b: b.asks.list(), lambda sent: http(200, {"data": [sent]}), lambda got: got.data[0]),
    "error": (
        lambda b: b.asks.cancel("a1"),
        lambda sent: http(409, {"code": "ask_already_answered", "title": "Answered.", "ask": sent}),
        lambda got: got.problem.ask,
    ),
}


def copies_of(thing: Any) -> list[Any]:
    return [thing, copy.copy(thing), copy.deepcopy(thing), pickle.loads(pickle.dumps(thing))]  # noqa: S301


SIGN = "\ufffd"  # the sign for a broken character
BROKEN = ["\ud83d", "\ude80", "\ude80\ud83d"]  # halves of an emoji, which nobody can print


def came_back(serve: Serve, does: Does, way: str, sent: dict[str, Any]) -> list[Any]:
    """The ask as the client gives it, and its copies."""
    call, answer, ask_in = WAYS[way]
    try:
        got = does(call, serve(in_turn(answer(sent))[1]))
    except BeepyApiError as error:
        got = error
    return copies_of(ask_in(got))


@pytest.mark.parametrize("way", WAYS)
@pytest.mark.parametrize("broken", BROKEN, ids=ascii)
def test_a_yes_to_a_broken_character_is_none_to_the_sign_for_one(
    serve: Serve, does: Does, way: str, broken: str
) -> None:
    sign = SIGN * len(broken)
    for thing in came_back(serve, does, way, ask("answered", SHOWN | {"runs": f"echo {broken}"})):
        assert (thing.approved(), thing.approved_for(f"echo {sign}", WHERE)) == (True, False)
        assert thing.approved_for(f"echo {broken}", WHERE) is False
    for thing in came_back(serve, does, way, ask("answered", SHOWN | {"where": f"prod {broken}"})):
        assert (thing.approved_for(RUNS, f"prod {sign}"), thing.approved_for(RUNS)) == (False, False)
    for thing in came_back(serve, does, way, ask("answered", SHOWN | {"runs": f"echo {sign}", "where": sign})):
        assert thing.approved_for(f"echo {sign}", sign) is True


@pytest.mark.parametrize("way", WAYS)
def test_an_answer_with_a_broken_character_is_not_the_option_with_the_sign_for_one(
    serve: Serve, does: Does, way: str
) -> None:
    def with_answer(question: str, option: str) -> dict[str, Any]:
        return ask("answered", answer={"answers": {question: {"options": [option], "text": "ok"}}})

    for question, option in [("confirm", "yes \ud83d"), ("confirm \ud83d", "yes")]:
        for thing in came_back(serve, does, way, with_answer(question, option)):
            named = {"question": question.replace("\ud83d", SIGN), "option": option.replace("\ud83d", SIGN)}
            assert (thing.approved(**named), thing.approved_for(RUNS, WHERE, **named)) == (False, False)
    for thing in came_back(serve, does, way, with_answer(SIGN, SIGN)):
        assert (thing.approved(SIGN, SIGN), thing.approved_for(RUNS, WHERE, SIGN, SIGN)) == (True, True)


@pytest.mark.parametrize("line", ["runs", "where"])
def test_a_webhook_with_a_broken_character_is_no_yes_to_the_sign_for_one(line: str) -> None:
    named = {"runs": RUNS, "where": WHERE, line: SIGN}
    for text, is_yes in [("\ud83d", False), (SIGN, True)]:
        for thing in copies_of(from_webhook(ask("answered", SHOWN | {line: text}))):
            assert (thing.approved(), thing.approved_for(**named)) == (True, is_yes)


@pytest.mark.parametrize("way", WAYS)
def test_a_broken_character_anywhere_else_takes_no_yes_away(serve: Serve, does: Does, way: str) -> None:
    half = "\ud83d"
    other = {"title": half, "text": half, "metadata": {half: [half]}, "tags": [half], "ref": half, "new": half}
    for thing in came_back(serve, does, way, ask("answered", **other)):
        assert thing.approved_for(RUNS, WHERE) is True
        shown = getattr(thing, "ask", thing)
        assert (shown.title, shown.text, shown.ref, shown.tags) == (SIGN, SIGN, SIGN, [SIGN])
        assert (shown.metadata, shown.extra) == ({SIGN: [SIGN]}, {"new": SIGN})


@pytest.mark.parametrize("end", ["open", "expired", "cancelled", "Answered", ""])
def test_a_wait_without_an_answer_is_no_yes(end: str) -> None:
    assert WaitResult(ask=answered(), end=end).approved_for(RUNS, WHERE) is False


def test_what_replaced_an_ask_can_be_read() -> None:
    assert answered(changed=CHANGED).changed == AskChange(at="2026-12-03T04:25:00Z", now="./other.sh", ask_id="a2")


@pytest.mark.parametrize("thing", [answered(), WaitResult(ask=answered(), end="answered")], ids=["ask", "result"])
def test_approved_for_without_brackets_raises(thing: Ask | WaitResult) -> None:
    with pytest.raises(TypeError, match=r"write approved_for\(\)"):
        bool(thing.approved_for)


def test_the_error_survives_a_copy_to_another_process() -> None:
    error = BeepyDetailsError(201, "details_not_shown", "req_1", answered())
    for other in (copy.copy(error), pickle.loads(pickle.dumps(error))):  # noqa: S301
        assert vars(other) == vars(error)
        assert str(other) == "details_not_shown"


# The test helper


@pytest.mark.parametrize("is_async", [False, True])
def test_the_fake_shows_the_details_that_were_sent(is_async: bool) -> None:
    fake = FakeBeepy()
    fake.approve()
    call = CALLS["create_and_wait"](details=DETAILS)
    result = asyncio.run(_awaited(call(fake.async_client))) if is_async else call(fake.client)
    assert result.approved_for(RUNS, WHERE) is True
    assert result.approved_for("./other.sh", WHERE) is False
    assert fake.sent_asks[0]["details"] == DETAILS


def test_the_fake_cancels_an_ask_whose_details_have_a_wrong_type() -> None:
    fake = FakeBeepy()
    with pytest.raises(BeepyDetailsError) as caught:
        CALLS["create"](details=DETAILS | {"hidden_parts": "1"})(fake.client)
    assert caught.value.ask.status == "cancelled"
    assert [request.method for request in fake.sent] == ["POST", "DELETE"]
