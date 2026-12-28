# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Joystery Ltd
"""Tests your code that uses Beepy, with no network, no API key and no real wait.

    fake = FakeBeepy()
    fake.approve()
    deploy(fake.client)  # your code: it asks, waits, and gets the approval
    assert fake.sent_asks[0]["title"] == "Ship v2.4.1?"

`fake.client` is the normal client, with its own checks, retries and waits. Only the network and the clock behind it are
not real: a wait of ten minutes ends at once.

**The script.** `approve`, `deny`, `answer`, `expire` and `no_answer` each belong to one ask, in the order the asks are
sent. An ask that was sent before its line takes the next free one when it is first read. `fail` and `no_network` start
when every line above them is taken, and last until the end of the test: then only an ask that has its line can still be
read. Posts, runs and the cancelling of an ask need no line.

**Mistakes.** An ask nobody answers, an answer the ask does not have, a call the fake does not play: each is an
`AssertionError` whose text names the fix. Every later use of the fake raises it again, so code that catches every error
cannot hide it.

A line that no ask took is not reported. Look at `sent_asks` too, so that code which sends no ask fails the test.

**What it does not play.** The checks of the API (limits, permissions, channels, the fields of a request), lists, a
second call with the same `idempotency_key`, `collapse_key` or `run_key`, an ask that takes the place of another, and
the answer of a stand-in. For these use a test key with the real API, or a normal client with `base_url` at a server of
your own. Only an ask without a title or without questions is an error here too, a `BeepyApiError` with another code
than the real one, and so are `details` with a value of another type, a `BeepyDetailsError`.
"""

import asyncio
import base64
import copy
import json
import re
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, replace
from email.message import Message
from typing import Any
from urllib.parse import unquote, urlsplit

from beepyio._client import AsyncBeepy, Beepy
from beepyio._errors import BeepyNetworkError
from beepyio._http import Answer, json_bytes
from beepyio._models import AnswerValue, Ask, AskAnswer, PersonName, Post, Run, read
from beepyio._webhook import Webhook

__all__ = ["FakeBeepy", "SentRequest", "SignedEvent", "signed_event"]

_API_KEY = "bpy_test_fake"  # made up
_ADDRESS = "https://beepy.invalid"  # no name that ends in .invalid can ever exist

# Every object has the same times.
_CREATED = "2026-01-01T09:00:00Z"
_CHANGED = "2026-01-01T09:01:00Z"
_EXPIRES = "2026-01-01T10:00:00Z"

_RETRY_AFTER_S = 30  # of an ask that is still pending
_SHORT_WAITS = 10  # so many wait calls for an ask take no time
_SENDER = {"type": "api_key", "name": "Test"}

# What the API sends back of a request.
_OF_POST = ("channel_id", "title", "text", "priority", "url", "links", "event", "tags", "tone", "collapse_key")
_OF_ASK = (
    "channel_id",
    "kind",
    "title",
    "text",
    "details",
    "questions",
    "ref",
    "metadata",
    "tags",
    "tone",
    "callback_endpoint_id",
)
_OF_RUN = ("channel_id", "run_key", "title", "step_count", "step_label")
_OF_UPDATE = ("step_index", "step_count", "step_label", "progress")


@dataclass(frozen=True, kw_only=True)
class SentRequest:
    """A request that a call has sent."""

    method: str
    """Such as `POST`."""
    path: str
    """From `/v1/`, percent-encoded as it was sent."""
    json: Any = None
    """The body, or None when there was none."""
    idempotency_key: str | None = None


@dataclass(frozen=True, kw_only=True)
class SignedEvent:
    """A webhook event as it reaches your endpoint: what `Webhook.verify` takes."""

    payload: bytes
    """The raw body."""
    headers: dict[str, str]
    """`webhook-id`, `webhook-timestamp` and `webhook-signature`."""


@dataclass(frozen=True)
class _Line:
    """What the person does with one ask."""

    name: str  # as it stands in the test, for the text of a mistake
    status: str
    answers: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class _Failure:
    """What every request gets once it has begun."""

    name: str
    status: int = 0
    """0 when there is no network."""
    code: str = ""

    def answer(self) -> Answer:
        """The error of the API, or a `BeepyNetworkError`."""
        if not self.status:
            raise BeepyNetworkError(_ADDRESS, "the test asked for no network")
        return _json(self.status, {"title": "The test asked for this error.", "status": self.status, "code": self.code})


@dataclass
class _SentAsk:
    """An ask as it was sent, and its line of the script when it has one."""

    ask: Ask
    line: _Line | None


@dataclass
class _Waits:
    """The wait calls for one ask."""

    count: int = 0
    next_s: float = 2.0 * _RETRY_AFTER_S
    """How long the next one takes, once they take time."""


class _Api:
    """The API and the clock behind a fake. It opens no connection."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._mistake: str | None = None  # the first one
        self._now = 0.0
        self._lines: deque[_Line] = deque()  # those no ask has taken yet
        self._failure: _Failure | None = None
        self._sent: dict[int, tuple[Mapping[str, str], SentRequest]] = {}
        self._last_id = 0
        self._posts: dict[str, Post] = {}
        self._asks: dict[str, _SentAsk] = {}
        self._waits: dict[str, _Waits] = {}
        self._runs: dict[str, Run] = {}

    def connect(self, client: Beepy | AsyncBeepy, sleep: Callable[[float], Any]) -> None:
        """Puts this in the place of the network and the clock of a client."""
        http = client._http

        async def send(
            method: str,
            url: str,
            headers: Mapping[str, str],
            body: bytes | None,
            limit: float,  # noqa: ARG001  an answer takes no time
        ) -> Answer:
            await http.pause(0)  # in async code other tasks run during a request
            return self._answer_to(method, url.removeprefix(_ADDRESS), headers, body)

        http.send = send  # type: ignore[method-assign]
        http.sleep = sleep
        http.now = lambda: self._now

    def sleep(self, wait: float) -> None:
        """Moves the clock and returns at once."""
        with self._lock:
            self._now += wait

    async def async_sleep(self, wait: float) -> None:
        """The same, and other tasks run."""
        self.sleep(wait)
        await asyncio.sleep(0)

    @contextmanager
    def used(self) -> Iterator[None]:
        """Every use of the fake goes through here: one at a time, and none after a mistake."""
        with self._lock:
            if self._mistake is not None:
                raise AssertionError(self._mistake)
            yield

    def _wrong(self, text: str) -> AssertionError:
        self._mistake = text
        return AssertionError(text)

    def add_line(self, name: str, status: str, answers: object) -> None:
        """Adds an ask line to the script."""
        with self.used():
            self._must_be_above_failure(name)
            if not isinstance(answers, Mapping) or not all(
                isinstance(text, str) for pair in answers.items() for text in pair
            ):
                raise self._wrong(
                    f"{name} takes a mapping: the key of each question, and the key of one of its options or a text, "
                    'such as {"confirm": "approve"}.'
                )
            self._lines.append(_Line(name, status, dict(answers)))

    def fail(self, status: object, code: object) -> None:
        """Adds the failure line with an error of the API."""
        with self.used():
            self._must_be_above_failure("fail(...)")
            if type(status) is not int or not 400 <= status <= 599:
                raise self._wrong(f"fail(...) takes the status of an error, from 400 to 599, not {status!r}.")
            if not isinstance(code, str) or not code.strip():
                raise self._wrong(
                    'fail(...) takes the code that your code looks for, such as "limit_exceeded". It is empty.'
                )
            self._failure = _Failure("fail(...)", status, code)

    def no_network(self) -> None:
        """Adds the failure line without an answer."""
        with self.used():
            self._must_be_above_failure("no_network()")
            self._failure = _Failure("no_network()")

    def _must_be_above_failure(self, name: str) -> None:
        if self._failure is not None:
            raise self._wrong(
                f"{name} stands below {self._failure.name}, which lasts until the end of the test. Put it above."
            )

    def sent(self) -> list[SentRequest]:
        """What was sent, as a copy."""
        with self.used():
            return copy.deepcopy([request for _, request in self._sent.values()])

    def sent_to(self, path: str) -> list[dict[str, Any]]:
        """The bodies of what was sent to make something."""
        return [s.json for s in self.sent() if (s.method, s.path) == ("POST", path) and isinstance(s.json, dict)]

    def _answer_to(self, method: str, path: str, headers: Mapping[str, str], body: bytes | None) -> Answer:
        with self.used():
            sent = None if body is None else json.loads(body)
            if method != "GET":
                # Every try of a call comes with the same `headers` object. It is kept, so no other one gets its id.
                request = SentRequest(
                    method=method, path=path, json=sent, idempotency_key=headers.get("Idempotency-Key")
                )
                self._sent.setdefault(id(headers), (headers, request))
            # An ID or a run key may hold any character, so each part is decoded by itself. A query has no meaning here.
            kind, *rest = [""] if "?" in path else [unquote(part) for part in path.removeprefix("/v1/").split("/")]
            fields = sent if isinstance(sent, dict) else {}
            is_ask_read = method == "GET" and kind == "asks" and rest[1:] in ([], ["wait"])
            ask = self._asks.get(rest[0]) if is_ask_read and rest else None
            if is_ask_read and rest[1:]:
                self._hold(rest[0])
            if self._failure is not None and not self._lines and (ask is None or ask.line is None):
                return self._failure.answer()
            answer = None
            if ask is not None:
                answer = _json(200, self._state_of(ask))
            elif kind == "posts":
                answer = self._about_posts(method, rest, fields)
            elif kind == "asks":
                answer = self._about_asks(method, rest, fields)
            elif kind == "runs":
                answer = self._about_runs(method, rest, fields)
            if answer is None:
                raise self._wrong(
                    f"The fake has no answer for {method} {path}. It plays the posts, asks and runs that this test "
                    "makes with it, and no lists. For anything else give your code a normal client with base_url at a "
                    "server of your own."
                )
            return answer

    def _hold(self, ask_id: str) -> None:
        """Lets the time of a wait call pass, which the API holds open. The first ones for an ask take none.

        Then each takes twice as long as the one before, so a wait of any length ends after a few of them.
        """
        waits = self._waits.setdefault(ask_id, _Waits())
        waits.count += 1
        if waits.count > _SHORT_WAITS:
            self._now += waits.next_s
            waits.next_s *= 2

    def _new_ids(self) -> dict[str, str]:
        """The ID of a new object, and that of the post which shows it."""
        self._last_id += 1
        return {
            "id": f"00000000-0000-7000-8000-{self._last_id:012d}",
            "post_id": f"00000000-0000-7000-9000-{self._last_id:012d}",
        }

    def _about_posts(self, method: str, rest: list[str], sent: dict[str, Any]) -> Answer | None:
        match method, rest:
            case "POST", []:
                fields = {"priority": "normal", "tone": "neutral"} | _kept(_OF_POST, sent)
                made = {"id": self._new_ids()["id"], "sender": _SENDER, "revision": 1, "status": "open"}
                times = {"expires_at": _EXPIRES, "created_at": _CREATED, "updated_at": _CREATED}
                post = read(Post, fields | made | times, strict=False)
                post = replace(
                    post,
                    links=[replace(link, host=_host_of(link.url), kind=link.kind or "link") for link in post.links],
                )
                self._posts[post.id] = post
                return _json(201, _fields(post) | {"outcome": "created", "ignored_tags": []})
            case "GET", [post_id] if post_id in self._posts:
                return _json(200, self._posts[post_id])
            case "POST", [post_id, "resolve"] if post_id:
                known = self._posts.get(post_id) or read(Post, {"id": post_id})  # it may be of the user's own data
                resolved = replace(known, status="resolved", resolved_at=_CHANGED, updated_at=_CHANGED)
                if post_id in self._posts:
                    self._posts[post_id] = resolved
                return _json(200, resolved)
            case "DELETE", [post_id] if post_id:
                return _nothing(204)
        return None

    def _about_asks(self, method: str, rest: list[str], sent: dict[str, Any]) -> Answer | None:
        match method, rest:
            case "POST", []:
                fields = {"kind": "other", "tone": "neutral"} | _kept(_OF_ASK, sent)
                made = {"status": "pending", "expires_at": _EXPIRES, "created_at": _CREATED}
                ask = read(Ask, fields | self._new_ids() | made, strict=False)
                self._asks[ask.id] = _SentAsk(ask, self._next_line())
                return _json(201, ask)
            case "DELETE", [ask_id] if ask_id:
                known = self._asks.setdefault(ask_id, _SentAsk(read(Ask, {"id": ask_id}), None))
                known.ask = replace(known.ask, status="cancelled", cancelled_at=_CHANGED, cancelled_by="sender")
                return _json(200, known.ask)
        return None

    def _next_line(self) -> _Line | None:
        return self._lines.popleft() if self._lines else None

    def _state_of(self, sent: _SentAsk) -> Ask:
        """An ask as it stands after its line of the script."""
        if sent.ask.status == "cancelled":
            return sent.ask
        sent.line = sent.line or self._next_line()
        if sent.line is None:
            raise self._wrong(
                f'Nobody was told how to answer the ask "{sent.ask.title}". Call approve(), deny(), answer(...), '
                "expire() or no_answer() on the fake before your code sends the ask."
            )
        if sent.line.status == "pending":
            return replace(sent.ask, retry_after_s=_RETRY_AFTER_S)
        if sent.line.status == "expired":
            return replace(sent.ask, status="expired")
        answer = AskAnswer(
            answers=self._answers_of(sent.ask, sent.line),
            answered_by=PersonName(first_name="Test", last_name="Person"),
            answered_at=_CHANGED,
            answered_as="recipient",
            source="app",
        )
        return replace(sent.ask, status="answered", answer=answer)

    def _answers_of(self, ask: Ask, line: _Line) -> dict[str, AnswerValue]:
        """The answers of a line as the API writes them. They must fit the ask: each of its questions and no other."""
        keys = [question.key for question in ask.questions]
        for key in line.answers:
            if key not in keys:
                raise self._wrong(
                    f'{line.name} answers the question "{key}", but the ask "{ask.title}" has: {_list(keys)}. '
                    "Use answer(...) with each of its questions and no other."
                )
        answers = {}
        for question in ask.questions:
            given = line.answers.get(question.key)
            options = [option.key for option in question.options or []]
            if given is None:
                raise self._wrong(
                    f'{line.name} leaves out the question "{question.key}" of the ask "{ask.title}", which has: '
                    f"{_list(keys)}. Use answer(...) with each of its questions and no other."
                )
            if given in options:
                answers[question.key] = AnswerValue(options=[given])
            elif question.allow_text:
                answers[question.key] = AnswerValue(text=given)
            else:
                raise self._wrong(
                    f'{line.name} picks "{given}", but the question "{question.key}" of the ask "{ask.title}" has: '
                    f"{_list(options)}. Use answer(...) with one of these."
                )
        return answers

    def _about_runs(self, method: str, rest: list[str], sent: dict[str, Any]) -> Answer | None:
        run = self._run(rest[0]) if rest else None
        match method, rest:
            case "POST", []:
                made = {"status": "running", "seq": 1, "started_at": _CREATED}
                started = read(Run, _kept(_OF_RUN, sent) | self._new_ids() | made, strict=False)
                self._runs[started.id] = started
                return _json(201, started)
            case "GET", [_] if run is not None:
                return _json(200, run)
            case "PATCH", [name] if name:
                if run is not None:
                    self._runs[run.id] = _reported(run, _kept(_OF_UPDATE, sent))
                return _nothing(202)
            case "POST", [name, "end"] if name:
                end = {
                    "status": sent.get("result") or "succeeded",
                    "result_text": sent.get("text"),
                    "ended_at": _CHANGED,
                }
                if run is not None:
                    ended = self._runs[run.id] = _reported(run, end)
                else:  # it may be of the user's own data
                    is_id = re.fullmatch("[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", name, re.IGNORECASE)
                    named = {"id": name} if is_id else {"id": self._new_ids()["id"], "run_key": name}
                    ended = _reported(read(Run, named), end)
                return _json(200, ended)
        return None

    def _run(self, name: str) -> Run | None:
        """The run with this ID, or the newest one with this run key."""
        with_key = [run for run in self._runs.values() if run.run_key == name]
        return self._runs.get(name) or (with_key[-1] if with_key else None)


class FakeBeepy:
    """A Beepy for one test. Say what the person answers, give your code `client`, and look at what was sent.

    Threads may share it. Make a new one for every test.
    """

    def __init__(self) -> None:
        """Makes a fake with an empty script. It reads nothing from the environment."""
        self._api = _Api()
        self._client = Beepy(_API_KEY, base_url=_ADDRESS)
        self._async_client = AsyncBeepy(_API_KEY, base_url=_ADDRESS)
        self._api.connect(self._client, self._api.sleep)
        self._api.connect(self._async_client, self._api.async_sleep)

    @property
    def client(self) -> Beepy:
        """The client for your code. It can reach only this fake."""
        with self._api.used():
            return self._client

    @property
    def async_client(self) -> AsyncBeepy:
        """The same for code that takes an `AsyncBeepy`. Both have one script and one list of what was sent."""
        with self._api.used():
            return self._async_client

    def approve(self) -> None:
        """The person approves the next ask: the answer to its question `confirm` is the option `approve`.

        For an ask with other keys use `answer`.
        """
        self._api.add_line("approve()", "answered", {"confirm": "approve"})

    def deny(self) -> None:
        """The person denies the next ask: the answer to its question `confirm` is the option `deny`.

        For an ask with other keys use `answer`.
        """
        self._api.add_line("deny()", "answered", {"confirm": "deny"})

    def answer(self, answers: Mapping[str, str]) -> None:
        """The person answers the next ask, such as `{"ship": "go", "note": "After lunch"}`.

        `answers` has each question of the ask by its key. The value is the key of one of its options, or any text when
        the question has `allow_text`.
        """
        self._api.add_line("answer(...)", "answered", answers)

    def expire(self) -> None:
        """Nobody answers the next ask, and it expires."""
        self._api.add_line("expire()", "expired", {})

    def no_answer(self) -> None:
        """Nobody has answered the next ask when the wait of your code ends. It stays open."""
        self._api.add_line("no_answer()", "pending", {})

    def fail(self, status: int, code: str) -> None:
        """From here on the API answers with an error, such as `fail(429, "limit_exceeded")`, until the test ends.

        `status` is from 400 to 599. The client tries again where it would do so with the real API.
        """
        self._api.fail(status, code)

    def no_network(self) -> None:
        """From here on there is no network, until the test ends: calls raise a `BeepyNetworkError`."""
        self._api.no_network()

    @property
    def sent(self) -> list[SentRequest]:
        """Every request that is not a `GET`, in order. A call is there once, however many tries it took."""
        return self._api.sent()

    @property
    def sent_posts(self) -> list[dict[str, Any]]:
        """The posts that were sent, in order, each with the fields your code gave."""
        return self._api.sent_to("/v1/posts")

    @property
    def sent_asks(self) -> list[dict[str, Any]]:
        """The asks that were sent, in order, each with the fields your code gave."""
        return self._api.sent_to("/v1/asks")


def signed_event(secret: str, type: str, data: Mapping[str, Any]) -> SignedEvent:  # noqa: A002  the API's name
    """A webhook event with a real signature and the time of now, for the test of your endpoint.

    `secret` is the signing secret that your endpoint uses in the test: make one up, `whsec_` and base64. `type` is such
    as `ask.answered`, and `data` what the event is about, such as `{"ask": {"id": "a1", "status": "answered"}}`. Each
    event has a `webhook-id` of its own; send the same one twice to see that your endpoint skips the second.
    """
    webhook = Webhook(secret)
    event_id, now = f"msg_{uuid.uuid4().hex}", int(time.time())
    timestamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))
    payload = json_bytes({"type": type, "timestamp": timestamp, "data": data})
    signature = base64.b64encode(webhook._signature(f"{event_id}.{now}.", payload)).decode()
    headers = {"webhook-id": event_id, "webhook-timestamp": str(now), "webhook-signature": f"v1,{signature}"}
    return SignedEvent(payload=payload, headers=headers)


def _kept(names: tuple[str, ...], sent: dict[str, Any]) -> dict[str, Any]:
    return {name: sent[name] for name in names if sent.get(name) is not None}


def _reported(run: Run, news: dict[str, Any]) -> Run:
    """A run after an update. A value of a wrong type, which the API would refuse, reads as none."""
    return read(Run, _fields(run) | news | {"seq": run.seq + 1, "last_update_at": _CHANGED}, strict=False)


def _host_of(url: str) -> str:
    try:
        return urlsplit(url).hostname or ""
    except ValueError:
        return ""


def _list(keys: list[str]) -> str:
    return ", ".join(keys) or "none"


def _fields(thing: Post | Ask | Run) -> dict[str, Any]:
    """The fields that are the API's."""
    return {name: value for name, value in asdict(thing).items() if name not in ("extra", "replayed")}


def _json(status: int, body: Post | Ask | Run | dict[str, Any]) -> Answer:
    headers = Message()
    headers["Content-Type"] = "application/json"
    return Answer(status, headers, json_bytes(body if isinstance(body, dict) else _fields(body)))


def _nothing(status: int) -> Answer:
    return Answer(status, Message(), b"")
