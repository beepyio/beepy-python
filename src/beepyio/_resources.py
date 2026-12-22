# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Joystery Ltd
"""The calls of the API, by what they are about."""

import uuid
from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import quote

from beepyio._errors import BeepyConfigError
from beepyio._http import Http, header_text, is_replayed, object_of
from beepyio._models import Ask, Channel, KeyInfo, Page, Post, PostWriteResult, Run, read, read_page


def _segment(name: str, value: object) -> str:
    """An ID or a run key as one part of a path."""
    if not isinstance(value, str) or not value:
        raise BeepyConfigError(f"{name} must be a text that is not empty")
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


class Key:
    """The API key of this client."""

    def __init__(self, http: Http) -> None:
        self._http = http

    def get(self) -> KeyInfo:
        """What this key is, what it may do, and how much of its limits is used."""
        return read(KeyInfo, object_of(self._http.call("GET", "/v1/key")))

    def revoke(self) -> None:
        """Revokes this key for good. Every later call with it fails."""
        self._http.call("POST", "/v1/key/revoke", key_gone_is_done=True)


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
        """Sends a post. With the `collapse_key` of an open post it updates that post instead."""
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
        answer = self._http.call("POST", "/v1/posts", body=fields, idempotency_key=_key_of_write(idempotency_key))
        return read(PostWriteResult, object_of(answer), replayed=is_replayed(answer))

    def get(self, post_id: str) -> Post:
        """One post."""
        return read(Post, object_of(self._http.call("GET", f"/v1/posts/{_segment('post_id', post_id)}")))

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
        return read_page(Post, object_of(self._http.call("GET", "/v1/posts", query=query)))

    def resolve(self, post_id: str) -> Post:
        """Marks a post as resolved."""
        return read(Post, object_of(self._http.call("POST", f"/v1/posts/{_segment('post_id', post_id)}/resolve")))

    def retract(self, post_id: str) -> None:
        """Takes a post back."""
        self._http.call("DELETE", f"/v1/posts/{_segment('post_id', post_id)}")


class Asks:
    """Asks: questions that wait for an answer."""

    def __init__(self, http: Http) -> None:
        self._http = http

    def get(self, ask_id: str) -> Ask:
        """One ask, with its answer when there is one."""
        return read(Ask, object_of(self._http.call("GET", f"/v1/asks/{_segment('ask_id', ask_id)}")))

    def cancel(self, ask_id: str) -> Ask:
        """Cancels an ask that nobody has answered yet."""
        return read(Ask, object_of(self._http.call("DELETE", f"/v1/asks/{_segment('ask_id', ask_id)}")))


class Runs:
    """Runs: jobs that report their progress. `run` is the ID or the `run_key` of a run."""

    def __init__(self, http: Http) -> None:
        self._http = http

    def get(self, run: str) -> Run:
        """One run."""
        return read(Run, object_of(self._http.call("GET", f"/v1/runs/{_segment('run', run)}")))

    def heartbeat(self, run: str) -> None:
        """Says that a run is still going."""
        self._http.call("PATCH", f"/v1/runs/{_segment('run', run)}", body={})


class Channels:
    """The channels this key reaches."""

    def __init__(self, http: Http) -> None:
        self._http = http

    def get(self, channel_id: str) -> Channel:
        """One channel."""
        return read(Channel, object_of(self._http.call("GET", f"/v1/channels/{_segment('channel_id', channel_id)}")))
