# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Joystery Ltd
"""The calls of the API, by what they are about."""

import dataclasses
import json
import re
import uuid
from collections.abc import Mapping, Sequence
from typing import Any, TypeVar
from urllib.parse import quote

from beepyio._details import are_shown, check_lines
from beepyio._errors import BeepyApiError, BeepyConfigError, BeepyDetailsError, BeepyError
from beepyio._http import (
    Answer,
    Http,
    header_text,
    is_replayed,
    json_bytes,
    object_of,
    page_of,
    seconds,
    unreadable,
    whole_number,
)
from beepyio._models import Ask, Channel, KeyInfo, Page, Post, PostWriteResult, Run, WaitResult, read
from beepyio._signals import from_signal_handler
from beepyio._wait import LAST_READ_S, WAIT_CALL_S, until_answered

W = TypeVar("W", bound=Ask | Post | Run)

_TAKE_BACK_S = 10.0

# What the API may take out of a title: control characters, marks of the writing direction, and spaces.
_NOT_COMPARED = re.compile(r"[\x00-\x20\x7f-\xa0\u2000-\u200f\u2028-\u202f\u205f-\u206f\u3000\ufeff]+")


def _segment(name: str, value: object) -> str:
    """An ID or a run key as one part of a path."""
    if not isinstance(value, str) or not value:
        raise BeepyConfigError(f"{name} must be a text that is not empty")
    if value in (".", ".."):
        raise BeepyConfigError(f"{name} must not be . or .., which a server may read as another path")
    try:
        return quote(value, safe="")
    except UnicodeEncodeError:
        raise BeepyConfigError(f"{name} is not valid Unicode text") from None


def _given(**fields: object) -> dict[str, object]:
    """Only what the caller gave: the API has its own defaults for the rest."""
    return {name: value for name, value in fields.items() if value is not None}


def _key_of_write(idempotency_key: str | None) -> str:
    """The caller's key as it is, or a new random one. It stays the same on every try of the call."""
    return str(uuid.uuid4()) if idempotency_key is None else header_text("idempotency_key", idempotency_key)


def _written(model: type[W], answer: Answer, **ours: bool) -> W:
    """What a write made or changed. An answer without an ID is a gateway's: nothing says that the write worked."""
    written = object_of(model, answer, **ours)
    if not written.id:
        raise unreadable(answer)
    return written


def _same_ask(ask_id: str, answer: Answer) -> Ask:
    """The ask a call was about. An answer about another one must never pass for its approval."""
    ask = object_of(Ask, answer)
    if ask.id.lower() != ask_id.lower():
        raise unreadable(answer)
    return ask


def _nothing(_: Answer) -> None:
    """The result of a call that returns nothing."""


def _what_it_asks(ask: Ask) -> tuple[str, list[tuple[str, list[str]]]]:
    """The title of an ask, and the keys of its questions and their options, in their order."""
    keys = [(question.key, [option.key for option in question.options or []]) for question in ask.questions]
    return _NOT_COMPARED.sub("", ask.title), keys


async def _new_ask(http: Http, fields: dict[str, object], idempotency_key: str | None) -> Ask:
    """Sends an ask. An answer about another one, or about something else, must never pass for its approval."""
    key = _key_of_write(idempotency_key)
    # Read back from JSON before the call: the caller may change the questions while it goes on.
    compared = json.loads(json_bytes({name: fields.get(name) for name in ("title", "questions", "details")}))
    sent, details = _what_it_asks(read(Ask, compared, strict=False)), compared["details"]
    check_lines(details)
    answer = await http.call("POST", "/v1/asks", body=fields, idempotency_key=key)
    ask = _written(Ask, answer, replayed=is_replayed(answer, idempotency_key))
    came_back = _what_it_asks(ask)
    if came_back != sent or not all(came_back):
        raise unreadable(answer)
    # Compared as it came: in an object, a broken character has become the sign for one.
    if details is not None and (ask.details is None or not are_shown(details, json.loads(answer.body)["details"])):
        request_id, cancelled = answer.headers.get("X-Request-Id"), await _taken_back(http, ask)
        raise BeepyDetailsError(answer.status, "details_not_shown", request_id, cancelled)
    return ask


async def _taken_back(http: Http, ask: Ask) -> Ask:
    """Cancels an ask to which nobody may say yes, and gives it as it is then. That the cancel failed is no error."""
    if ask.status != "pending":
        return ask
    try:
        path = f"/v1/asks/{_segment('ask_id', ask.id)}"
        return _same_ask(ask.id, await http.call("DELETE", path, within=_TAKE_BACK_S))
    except BeepyError as error:
        if from_signal_handler(error) is not None:
            raise
        problem = error.problem if isinstance(error, BeepyApiError) and error.status == 409 else None
    ended = problem and problem.ask  # it was too late: somebody answered, or the ask expired
    return ended if ended and ended.status and ended.id.lower() == ask.id.lower() else ask


async def _wait_call(http: Http, ask_id: str, limit: float) -> Ask:
    path = f"/v1/asks/{_segment('ask_id', ask_id)}/wait"
    answer = await http.call("GET", path, only_once=True, timeout=limit)
    ask = _same_ask(ask_id, answer)
    named = whole_number(answer.headers.get("Retry-After"))
    return dataclasses.replace(ask, retry_after_s=named) if ask.retry_after_s is None and named else ask


async def _last_read(http: Http, ask_id: str) -> Ask:
    """One short try, so that a wait ends soon after its limit, also when the API is silent."""
    path = f"/v1/asks/{_segment('ask_id', ask_id)}"
    return _same_ask(ask_id, await http.call("GET", path, only_once=True, timeout=min(LAST_READ_S, http.timeout)))


async def _end_of(http: Http, ask: Ask | str, limit: float) -> WaitResult:
    """How an ask ends, or that it is still open after `limit` seconds."""
    if isinstance(ask, Ask) and ask.status != "pending":
        return WaitResult(ask=ask, end=ask.status)
    ask_id = ask.id if isinstance(ask, Ask) else ask
    return await until_answered(
        timeout=limit,
        wait=lambda call_limit: _wait_call(http, ask_id, call_limit),
        get=lambda: _last_read(http, ask_id),
        sleep=http.pause,
        now=http.now,
    )


async def _new_ask_and_its_end(
    http: Http, fields: dict[str, object], idempotency_key: str | None, limit: float
) -> WaitResult:
    ask = await _new_ask(http, fields, idempotency_key)
    return dataclasses.replace(await _end_of(http, ask, limit), replayed=ask.replayed)


class Key:
    """The API key of this client."""

    def __init__(self, http: Http) -> None:
        self._http = http

    def get(self) -> KeyInfo:
        """What this key is, what it may do, and how much of its limits is used."""
        return self._http.run(self._http.call("GET", "/v1/key"), lambda answer: object_of(KeyInfo, answer))

    def revoke(self) -> None:
        """Revokes this key for good. Every later call with it fails."""
        call = self._http.call("POST", "/v1/key/revoke", returns_nothing=204, key_gone_is_done=True)
        return self._http.run(call, _nothing)


class Posts:
    """Posts: messages to a channel."""

    def __init__(self, http: Http) -> None:
        self._http = http

    def create(
        self,
        *,
        title: str,
        text: str | None = None,
        channel_id: str | None = None,
        priority: str | None = None,
        url: str | None = None,
        links: Sequence[Mapping[str, Any]] | None = None,
        event: str | None = None,
        tags: Sequence[str] | None = None,
        tone: str | None = None,
        collapse_key: str | None = None,
        expires_in: int | None = None,
        body: str | Mapping[str, Any] | Sequence[Any] | None = None,
        body_type: str | None = None,
        language: str | None = None,
        idempotency_key: str | None = None,
    ) -> PostWriteResult:
        """Sends a post. With the `collapse_key` of an open post it updates that post instead.

        `channel_id` may be left out when the key has a default channel or only one channel. `priority` is `low`,
        `normal` or `urgent`: how loud the post is. `tone` is what it means, and never changes the delivery. `links`
        are mappings with `url` and, if you like, `label`. `body` is data shown with the post: a text, or anything that
        can be written as JSON. `expires_in` is for how many seconds the push may still be delivered.
        """
        fields = _given(
            title=title,
            text=text,
            channel_id=channel_id,
            priority=priority,
            url=url,
            links=links,
            event=event,
            tags=tags,
            tone=tone,
            collapse_key=collapse_key,
            expires_in=expires_in,
            body=body,
            body_type=body_type,
            language=language,
        )
        call = self._http.call("POST", "/v1/posts", body=fields, idempotency_key=_key_of_write(idempotency_key))
        return self._http.run(
            call, lambda answer: _written(PostWriteResult, answer, replayed=is_replayed(answer, idempotency_key))
        )

    def get(self, post_id: str) -> Post:
        """One post."""
        call = self._http.call("GET", f"/v1/posts/{_segment('post_id', post_id)}")
        return self._http.run(call, lambda answer: object_of(Post, answer))

    def list(
        self,
        *,
        channel_id: str | None = None,
        status: str | None = None,
        sender: str | None = None,
        collapse_key: str | None = None,
        tag: Sequence[str] | None = None,
        tone: str | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> Page[Post]:
        """One page of posts. Give the page's `next_cursor` as `cursor` for the next one."""
        query = _given(
            channel_id=channel_id,
            status=status,
            sender=sender,
            collapse_key=collapse_key,
            tag=tag,
            tone=tone,
            limit=limit,
            cursor=cursor,
        )
        return self._http.run(self._http.call("GET", "/v1/posts", query=query), lambda answer: page_of(Post, answer))

    def resolve(self, post_id: str) -> Post:
        """Closes a post as handled. An ask on it that is still pending is cancelled."""
        call = self._http.call("POST", f"/v1/posts/{_segment('post_id', post_id)}/resolve")
        return self._http.run(call, lambda answer: _written(Post, answer))

    def retract(self, post_id: str) -> None:
        """Takes a post back: it leaves every list. An ask on it that is still pending is cancelled."""
        call = self._http.call("DELETE", f"/v1/posts/{_segment('post_id', post_id)}", returns_nothing=204)
        return self._http.run(call, _nothing)


class Asks:
    """Asks: questions that wait for an answer."""

    def __init__(self, http: Http) -> None:
        self._http = http

    def create(
        self,
        *,
        title: str,
        questions: Sequence[Mapping[str, Any]],
        text: str | None = None,
        details: Mapping[str, Any] | None = None,
        channel_id: str | None = None,
        priority: str | None = None,
        kind: str | None = None,
        expires_in: int | None = None,
        ref: str | None = None,
        metadata: Mapping[str, Any] | None = None,
        callback_endpoint_id: str | None = None,
        test_outcome: Mapping[str, Any] | None = None,
        url: str | None = None,
        event: str | None = None,
        tags: Sequence[str] | None = None,
        tone: str | None = None,
        body: str | Mapping[str, Any] | Sequence[Any] | None = None,
        body_type: str | None = None,
        language: str | None = None,
        idempotency_key: str | None = None,
    ) -> Ask:
        """Sends an ask and returns at once. `wait_for_answer` waits for its answer.

        Each of the `questions` is a mapping with a `key` and either `options`, each with a `key` and a `label`, or
        `allow_text`. `expires_in` is for how many seconds it can be answered. `ref` and `metadata` are yours: they come
        back unchanged. `test_outcome` is the answer that a test key gets. When another ask comes back than the one that
        was sent, that is a `BeepyApiError`.

        `details` show exactly what a yes starts: a mapping with `runs` and, if you like, `runs_kind`, `about`, `where`,
        `changes`, `checks`, `permanent`, `tied`, `hidden_parts` and `replaces`. Then ask `approved_for` and not only
        `approved`. They take the place of `text`. When the ask does not show exactly what was sent, it is cancelled,
        and that is a `BeepyDetailsError`.
        """
        fields = _given(
            title=title,
            questions=questions,
            text=text,
            details=details,
            channel_id=channel_id,
            priority=priority,
            kind=kind,
            expires_in=expires_in,
            ref=ref,
            metadata=metadata,
            callback_endpoint_id=callback_endpoint_id,
            test_outcome=test_outcome,
            url=url,
            event=event,
            tags=tags,
            tone=tone,
            body=body,
            body_type=body_type,
            language=language,
        )
        return self._http.run(_new_ask(self._http, fields, idempotency_key))

    def get(self, ask_id: str) -> Ask:
        """One ask, with its answer when there is one."""
        call = self._http.call("GET", f"/v1/asks/{_segment('ask_id', ask_id)}")
        return self._http.run(call, lambda answer: _same_ask(ask_id, answer))

    def list(
        self,
        *,
        ref: str | None = None,
        status: str | None = None,
        channel_id: str | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> Page[Ask]:
        """One page of asks. Give the page's `next_cursor` as `cursor` for the next one."""
        query = _given(ref=ref, status=status, channel_id=channel_id, limit=limit, cursor=cursor)
        return self._http.run(self._http.call("GET", "/v1/asks", query=query), lambda answer: page_of(Ask, answer))

    def cancel(self, ask_id: str) -> Ask:
        """Cancels an ask that nobody has answered yet. Only the key that sent it can do this."""
        call = self._http.call("DELETE", f"/v1/asks/{_segment('ask_id', ask_id)}")
        return self._http.run(call, lambda answer: _same_ask(ask_id, answer))

    def wait(self, ask_id: str) -> Ask:
        """One wait call: the API holds it for some seconds and answers early when the ask is answered.

        An ask that is still pending says in `retry_after_s` when to call again. `wait_for_answer` does all of this.
        """
        return self._http.run(_wait_call(self._http, ask_id, WAIT_CALL_S))

    def wait_for_answer(self, ask: Ask | str, timeout: float = 600.0) -> WaitResult:
        """Waits until an ask is answered, expires or is cancelled, for about `timeout` seconds at most.

        `ask` is an ask or its ID. When the time runs out, the ask is read once more, which takes 10 seconds at most. If
        it is still pending, `end` of the result is `open` and the ask goes on.
        """
        return self._http.run(_end_of(self._http, ask, seconds("timeout", timeout)))

    def create_and_wait(
        self,
        *,
        title: str,
        questions: Sequence[Mapping[str, Any]],
        text: str | None = None,
        details: Mapping[str, Any] | None = None,
        channel_id: str | None = None,
        priority: str | None = None,
        kind: str | None = None,
        expires_in: int | None = None,
        ref: str | None = None,
        metadata: Mapping[str, Any] | None = None,
        callback_endpoint_id: str | None = None,
        test_outcome: Mapping[str, Any] | None = None,
        url: str | None = None,
        event: str | None = None,
        tags: Sequence[str] | None = None,
        tone: str | None = None,
        body: str | Mapping[str, Any] | Sequence[Any] | None = None,
        body_type: str | None = None,
        language: str | None = None,
        idempotency_key: str | None = None,
        timeout: float = 600.0,
    ) -> WaitResult:
        """Sends an ask and waits for its answer, as `create` and then `wait_for_answer`.

        The arguments are those of the two. When the time runs out first, `end` of the result is `open` and the ask goes
        on. An error may come after the ask was sent: then it may still be open, and people can answer it. To keep its
        ID for that case, call `create` and then `wait_for_answer`. An `idempotency_key` that was used before gives the
        earlier ask and its answer, with `replayed` true: use a new one for every decision.
        """
        limit = seconds("timeout", timeout)  # before the ask is sent
        fields = _given(
            title=title,
            questions=questions,
            text=text,
            details=details,
            channel_id=channel_id,
            priority=priority,
            kind=kind,
            expires_in=expires_in,
            ref=ref,
            metadata=metadata,
            callback_endpoint_id=callback_endpoint_id,
            test_outcome=test_outcome,
            url=url,
            event=event,
            tags=tags,
            tone=tone,
            body=body,
            body_type=body_type,
            language=language,
        )
        return self._http.run(_new_ask_and_its_end(self._http, fields, idempotency_key, limit))


class Runs:
    """Runs: jobs that report their progress.

    `run` is the ID of a run or its `run_key`. A key for several channels cannot use the `run_key`: take the ID that
    `start` returned.
    """

    def __init__(self, http: Http) -> None:
        self._http = http

    def start(
        self,
        *,
        run_key: str,
        title: str,
        channel_id: str | None = None,
        text: str | None = None,
        url: str | None = None,
        priority: str | None = None,
        step_count: int | None = None,
        step_label: str | None = None,
        idempotency_key: str | None = None,
    ) -> Run:
        """Starts a run. When a run with this `run_key` is still going, it returns that one, with `replayed` true.

        `run_key` is your own ID of the run, such as `backup:2026-12-22`, and must not look like a UUID.
        """
        fields = _given(
            run_key=run_key,
            title=title,
            channel_id=channel_id,
            text=text,
            url=url,
            priority=priority,
            step_count=step_count,
            step_label=step_label,
        )
        call = self._http.call("POST", "/v1/runs", body=fields, idempotency_key=_key_of_write(idempotency_key))
        return self._http.run(
            call,
            lambda answer: _written(Run, answer, replayed=is_replayed(answer, idempotency_key) or answer.status == 200),
        )

    def get(self, run: str) -> Run:
        """One run."""
        call = self._http.call("GET", f"/v1/runs/{_segment('run', run)}")
        return self._http.run(call, lambda answer: object_of(Run, answer))

    def update(
        self,
        run: str,
        *,
        step_index: int | None = None,
        step_count: int | None = None,
        step_label: str | None = None,
        text: str | None = None,
        progress: int | None = None,
    ) -> None:
        """Reports how far a run is: by its steps, or by `progress` from 0 to 100."""
        fields = _given(
            step_index=step_index,
            step_count=step_count,
            step_label=step_label,
            text=text,
            progress=progress,
        )
        call = self._http.call("PATCH", f"/v1/runs/{_segment('run', run)}", body=fields, returns_nothing=202)
        return self._http.run(call, _nothing)

    def heartbeat(self, run: str) -> None:
        """Says that a run is still going, so that it does not become `stale`."""
        call = self._http.call("PATCH", f"/v1/runs/{_segment('run', run)}", body={}, returns_nothing=202)
        return self._http.run(call, _nothing)

    def end(
        self,
        run: str,
        *,
        result: str,
        text: str | None = None,
        url: str | None = None,
        body: str | Mapping[str, Any] | Sequence[Any] | None = None,
        body_type: str | None = None,
        language: str | None = None,
        idempotency_key: str | None = None,
    ) -> Run:
        """Ends a run. `result` is `succeeded`, `failed` or `cancelled`."""
        fields = _given(result=result, text=text, url=url, body=body, body_type=body_type, language=language)
        path = f"/v1/runs/{_segment('run', run)}/end"
        call = self._http.call("POST", path, body=fields, idempotency_key=_key_of_write(idempotency_key))
        return self._http.run(call, lambda answer: _written(Run, answer, replayed=is_replayed(answer, idempotency_key)))


class Channels:
    """The channels this key reaches."""

    def __init__(self, http: Http) -> None:
        self._http = http

    def list(
        self,
        *,
        type: str | None = None,  # noqa: A002  the API's name
        limit: int | None = None,
        cursor: str | None = None,
    ) -> Page[Channel]:
        """One page of channels. Give the page's `next_cursor` as `cursor` for the next one."""
        query = _given(type=type, limit=limit, cursor=cursor)
        call = self._http.call("GET", "/v1/channels", query=query)
        return self._http.run(call, lambda answer: page_of(Channel, answer))

    def get(self, channel_id: str) -> Channel:
        """One channel."""
        call = self._http.call("GET", f"/v1/channels/{_segment('channel_id', channel_id)}")
        return self._http.run(call, lambda answer: object_of(Channel, answer))
