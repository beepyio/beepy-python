# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Joystery Ltd
"""What the API sends back, and the tolerant reader that makes it.

Field names are the API's. Times and IDs stay text, as they came. A list of values, like a priority, is open text: a
value that is new since this release is kept.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, fields
from functools import cache
from types import NoneType, UnionType
from typing import Any, Generic, TypeVar, get_args, get_origin

T = TypeVar("T")


@dataclass(frozen=True, kw_only=True)
class Sender:
    """Who sent a post, or who resolved it."""

    type: str
    id: str | None = None
    name: str


@dataclass(frozen=True, kw_only=True)
class PostLink:
    """A link of a post."""

    url: str
    host: str
    label: str | None = None
    kind: str
    file_name: str | None = None


@dataclass(frozen=True, kw_only=True)
class BodySummary:
    """What the body of a post is, without its content."""

    type: str
    keys: int | None = None
    lines: int | None = None
    rows: int | None = None
    bytes: int
    invalid: bool | None = None
    language: str | None = None


@dataclass(frozen=True, kw_only=True)
class IgnoredTag:
    """A tag the API left out, and why."""

    tag: str | None = None
    reason: str


@dataclass(frozen=True, kw_only=True)
class Post:
    """A post in a channel."""

    id: str
    channel_id: str | None = None
    connection_id: str | None = None
    is_test: bool | None = None
    dry_run: bool | None = None
    sender: Sender
    title: str
    text: str | None = None
    priority: str
    url: str | None = None
    links: list[PostLink]
    event: str | None = None
    tags: list[str]
    tone: str
    collapse_key: str | None = None
    revision: int
    body_summary: BodySummary | None = None
    status: str
    resolved_at: str | None = None
    resolved_by: Sender | None = None
    ask_id: str | None = None
    run_id: str | None = None
    expires_at: str
    created_at: str
    updated_at: str
    extra: dict[str, Any] = field(default_factory=dict)
    """Fields the API sent that this release does not know."""


@dataclass(frozen=True, kw_only=True)
class PostWriteResult(Post):
    """The post a call created or updated."""

    outcome: str
    priority_applied: str | None = None
    ignored_tags: list[IgnoredTag]
    replayed: bool = False
    """True when this is the stored answer of an earlier call with the same idempotency key."""


@dataclass(frozen=True, kw_only=True)
class AskOption:
    """An option of a question."""

    key: str
    label: str
    description: str | None = None
    recommended: bool | None = None


@dataclass(frozen=True, kw_only=True)
class AskQuestion:
    """A question of an ask."""

    key: str
    text: str | None = None
    options: list[AskOption] | None = None
    multi: bool | None = None
    allow_text: bool | None = None


@dataclass(frozen=True, kw_only=True)
class AnswerValue:
    """The answer to one question: the keys of the chosen options, or a text."""

    options: list[str] | None = None
    text: str | None = None


@dataclass(frozen=True, kw_only=True)
class PersonName:
    """The name of a person."""

    user_id: str | None = None
    first_name: str
    last_name: str


@dataclass(frozen=True, kw_only=True)
class AskAnswer:
    """The answer to an ask, by the key of each question."""

    answers: dict[str, AnswerValue]
    answered_by: PersonName | None = None
    answered_at: str
    answered_as: str | None = None
    source: str | None = None


@dataclass(frozen=True, kw_only=True)
class AskEscalation:
    """How far the escalation of an ask has gone."""

    step: str
    escalated_at: str | None = None
    stand_in_notified_at: str | None = None
    stand_in_skipped_reason: str | None = None


@dataclass(frozen=True, kw_only=True)
class Ask:
    """An ask and, once somebody answered, its answer."""

    id: str
    post_id: str
    channel_id: str | None = None
    connection_id: str | None = None
    dry_run: bool | None = None
    kind: str
    title: str
    text: str | None = None
    questions: list[AskQuestion]
    ref: str | None = None
    metadata: dict[str, Any] | None = None
    tags: list[str]
    tone: str
    ignored_tags: list[IgnoredTag] | None = None
    callback_endpoint_id: str | None = None
    status: str
    expires_at: str
    answer: AskAnswer | None = None
    cancelled_at: str | None = None
    cancelled_by: str | None = None
    escalation: AskEscalation | None = None
    created_at: str
    retry_after_s: int | None = None
    extra: dict[str, Any] = field(default_factory=dict)
    """Fields the API sent that this release does not know."""
    replayed: bool = False
    """True when this is the stored answer of an earlier call with the same idempotency key."""

    def approved(self, question: str = "confirm", option: str = "approve") -> bool:
        """True only when the ask is answered, and the answer to `question` is `option` and nothing else.

        The answer of a stand-in counts, and so does one made with a test key: `answer.answered_as` and `answer.source`
        tell them apart.
        """
        if self.status != "answered" or self.answer is None:
            return False
        value = self.answer.answers.get(question)
        return value is not None and value.options == [option]


@dataclass(frozen=True, kw_only=True)
class WaitResult:
    """How the wait for an answer ended."""

    ask: Ask
    end: str
    """`answered`, `expired`, `cancelled`, or `open` when the time ran out first. A status that is new is kept."""
    replayed: bool = False
    """True when the ask was there already: it was created by an earlier call with the same idempotency key."""

    def approved(self, question: str = "confirm", option: str = "approve") -> bool:
        """True only when the wait ended with an answer, and the answer to `question` is `option` and nothing else."""
        return self.end == "answered" and self.ask.approved(question, option)


@dataclass(frozen=True, kw_only=True)
class Run:
    """A run: a job that reports its progress."""

    id: str
    post_id: str
    channel_id: str
    run_key: str
    dry_run: bool | None = None
    title: str
    status: str
    seq: int
    step_index: int | None = None
    step_count: int | None = None
    step_label: str | None = None
    progress: int | None = None
    result_text: str | None = None
    started_at: str
    last_update_at: str | None = None
    ended_at: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)
    """Fields the API sent that this release does not know."""
    replayed: bool = False
    """True when the run was there already, or when this is the stored answer of an earlier call."""


@dataclass(frozen=True, kw_only=True)
class Pause:
    """Why a channel is paused, and until when."""

    at: str
    reason: str
    until: str | None = None


@dataclass(frozen=True, kw_only=True)
class Channel:
    """A channel."""

    id: str
    code: str
    type: str
    recipients: str
    name: str
    description: str | None = None
    paused: Pause | None = None
    created_at: str
    extra: dict[str, Any] = field(default_factory=dict)
    """Fields the API sent that this release does not know."""


@dataclass(frozen=True, kw_only=True)
class KeyWorkspace:
    """The workspace of a key."""

    id: str
    name: str
    plan_key: str | None = None


@dataclass(frozen=True, kw_only=True)
class KeyApp:
    """The app of a key."""

    id: str
    name: str
    status: str
    mode: str


@dataclass(frozen=True, kw_only=True)
class KeyChannel:
    """A channel on the list of a key."""

    id: str
    name: str


@dataclass(frozen=True, kw_only=True)
class KeyReachedChannel:
    """A channel a key can send to now."""

    id: str
    name: str
    recipients: str
    default: bool


@dataclass(frozen=True, kw_only=True)
class KeyMaker:
    """The person who made a key."""

    id: str
    name: str | None = None
    email: str | None = None


@dataclass(frozen=True, kw_only=True)
class UsageLine:
    """How much of a limit is used."""

    limit_key: str
    limit: int | None = None
    used: int
    resets_at: str | None = None


@dataclass(frozen=True, kw_only=True)
class KeyInfo:
    """What the API key of this client is and may do."""

    id: str
    kind: str
    mode: str | None = None
    name: str
    prefix: str
    last4: str
    scopes: list[str]
    workspace: KeyWorkspace | None = None
    app: KeyApp | None = None
    channel_access: str | None = None
    channels: list[KeyChannel] | None = None
    default_channel: KeyChannel | None = None
    reached_channels: list[KeyReachedChannel] | None = None
    reached_count: int | None = None
    maker: KeyMaker | None = None
    origin: str | None = None
    expires_at: str | None = None
    rate_limit_per_minute: int | None = None
    usage: list[UsageLine] | None = None
    extra: dict[str, Any] = field(default_factory=dict)
    """Fields the API sent that this release does not know."""


@dataclass(frozen=True, kw_only=True)
class FieldError:
    """What is wrong with one field of a request."""

    field: str
    code: str
    message: str


@dataclass(frozen=True, kw_only=True)
class Problem:
    """What the API says about an error."""

    type: str
    title: str
    status: int
    detail: str | None = None
    code: str
    request_id: str
    errors: list[FieldError] | None = None
    limit_key: str | None = None
    limit: int | None = None
    used: int | None = None
    resets_at: str | None = None
    retry_after_s: int | None = None
    surface: str | None = None
    scope: str | None = None
    ask: Ask | None = None
    extra: dict[str, Any] = field(default_factory=dict)
    """Fields the API sent that this release does not know."""


@dataclass(frozen=True, kw_only=True)
class Page(Generic[T]):
    """One page of a list. Give `next_cursor` as `cursor` to get the next one."""

    data: list[T]
    next_cursor: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)
    """Fields the API sent that this release does not know."""


@dataclass(frozen=True, kw_only=True)
class RawResponse:
    """The answer to a raw request."""

    status: int
    headers: dict[str, str]
    """By the names the API sent. A header that came more than once is one text, with commas."""
    json: Any = None
    """The JSON of the body; None when there was no body."""


# The reader. A field that is missing or null reads as the empty value of its type. One of another type is an error when
# reading strictly, as for the result of a call. In what the API says about an error it reads as missing.

_OURS = ("extra", "replayed")  # names the API never uses

_Reader = Callable[[object, bool], Any]


class WrongTypeError(Exception):
    """A field came with another JSON type than the API promises."""


def _nothing(value: object, strict: bool) -> Any:
    """What `value` reads as when its type is not the one expected."""
    if strict and value is not None:
        raise WrongTypeError
    return None


def _plain(kind: type) -> _Reader:
    return lambda value, strict: value if type(value) is kind else _nothing(value, strict)


def _whole(value: list[Any] | dict[str, Any], entries: list[Any], strict: bool) -> bool:
    """Whether every entry could be read. A list without its bad entry would say something the API did not."""
    if None in entries:
        _nothing(value, strict)
        return False
    return True


def _list_of(item: _Reader) -> _Reader:
    def read_list(value: object, strict: bool) -> Any:
        if not isinstance(value, list):
            return _nothing(value, strict)
        items = [item(entry, strict) for entry in value]
        return items if _whole(value, items, strict) else None

    return read_list


def _dict_of(item: _Reader) -> _Reader:
    def read_dict(value: object, strict: bool) -> Any:
        if not isinstance(value, dict):
            return _nothing(value, strict)
        entries = {name: item(entry, strict) for name, entry in value.items()}
        return entries if _whole(value, list(entries.values()), strict) else None

    return read_dict


def _object_of(model: type[Any]) -> _Reader:
    return lambda value, strict: (
        read(model, value, strict=strict) if isinstance(value, dict) else _nothing(value, strict)
    )


def _reader_of(hint: Any) -> _Reader:
    """The reader of a type hint. It gives None for no value."""
    origin, args = get_origin(hint), get_args(hint)
    if origin is UnionType:
        (inner,) = (a for a in args if a is not NoneType)
        return _reader_of(inner)
    if origin is list:
        return _list_of(_reader_of(args[0]))
    if origin is dict:
        return _plain(dict) if args[1] is Any else _dict_of(_reader_of(args[1]))
    return _plain(hint) if hint in (str, int, bool) else _object_of(hint)


def _empty_of(hint: Any) -> object:
    """What a required field reads as when the API did not send it."""
    kind = get_origin(hint) or hint
    if kind is UnionType:
        return None
    return kind() if kind in (str, int, bool, list, dict) else read(hint, {})


@cache
def _readers_of(model: type[Any]) -> dict[str, tuple[Any, _Reader]]:
    return {f.name: (f.type, _reader_of(f.type)) for f in fields(model) if f.name not in _OURS}


def read(model: type[T], data: Mapping[str, object], *, strict: bool = True, **ours: object) -> T:
    """An object of `model` from what the API sent. `ours` are the fields that are not the API's."""
    readers = _readers_of(model)  # type: ignore[arg-type]  # mypy does not see that a class is hashable
    values: dict[str, Any] = {}
    for name, (hint, reader) in readers.items():
        value = reader(data.get(name), strict)
        values[name] = _empty_of(hint) if value is None else value
    if any(f.name == "extra" for f in fields(model)):  # type: ignore[arg-type]
        values["extra"] = {name: value for name, value in data.items() if name not in readers}
    return model(**values, **ours)


def read_page(item: type[T], data: Mapping[str, object]) -> Page[T]:
    """A page whose entries are of the type `item`."""
    return Page(
        data=_list_of(_object_of(item))(data.get("data"), True) or [],
        next_cursor=_plain(str)(data.get("next_cursor"), True),
        extra={name: value for name, value in data.items() if name not in ("data", "next_cursor")},
    )
