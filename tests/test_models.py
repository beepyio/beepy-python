# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Joystery Ltd
"""The tolerant reader, beyond what an API answer of the kit shows."""

import copy
import dataclasses
import pickle
from typing import Any

import pytest

from beepyio import Ask, BeepyApiError, BeepyNetworkError, Post, PostWriteResult, Sender
from beepyio._models import read, read_page


def test_an_empty_object_reads_as_empty_values() -> None:
    post = read(PostWriteResult, {})
    assert (post.id, post.revision, post.tags, post.links, post.ignored_tags) == ("", 0, [], [], [])
    assert post.sender == Sender(type="", name="")
    assert (post.channel_id, post.is_test, post.body_summary) == (None, None, None)
    assert (post.replayed, post.extra) == (False, {})


@pytest.mark.parametrize("wrong", [7, "text", [None, 1], {"a": 1}, True, 1.5])
def test_a_value_of_another_type_is_no_error(wrong: Any) -> None:
    ask = read(Ask, {f.name: wrong for f in dataclasses.fields(Ask)})
    assert isinstance(ask.title, str)
    assert isinstance(ask.questions, list)
    assert ask.answer is None or isinstance(ask.answer.answers, dict)
    assert ask.replayed is False
    assert read_page(Post, {"data": wrong, "next_cursor": wrong}).data == []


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
