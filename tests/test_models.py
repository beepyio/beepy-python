# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Joystery Ltd
"""The tolerant reader, beyond what an API answer of the kit shows."""

import copy
import dataclasses
import inspect
import json
import pickle
from types import NoneType, UnionType
from typing import Any, get_args, get_origin

import pytest

from beepyio import (
    Ask,
    BeepyApiError,
    BeepyNetworkError,
    Channel,
    KeyInfo,
    Post,
    PostWriteResult,
    Problem,
    Run,
    Sender,
    WaitResult,
)
from beepyio._models import WrongTypeError, read, read_page


def test_an_empty_object_reads_as_empty_values() -> None:
    post = read(PostWriteResult, {})
    assert (post.id, post.revision, post.tags, post.links, post.ignored_tags) == ("", 0, [], [], [])
    assert post.sender == Sender(type="", name="")
    assert (post.channel_id, post.is_test, post.body_summary) == (None, None, None)
    assert (post.replayed, post.extra) == (False, {})


NOT_HERE = ("extra", "replayed", "details", "changed")  # ours, and two that tests/test_details.py looks at
FIELDS = [(model, f.name) for model in (Ask, Channel, KeyInfo, PostWriteResult, Run) for f in dataclasses.fields(model)]


@pytest.mark.parametrize(("model", "name"), [(m, n) for m, n in FIELDS if n not in NOT_HERE])
def test_a_field_of_another_type_is_an_error(model: type[Any], name: str) -> None:
    with pytest.raises(WrongTypeError):
        read(model, {name: 1.5})
    read(model, {name: None})


def _with_text(hint: Any, text: str) -> Any:
    """JSON for a type hint, with `text` as every text and every free name in it."""
    kind, args = get_origin(hint), get_args(hint)
    if kind is UnionType:
        return _with_text(next(a for a in args if a is not NoneType), text)
    if kind is list:
        return [_with_text(args[0], text)]
    if kind is dict:
        return {text: _with_text(args[1], text)}
    if hint in (str, Any):
        return text
    if hint in (int, bool):
        return hint()
    return {f.name: _with_text(f.type, text) for f in dataclasses.fields(hint) if f.name not in ("extra", "replayed")}


@pytest.mark.parametrize("model", [Ask, Channel, KeyInfo, PostWriteResult, Run, Problem])
def test_half_an_emoji_in_any_field_can_be_encoded(model: type[Any]) -> None:
    sent = _with_text(model, "a\ud83d") | {"new\ud83d": [{"a\ud83d": "a\ud83d"}]}
    fields = dataclasses.asdict(read(model, sent))
    text = json.dumps(fields, ensure_ascii=False)
    text.encode()
    assert "a\ufffd" in text
    assert fields["extra"] == {"new\ufffd": [{"a\ufffd": "a\ufffd"}]}


@pytest.mark.parametrize(
    ("model", "data"),
    [
        (Ask, {"answer": {"answers": {"confirm": {"options": ["approve", 7]}}}}),
        (Ask, {"answer": {"answers": {"confirm": {"options": ["approve", None]}}}}),
        (Ask, {"answer": {"answers": {"confirm": "approve"}}}),
        (Ask, {"questions": [{"key": "confirm", "multi": 1}]}),
        (Post, {"revision": True}),
        (Post, {"links": [None]}),
    ],
)
def test_a_wrong_type_deep_inside_is_an_error(model: type[Any], data: dict[str, Any]) -> None:
    with pytest.raises(WrongTypeError):
        read(model, data)


@pytest.mark.parametrize("data", [{"data": {}}, {"data": [7]}, {"data": [{"id": 7}]}, {"next_cursor": 7}])
def test_a_wrong_type_in_a_page_is_an_error(data: dict[str, Any]) -> None:
    with pytest.raises(WrongTypeError):
        read_page(Post, data)


@pytest.mark.parametrize("wrong", [7, "text", [None, 1], {"a": 1}, True, 1.5])
def test_a_wrong_type_in_a_problem_is_passed_over(wrong: Any) -> None:
    problem = read(Problem, {f.name: wrong for f in dataclasses.fields(Problem)}, strict=False)
    assert isinstance(problem.title, str)
    assert problem.errors is None
    ask = read(Ask, {f.name: wrong for f in dataclasses.fields(Ask)}, strict=False)
    assert isinstance(ask.questions, list)
    assert ask.answer is None or ask.answer.answers == {}


@pytest.mark.parametrize("other", [7, None])
def test_an_answer_that_cannot_be_read_in_full_is_no_approval(other: Any) -> None:
    ask = {"status": "answered", "answer": {"answers": {"confirm": {"options": ["approve", other]}}}}
    problem = read(Problem, {"ask": ask}, strict=False)
    assert problem.ask is not None
    assert problem.ask.status == "answered"
    assert not problem.ask.approved()


def test_an_api_field_with_a_name_of_ours_lands_in_extra() -> None:
    ask = read(Ask, {"replayed": True, "extra": 1})
    assert ask.replayed is False
    assert ask.extra == {"replayed": True, "extra": 1}


def test_returned_objects_cannot_be_changed() -> None:
    with pytest.raises(dataclasses.FrozenInstanceError):
        read(Post, {}).title = "x"  # type: ignore[misc]


@pytest.mark.parametrize(
    "error", [BeepyApiError(429, "rate_limited", None, "req_a1", 2), BeepyNetworkError("https://a", "timeout")]
)
def test_errors_survive_a_copy_to_another_process(error: Exception) -> None:
    for other in (copy.copy(error), pickle.loads(pickle.dumps(error))):  # noqa: S301
        assert vars(other) == vars(error)
        assert str(other) == str(error)


ANSWER = {"answers": {"confirm": {"options": ["approve"]}}}
APPROVED = read(Ask, {"status": "answered", "answer": ANSWER})


@pytest.mark.parametrize("thing", [APPROVED, WaitResult(ask=APPROVED, end="answered")])
def test_approved_without_brackets_raises(thing: Ask | WaitResult) -> None:
    for use in (bool, lambda method: method and "deploy", lambda method: not method):
        with pytest.raises(TypeError, match=r"write approved\(\)"):
            use(thing.approved)


def test_a_wait_result_is_no_yes_or_no() -> None:
    result = WaitResult(ask=APPROVED, end="answered")
    for use in (bool, lambda result: result and "deploy", lambda result: not result):
        with pytest.raises(TypeError, match=r"write result\.approved\(\)"):
            use(result)
    assert APPROVED, "an ask can be None in a webhook event, so `if event.ask:` works"


@pytest.mark.parametrize("thing", [APPROVED, WaitResult(ask=APPROVED, end="answered")])
def test_approved_is_a_method_like_any_other(thing: Ask | WaitResult) -> None:
    assert thing.approved() is True
    assert thing.approved("confirm", option="deny") is False
    assert Ask.approved(APPROVED) is True
    assert callable(thing.approved)
    assert inspect.signature(thing.approved).parameters.keys() == {"question", "option"}
    assert thing.approved.__doc__ == type(thing).approved.__doc__
    assert pickle.loads(pickle.dumps(thing)) == copy.deepcopy(thing) == thing  # noqa: S301
