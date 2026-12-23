# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Joystery Ltd
"""The test helper, where the kit does not look: tries, threads, the environment, and code that hides errors."""

import asyncio
import json
import socket
import subprocess
import sys
import threading
import time
from base64 import b64encode
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any

import pytest

from beepyio import (
    Ask,
    AsyncBeepy,
    Beepy,
    BeepyApiError,
    BeepyConfigError,
    BeepyError,
    BeepyNetworkError,
    BeepyWebhookError,
    WaitResult,
    Webhook,
)
from beepyio.testing import FakeBeepy, SentRequest, SignedEvent, signed_event
from tests.conftest import Serve, http, in_turn

OPTIONS = [{"key": "approve", "label": "Approve"}, {"key": "deny", "label": "Deny"}]
QUESTIONS = [{"key": "confirm", "options": OPTIONS}]
SHIP: dict[str, Any] = {"title": "Ship v2.4.1?", "questions": QUESTIONS}
SECRET, OTHER_SECRET = (f"whsec_{b64encode(key).decode()}" for key in (b"example-not-a-real-one", b"another-example"))
NOBODY = (
    'Nobody was told how to answer the ask "Ship v2.4.1?". Call approve(), deny(), answer(...), expire() or '
    "no_answer() on the fake before your code sends the ask."
)

Way = Callable[[FakeBeepy, str], Ask]


@pytest.fixture(autouse=True)
def no_connection(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """Every address that something wants to reach. The fake never does."""
    asked: list[object] = []

    def lookup(host: object, *_: object, **__: object) -> Any:
        asked.append(host)
        raise OSError("a test of the fake looked up an address")

    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    return asked


def hears_retries(client: Beepy | AsyncBeepy) -> list[int]:
    """The number of each try after the first."""
    tries: list[int] = []
    client._http._on_retry = lambda _error, _wait, next_try: tries.append(next_try)
    return tries


def done(call: Any) -> Any:
    """The result of a call of either client."""
    return asyncio.run(call) if asyncio.iscoroutine(call) else call


def mistake_of(call: Callable[[], object]) -> str:
    with pytest.raises(AssertionError) as caught:
        call()
    assert not isinstance(caught.value, BeepyError)
    return str(caught.value)


# The client


def test_it_reads_nothing_from_the_environment(
    monkeypatch: pytest.MonkeyPatch, no_connection: list[object], serve: Serve
) -> None:
    seen, handler = in_turn(http(201, {"id": "from the server"}))
    address = serve(handler)
    monkeypatch.setenv("BEEPY_API_KEY", "bpy_test_of_the_environment")
    for name in ("BEEPY_API_URL", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(name, address)
    fake = FakeBeepy()
    assert fake.client.posts.create(title="Deployed").id == "00000000-0000-7000-8000-000000000001"
    assert asyncio.run(fake.async_client.posts.create(title="Deployed")).id == "00000000-0000-7000-8000-000000000002"
    assert (seen, no_connection) == ([], [])


def test_the_clients_are_the_normal_ones() -> None:
    fake = FakeBeepy()
    assert (type(fake.client), type(fake.async_client)) == (Beepy, AsyncBeepy)
    for client in (fake.client, fake.async_client):
        assert repr(client) == f"{type(client).__name__}(base_url='https://beepy.invalid')"
        assert (client._http.timeout, client._http._max_tries, client._http._on_retry) == (15.0, 3, None)
    assert fake.client is fake.client
    with pytest.raises(BeepyConfigError, match="post_id"):
        fake.client.posts.get("")
    assert fake.sent == []


def test_the_normal_import_does_not_load_the_helper() -> None:
    code = "import sys, beepyio; sys.exit('beepyio.testing' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 0  # noqa: S603


# What an ask reads as

WAYS: dict[str, Way] = {
    "get": lambda fake, ask_id: fake.client.asks.get(ask_id),
    "wait": lambda fake, ask_id: fake.client.asks.wait(ask_id),
    "wait_for_answer": lambda fake, ask_id: fake.client.asks.wait_for_answer(ask_id).ask,
    "async get": lambda fake, ask_id: asyncio.run(fake.async_client.asks.get(ask_id)),
    "async wait": lambda fake, ask_id: asyncio.run(fake.async_client.asks.wait(ask_id)),
    "async wait_for_answer": lambda fake, ask_id: asyncio.run(fake.async_client.asks.wait_for_answer(ask_id)).ask,
}


@pytest.mark.parametrize("way", WAYS)
@pytest.mark.parametrize(
    ("line", "status", "picked"),
    [
        ("approve", "answered", "approve"),
        ("deny", "answered", "deny"),
        ("expire", "expired", None),
        ("no_answer", "pending", None),
    ],
)
def test_what_each_line_makes_of_an_ask(way: str, line: str, status: str, picked: str | None) -> None:
    fake = FakeBeepy()
    getattr(fake, line)()
    sent = fake.client.asks.create(**SHIP)
    assert (sent.status, sent.answer) == ("pending", None)
    for _ in range(2):  # it stays so
        ask = WAYS[way](fake, sent.id)
        assert (ask.id, ask.title, ask.status) == (sent.id, "Ship v2.4.1?", status)
        assert ask.approved() is (picked == "approve")
        assert ask.retry_after_s == (30 if status == "pending" else None)
        if picked is None:
            assert ask.answer is None
            continue
        assert ask.answer is not None
        assert ask.answer.answers["confirm"].options == [picked]
        assert (ask.answer.answered_as, ask.answer.source) == ("recipient", "app")
        assert ask.answer.answered_by is not None
        assert (ask.answer.answered_by.first_name, ask.answer.answered_by.last_name) == ("Test", "Person")


@pytest.mark.parametrize("way", WAYS)
def test_an_ask_without_a_line_is_a_mistake(way: str) -> None:
    fake = FakeBeepy()
    sent = fake.client.asks.create(**SHIP)
    assert mistake_of(lambda: WAYS[way](fake, sent.id)) == NOBODY


@pytest.mark.parametrize(
    ("answers", "questions", "text"),
    [
        (
            {"confirm": "yes"},
            QUESTIONS,
            'answer(...) picks "yes", but the question "confirm" of the ask "Ship v2.4.1?" has: approve, deny. '
            "Use answer(...) with one of these.",
        ),
        (
            {"confirm": "approve", "ship": "go"},
            QUESTIONS,
            'answer(...) answers the question "ship", but the ask "Ship v2.4.1?" has: confirm. '
            "Use answer(...) with each of its questions and no other.",
        ),
        (
            {"confirm": "approve"},
            [*QUESTIONS, {"key": "note", "allow_text": True}],
            'answer(...) leaves out the question "note" of the ask "Ship v2.4.1?", which has: confirm, note. '
            "Use answer(...) with each of its questions and no other.",
        ),
    ],
)
def test_an_answer_that_does_not_fit_names_the_fix(
    answers: dict[str, str], questions: list[dict[str, Any]], text: str
) -> None:
    fake = FakeBeepy()
    fake.answer(answers)
    sent = fake.client.asks.create(title="Ship v2.4.1?", questions=questions)
    assert sent.status == "pending"
    assert mistake_of(lambda: fake.client.asks.get(sent.id)) == text


@pytest.mark.parametrize("line", ["approve", "deny"])
def test_approve_and_deny_are_only_for_the_question_confirm(line: str) -> None:
    fake = FakeBeepy()
    getattr(fake, line)()
    questions = [{"key": "ship", "options": OPTIONS}]
    text = mistake_of(lambda: fake.client.asks.create_and_wait(title="Ship v2.4.1?", questions=questions))
    assert text.startswith(f'{line}() answers the question "confirm", but the ask "Ship v2.4.1?" has: ship.')


def test_a_text_is_never_an_approval() -> None:
    fake = FakeBeepy()
    fake.approve()
    result = fake.client.asks.create_and_wait(title="Why?", questions=[{"key": "confirm", "allow_text": True}])
    assert result.ask.answer is not None
    assert result.ask.answer.answers["confirm"].text == "approve"
    assert not result.approved()


def test_the_key_of_an_option_is_that_option_also_where_a_text_is_allowed() -> None:
    fake = FakeBeepy()
    fake.approve()
    questions = [{"key": "confirm", "options": OPTIONS, "allow_text": True}]
    assert fake.client.asks.create_and_wait(title="Ship v2.4.1?", questions=questions).approved()


def test_the_answers_are_those_of_the_moment_of_the_line() -> None:
    fake = FakeBeepy()
    answers = {"confirm": "deny"}
    fake.answer(answers)
    answers["confirm"] = "approve"
    assert not fake.client.asks.create_and_wait(**SHIP).approved()


# Mistakes


def after_a_failure(fake: FakeBeepy) -> None:
    fake.no_network()
    fake.approve()


def two_failures(fake: FakeBeepy) -> None:
    fake.fail(503, "service_unavailable")
    fake.no_network()


MISTAKES: dict[str, Callable[[FakeBeepy], object]] = {
    "an ask nobody answers": lambda fake: fake.client.asks.create_and_wait(**SHIP),
    "a line after a failure": after_a_failure,
    "a second failure": two_failures,
    "a status that is no error": lambda fake: fake.fail(399, "not_found"),
    "a status that is no number": lambda fake: fake.fail("503", "service_unavailable"),  # type: ignore[arg-type]
    "a code of spaces": lambda fake: fake.fail(503, " "),
    "no code": lambda fake: fake.fail(503, None),  # type: ignore[arg-type]
    "answers that are no mapping": lambda fake: fake.answer("approve"),  # type: ignore[arg-type]
    "no answers": lambda fake: fake.answer(None),  # type: ignore[arg-type]
    "an answer that is no text": lambda fake: fake.answer({"confirm": True}),  # type: ignore[dict-item]
    "a list": lambda fake: fake.client.asks.list(),
    "the key": lambda fake: fake.client.key.revoke(),
    "a query": lambda fake: fake.client.request("POST", "/v1/posts", {"dry_run": True}, {"title": "Deployed"}),
    "a query of a call without a result": lambda fake: fake.client.request("DELETE", "/v1/posts/7", {"dry_run": True}),
    "an unknown run": lambda fake: fake.client.runs.get("nightly"),
}
USES: dict[str, Callable[[FakeBeepy], object]] = {
    "sent": lambda fake: fake.sent,
    "sent_posts": lambda fake: fake.sent_posts,
    "sent_asks": lambda fake: fake.sent_asks,
    "client": lambda fake: fake.client,
    "async_client": lambda fake: fake.async_client,
    "approve": lambda fake: fake.approve(),
    "deny": lambda fake: fake.deny(),
    "answer": lambda fake: fake.answer({"confirm": "approve"}),
    "expire": lambda fake: fake.expire(),
    "no_answer": lambda fake: fake.no_answer(),
    "fail": lambda fake: fake.fail(503, "service_unavailable"),
    "no_network": lambda fake: fake.no_network(),
}


@pytest.mark.parametrize("mistake", MISTAKES)
def test_a_mistake_is_raised_again_at_every_later_use(mistake: str) -> None:
    fake = FakeBeepy()
    client, async_client = fake.client, fake.async_client
    text = mistake_of(lambda: MISTAKES[mistake](fake))
    assert text
    for use in USES.values():
        assert mistake_of(lambda use=use: use(fake)) == text  # type: ignore[misc]
    assert mistake_of(lambda: client.posts.create(title="Deployed")) == text
    assert mistake_of(lambda: asyncio.run(async_client.posts.create(title="Deployed"))) == text


@pytest.mark.parametrize("call", ["channels", "key", "posts", "request"])
def test_an_unknown_call_names_the_way_out(call: str) -> None:
    fake = FakeBeepy()
    calls: dict[str, Callable[[], object]] = {
        "channels": fake.client.channels.list,
        "key": fake.client.key.get,
        "posts": lambda: fake.client.posts.get("0193f0a9-2222-7aaa-8bbb-000000000001"),
        "request": lambda: fake.client.request("GET", "/v1/files/7"),
    }
    text = mistake_of(calls[call])
    assert "GET /v1/" in text
    assert "base_url" in text


def test_code_that_hides_every_error_does_not_hide_a_mistake() -> None:
    def careless(beepy: Beepy) -> bool:
        try:
            return beepy.asks.create_and_wait(**SHIP).approved()
        except Exception:
            return False

    fake = FakeBeepy()
    assert not careless(fake.client)
    assert mistake_of(lambda: fake.sent) == NOBODY
    assert mistake_of(lambda: careless(fake.client)) == NOBODY


def test_a_mistake_in_a_thread_that_nobody_looks_at_is_not_lost() -> None:
    fake = FakeBeepy()
    client = fake.client
    with ThreadPoolExecutor(1) as pool:
        pool.submit(lambda: client.asks.create_and_wait(**SHIP))
    assert mistake_of(lambda: fake.sent_asks) == NOBODY


def test_a_mistake_comes_out_of_the_await() -> None:
    fake = FakeBeepy()

    async def main() -> None:
        with pytest.raises(AssertionError, match="Nobody was told"):
            await fake.async_client.asks.create_and_wait(**SHIP)

    asyncio.run(main())
    assert mistake_of(lambda: fake.sent) == NOBODY


# Failures

FAILURES = [
    ("503", lambda fake: fake.fail(503, "service_unavailable"), [2, 3]),
    ("rate_limited", lambda fake: fake.fail(429, "rate_limited"), [2, 3]),
    ("quota", lambda fake: fake.fail(429, "limit_exceeded"), []),
    ("422", lambda fake: fake.fail(422, "validation_failed"), []),
    ("paused", lambda fake: fake.fail(503, "feature_paused"), []),
    ("no network", lambda fake: fake.no_network(), [2, 3]),
]


@pytest.mark.parametrize("is_async", [False, True])
@pytest.mark.parametrize(("line", "retries"), [f[1:] for f in FAILURES], ids=[f[0] for f in FAILURES])
def test_a_failure_is_tried_again_as_with_the_api(
    line: Callable[[FakeBeepy], None], retries: list[int], is_async: bool
) -> None:
    fake = FakeBeepy()
    line(fake)
    client = fake.async_client if is_async else fake.client
    heard = hears_retries(client)
    begin = time.monotonic()
    with pytest.raises((BeepyApiError, BeepyNetworkError)):
        done(client.posts.create(title="Deployed"))
    assert heard == retries
    assert time.monotonic() - begin < 1  # one real pause is longer
    assert fake.sent_posts == [{"title": "Deployed"}]


def test_the_error_is_the_one_of_the_line() -> None:
    fake = FakeBeepy()
    fake.fail(429, "limit_exceeded")
    with pytest.raises(BeepyApiError) as caught:
        fake.client.posts.create(title="Deployed")
    error = caught.value
    assert error.problem is not None
    assert (error.status, error.code, error.problem.status) == (429, "limit_exceeded", 429)


def test_equal_calls_are_listed_one_by_one_and_their_tries_are_not() -> None:
    fake = FakeBeepy()
    fake.fail(503, "service_unavailable")
    heard = hears_retries(fake.client)
    for _ in range(2):
        with pytest.raises(BeepyApiError):
            fake.client.runs.heartbeat("nightly")
    assert heard == [2, 3, 2, 3]
    beat = SentRequest(method="PATCH", path="/v1/runs/nightly", json={}, idempotency_key=None)
    assert fake.sent == [beat, beat]


# What was sent, and what comes back


def test_sent_is_what_went_out() -> None:
    fake = FakeBeepy()
    body = {"rows": [1, 2.5, None, "ü"]}
    fake.client.posts.create(title="Deployed", body=body, tags=("a", "b"), idempotency_key="deploy-1")
    body["rows"].append("later")
    sent = {"title": "Deployed", "body": {"rows": [1, 2.5, None, "ü"]}, "tags": ["a", "b"]}
    assert fake.sent == [SentRequest(method="POST", path="/v1/posts", json=sent, idempotency_key="deploy-1")]
    fake.sent.clear()
    assert fake.sent_posts == [sent]
    assert fake.sent_asks == []


def test_a_post_reads_as_it_was_made_and_resolved() -> None:
    fake = FakeBeepy()
    link = {"url": "https://ci.example.com/7", "label": "Build"}
    post = fake.client.posts.create(title="Deployed", links=[link], tone="success", collapse_key="deploy")
    assert (post.outcome, post.status, post.resolved_at, post.priority) == ("created", "open", None, "normal")
    assert (post.links[0].url, post.links[0].host, post.links[0].label) == (link["url"], "ci.example.com", "Build")
    assert fake.client.posts.resolve(post.id).status == "resolved"
    read = asyncio.run(fake.async_client.posts.get(post.id))
    assert (read.title, read.tone, read.collapse_key, read.status) == ("Deployed", "success", "deploy", "resolved")
    assert read.resolved_at


@pytest.mark.parametrize("result", ["succeeded", "failed", "cancelled"])
def test_a_run_reads_as_it_ended(result: str) -> None:
    fake = FakeBeepy()
    started = fake.client.runs.start(run_key="backup", title="Nightly backup", step_count=3)
    assert (started.status, started.ended_at, started.replayed) == ("running", None, False)
    fake.client.runs.update("backup", step_index=2, step_label="Upload")
    ended = fake.client.runs.end("backup", result=result, text="Done")
    read = asyncio.run(fake.async_client.runs.get(started.id))
    assert read == ended
    assert (read.status, read.result_text, read.step_index, read.step_count) == (result, "Done", 2, 3)
    assert read.step_label == "Upload"
    assert read.ended_at


def test_a_run_that_ends_without_a_result_has_succeeded() -> None:
    fake = FakeBeepy()
    run = fake.client.runs.start(run_key="backup", title="Nightly backup")
    fake.client.request("POST", f"/v1/runs/{run.id}/end", json={})
    assert fake.client.runs.get(run.id).status == "succeeded"


def test_a_run_key_that_is_used_again_finds_the_newest_run() -> None:
    fake = FakeBeepy()
    runs = [fake.client.runs.start(run_key="backup", title=title) for title in ("Monday", "Tuesday")]
    assert fake.client.runs.get("backup") == runs[1]
    assert fake.client.runs.get(runs[0].id).title == "Monday"


def test_a_cancelled_ask_is_no_approval() -> None:
    fake = FakeBeepy()
    fake.approve()
    ask = fake.client.asks.create(**SHIP)
    assert fake.client.asks.get(ask.id).approved()
    assert fake.client.asks.cancel(ask.id).status == "cancelled"
    result = fake.client.asks.wait_for_answer(ask.id)
    assert (result.end, result.approved(), result.ask.answer) == ("cancelled", False, None)


def test_a_field_of_another_type_does_not_break_the_answer() -> None:
    fake = FakeBeepy()
    fake.approve()
    assert fake.client.posts.create(title=5, tags="deploy", links=["x"]).id  # type: ignore[arg-type,list-item]
    fake.client.request("POST", "/v1/posts", json=["no", "object"])
    ask = fake.client.asks.create(**SHIP, text=5, tags="deploy")  # type: ignore[arg-type]
    assert ask.status == "pending"
    assert fake.client.runs.start(run_key="r", title="Run", step_count="3").id  # type: ignore[arg-type]
    assert fake.sent_posts[0] == {"title": 5, "tags": "deploy", "links": ["x"]}


@pytest.mark.parametrize(
    "wrong",
    [{"title": ""}, {"title": 5}, {"questions": []}, {"questions": "confirm"}, {"questions": [*QUESTIONS, "x"]}],
)
def test_an_ask_without_a_title_or_questions_is_an_error(wrong: dict[str, Any]) -> None:
    fake = FakeBeepy()
    with pytest.raises(BeepyApiError, match="http_201"):
        fake.client.asks.create(**SHIP | wrong)
    assert fake.sent_asks == [SHIP | wrong]


# Time, threads and async code


@pytest.mark.parametrize("is_async", [False, True])
def test_a_wait_of_a_day_takes_no_time(is_async: bool) -> None:
    fake = FakeBeepy()
    fake.no_answer()
    begin = time.monotonic()
    if is_async:
        result = asyncio.run(fake.async_client.asks.create_and_wait(**SHIP, timeout=86_400))
    else:
        result = fake.client.asks.create_and_wait(**SHIP, timeout=86_400)
    assert (result.end, result.approved()) == ("open", False)
    assert time.monotonic() - begin < 2


LONG = {"a year": 365 * 86_400.0, "an age": 1e18, "the longest there is": sys.float_info.max}


def counts_requests(client: Beepy | AsyncBeepy) -> None:
    """Ends a wait that goes on and on."""
    http, left = client._http, iter(range(5_000))
    send = http.send

    async def counted(*args: Any) -> Any:
        if next(left, None) is None:
            raise AssertionError("it goes on and on")
        return await send(*args)

    http.send = counted  # type: ignore[assignment,method-assign]


@pytest.mark.parametrize("is_async", [False, True])
@pytest.mark.parametrize("timeout", LONG.values(), ids=LONG)
def test_the_longest_wait_ends_at_once(timeout: float, is_async: bool) -> None:
    fake = FakeBeepy()
    fake.no_answer()
    fake.approve()
    beepy: Any = fake.async_client if is_async else fake.client
    counts_requests(beepy)

    def result_of(call: Any) -> Any:
        return done(call) if is_async else call

    ask = result_of(beepy.asks.create(**SHIP))
    for _ in range(2):  # the second starts late in the time of the fake
        result = result_of(beepy.asks.wait_for_answer(ask, timeout=timeout))
        assert (result.end, result.ask.status, result.ask.retry_after_s) == ("open", "pending", 30)
    assert result_of(beepy.asks.create_and_wait(**SHIP)).approved()


@pytest.mark.parametrize("timeout", LONG.values(), ids=LONG)
@pytest.mark.parametrize(
    ("line", "error"),
    [(lambda f: f.fail(503, "service_unavailable"), BeepyApiError), (lambda f: f.no_network(), BeepyNetworkError)],
    ids=["503", "no network"],
)
def test_the_longest_wait_that_only_fails_ends_at_once(
    timeout: float, line: Callable[[FakeBeepy], None], error: type[BeepyError]
) -> None:
    fake = FakeBeepy()
    line(fake)
    counts_requests(fake.client)
    with pytest.raises(error):
        fake.client.asks.wait_for_answer("a1", timeout=timeout)


def test_wait_calls_without_an_end_do_not_break_the_clock() -> None:
    fake = FakeBeepy()
    fake.no_answer()
    ask = fake.client.asks.create(**SHIP)
    for _ in range(1_200):
        assert fake.client.asks.wait(ask.id).status == "pending"
    assert fake.client.asks.wait_for_answer(ask).end == "open"


def test_the_first_ten_wait_calls_of_an_ask_take_no_time() -> None:
    fake = FakeBeepy()
    fake.no_answer()
    client = fake.client
    ask = client.asks.create(**SHIP)
    times = []
    for _ in range(13):
        client.asks.wait(ask.id)
        times.append(client._http.now())
    assert times == [0] * 10 + [60, 180, 420]
    for _ in range(3):
        client.asks.get(ask.id)
    assert client._http.now() == 420  # only a wait call is held open


def test_the_sleep_of_the_test_itself_is_real() -> None:
    real = (time.sleep, time.monotonic, asyncio.sleep)
    fake = FakeBeepy()
    fake.no_network()
    with pytest.raises(BeepyNetworkError):
        fake.client.key.get()
    assert (time.sleep, time.monotonic, asyncio.sleep) == real


def test_many_threads_share_a_fake() -> None:
    fake = FakeBeepy()
    for _ in range(25):
        fake.approve()
        fake.deny()
    start = threading.Barrier(50)

    def job(number: int) -> WaitResult:
        start.wait(5)
        result = fake.client.asks.create_and_wait(title=f"Ship {number}?", questions=QUESTIONS)
        fake.client.posts.create(title=f"Done {number}")
        return result

    with ThreadPoolExecutor(50) as pool:
        results = list(pool.map(job, range(50)))
    assert [result.ask.title for result in results] == [f"Ship {number}?" for number in range(50)]
    assert sum(result.approved() for result in results) == 25
    assert len({result.ask.id for result in results}) == 50
    assert (len(fake.sent_asks), len(fake.sent_posts), len(fake.sent)) == (50, 50, 100)


def test_one_thread_at_a_time_uses_the_fake() -> None:
    fake = FakeBeepy()
    with ThreadPoolExecutor(1) as pool:
        with fake._api.used():
            other = pool.submit(fake.approve)
            with pytest.raises(TimeoutError):
                other.result(0.05)
        other.result(5)
    assert fake.client.asks.create_and_wait(**SHIP).approved()


def test_the_blocking_client_works_in_a_thread_of_async_code() -> None:
    fake = FakeBeepy()
    fake.approve()
    result = asyncio.run(asyncio.to_thread(lambda: fake.client.asks.create_and_wait(**SHIP)))
    assert result.approved()


def test_many_async_calls_take_the_lines_in_their_order() -> None:
    fake = FakeBeepy()
    for number in range(100):
        fake.approve() if number % 3 else fake.deny()

    async def main() -> list[WaitResult]:
        asks = (fake.async_client.asks.create_and_wait(title=f"Ship {n}?", questions=QUESTIONS) for n in range(100))
        return await asyncio.gather(*asks)

    results = asyncio.run(main())
    assert [result.approved() for result in results] == [bool(number % 3) for number in range(100)]
    assert [ask["title"] for ask in fake.sent_asks] == [f"Ship {number}?" for number in range(100)]


def test_other_tasks_run_while_the_async_client_waits() -> None:
    fake = FakeBeepy()
    fake.no_answer()

    async def main() -> int:
        turns = 0

        async def other() -> None:
            nonlocal turns
            while True:
                turns += 1
                await asyncio.sleep(0)

        task = asyncio.create_task(other())
        await fake.async_client.asks.create_and_wait(**SHIP)
        task.cancel()
        return turns

    assert asyncio.run(main()) > 10


def test_an_async_call_can_be_cancelled() -> None:
    fake = FakeBeepy()

    async def forever() -> None:
        while True:
            await fake.async_client.runs.heartbeat("nightly")

    async def main() -> None:
        async with asyncio.timeout(0.05):
            await forever()

    with pytest.raises(TimeoutError):
        asyncio.run(main())
    assert fake.sent


def test_both_clients_share_the_script_what_was_sent_and_the_clock() -> None:
    fake = FakeBeepy()
    fake.approve()
    fake.deny()
    fake.no_network()
    first = fake.client.asks.create(**SHIP)

    async def main() -> WaitResult:
        async with fake.async_client as beepy:
            assert (await beepy.asks.get(first.id)).approved()
            return await beepy.asks.create_and_wait(title="Delete it?", questions=QUESTIONS)

    result = asyncio.run(main())
    assert (result.end, result.approved()) == ("answered", False)
    assert fake.client.asks.get(result.ask.id).title == "Delete it?"
    with pytest.raises(BeepyNetworkError):
        fake.client.posts.create(title="Deployed")
    assert [ask["title"] for ask in fake.sent_asks] == ["Ship v2.4.1?", "Delete it?"]
    assert fake.client._http.now() == fake.async_client._http.now() > 0


def test_two_fakes_know_nothing_of_each_other() -> None:
    one, other = FakeBeepy(), FakeBeepy()
    one.approve()
    ask = one.client.asks.create(**SHIP)
    assert (other.sent, len(one.sent)) == ([], 1)
    assert "base_url" in mistake_of(lambda: other.client.asks.get(ask.id))
    assert one.client.asks.get(ask.id).approved()


# The signed event


def test_a_signed_event_is_a_real_one() -> None:
    data = {"ask": {"id": "a1", "status": "answered", "answer": {"answers": {"confirm": {"options": ["approve"]}}}}}
    event = signed_event(SECRET, "ask.answered", data)
    assert isinstance(event, SignedEvent)
    assert abs(int(event.headers["webhook-timestamp"]) - time.time()) < 5
    read = Webhook(SECRET).verify(event.payload, event.headers)
    assert (read.id, read.type, read.data) == (event.headers["webhook-id"], "ask.answered", data)
    at = datetime.fromisoformat(json.loads(event.payload)["timestamp"])
    assert at.timestamp() == int(event.headers["webhook-timestamp"])
    assert read.ask is not None
    assert read.ask.approved()
    assert signed_event(SECRET, "ask.answered", data).headers["webhook-id"] != read.id


def test_the_check_refuses_a_signed_event_that_was_changed() -> None:
    event = signed_event(SECRET, "run.ended", {"run": {"id": "r1"}})
    late = Webhook(SECRET)
    late._now = lambda: time.time() + 301
    refused: dict[str, Callable[[], object]] = {
        "no_matching_signature": lambda: Webhook(OTHER_SECRET).verify(event.payload, event.headers),
        "timestamp_out_of_tolerance": lambda: late.verify(event.payload, event.headers),
    }
    for reason, call in refused.items():
        with pytest.raises(BeepyWebhookError, match=reason):
            call()
    with pytest.raises(BeepyWebhookError, match="no_matching_signature"):
        Webhook(SECRET).verify(event.payload.replace(b"r1", b"r2"), event.headers)


@pytest.mark.parametrize("secret", ["", "whsec_", "not base64", None])
def test_a_bad_secret_of_a_signed_event(secret: Any) -> None:
    with pytest.raises(BeepyWebhookError, match="bad_secret"):
        signed_event(secret, "ask.answered", {})


def test_data_that_is_no_json_is_a_config_error() -> None:
    with pytest.raises(BeepyConfigError, match="JSON"):
        signed_event(SECRET, "ask.answered", {"when": object()})
