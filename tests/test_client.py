# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Joystery Ltd
"""The client's options, and what never shows."""

import math
from typing import Any

import pytest

from beepyio import Beepy, BeepyConfigError, BeepyError

KEY = "bpy_test_example"


@pytest.mark.parametrize(
    "api_key", [None, b"bpy_test_example", "", " \n", "bpy_test example", "bpy_test_\x00", "bpy_é"]
)
def test_a_bad_key_is_refused_without_being_quoted(api_key: Any) -> None:
    with pytest.raises(BeepyConfigError) as caught:
        Beepy(api_key)
    assert "bpy" not in str(caught.value)
    assert "api_key" in str(caught.value)


@pytest.mark.parametrize(
    "base_url",
    [
        None,
        "",
        "https://",
        "ftp://api.example.invalid",
        "//api.example.invalid",
        "http://127.0.0.1.example.invalid",
        "https://name:password@api.example.invalid",
        "https://@api.example.invalid",
        "https://api.example.invalid?",
        "https://api.example.invalid/#",
        "https://api.example.invalid:port",
        "https://api.example.invalid:99999",
        "https://api..example.invalid",
        "https://[::1",
        "https://api.example.invalid\n",
        "https://api.exa\tmple.invalid",
    ],
)
def test_a_bad_address_is_refused_without_being_quoted(base_url: Any) -> None:
    with pytest.raises(BeepyConfigError, match="base_url") as caught:
        Beepy(KEY, base_url=base_url)
    assert "example" not in str(caught.value)


@pytest.mark.parametrize("base_url", ["http://localhost:8080", "http://[::1]:8080", "https://api.example.invalid/a@b"])
def test_a_good_address_is_taken(base_url: str) -> None:
    assert repr(Beepy(KEY, base_url=base_url + "/")) == f"Beepy(base_url={base_url!r})"


@pytest.mark.parametrize(
    "option",
    [{"timeout": t} for t in (0, -1, math.nan, math.inf, 10**400, "5", None, True)]
    + [{"max_tries": n} for n in (1.5, "3", None, True)]
    + [{"user_agent": u} for u in ("", "a\r\nX-Other: 1", "\u2603", 1)],
)
def test_a_bad_option_is_refused_by_its_name(option: dict[str, Any]) -> None:
    with pytest.raises(BeepyConfigError, match=next(iter(option))):
        Beepy(KEY, **option)


def test_the_printed_client_holds_no_key() -> None:
    client = Beepy(KEY)
    shown = [repr(client), str(client), f"{client}"]
    shown += [repr(part) for part in vars(client).values()]
    assert not [text for text in shown if KEY in text]


def test_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("BEEPY_API_KEY", "BEEPY_API_URL"):
        monkeypatch.delenv(name, raising=False)
    for empty in (None, "", "  "):
        if empty is not None:
            monkeypatch.setenv("BEEPY_API_KEY", empty)
        with pytest.raises(BeepyConfigError, match="BEEPY_API_KEY"):
            Beepy.from_env()
    monkeypatch.setenv("BEEPY_API_KEY", KEY)
    assert repr(Beepy.from_env()) == "Beepy(base_url='https://api.beepy.io')"
    monkeypatch.setenv("BEEPY_API_URL", "")
    assert repr(Beepy.from_env()) == "Beepy(base_url='https://api.beepy.io')"
    monkeypatch.setenv("BEEPY_API_URL", "http://127.0.0.1:1")
    assert repr(Beepy.from_env()) == "Beepy(base_url='http://127.0.0.1:1')"


def test_the_constructor_reads_no_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BEEPY_API_URL", "http://127.0.0.1:1")
    assert repr(Beepy(KEY)) == "Beepy(base_url='https://api.beepy.io')"


@pytest.mark.parametrize("key", ["", "  ", "a\nb", "\u2603"])
def test_an_idempotency_key_a_header_cannot_carry_is_refused(key: str) -> None:
    with pytest.raises(BeepyConfigError, match="idempotency_key"):
        Beepy(KEY).posts.create(title="Deploy finished", idempotency_key=key)


@pytest.mark.parametrize("body", [{"at": object()}, {"n": math.nan}, "\ud800"])
def test_a_body_that_is_no_json_is_refused(body: Any) -> None:
    with pytest.raises(BeepyConfigError, match="JSON"):
        Beepy(KEY).posts.create(title="Deploy finished", body=body)


@pytest.mark.parametrize("post_id", ["", None, 7, "\ud800", ".", ".."])
def test_an_id_that_is_no_text_is_refused(post_id: Any) -> None:
    with pytest.raises(BeepyConfigError, match="post_id"):
        Beepy(KEY).posts.get(post_id)


def test_a_config_error_is_a_value_error_and_a_beepy_error() -> None:
    assert issubclass(BeepyConfigError, ValueError)
    assert issubclass(BeepyConfigError, BeepyError)
