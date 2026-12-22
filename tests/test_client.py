# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Joystery Ltd
"""The client's options, and what never shows."""

import enum
import math
import traceback
from typing import Any

import pytest

from beepyio import Beepy, BeepyConfigError, BeepyError
from tests.conftest import Serve, http, in_turn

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


def variables_of(error: BaseException) -> str:
    """What a crash report shows that lists the variables of each frame of ours."""
    frames = [f for f, _ in traceback.walk_tb(error.__traceback__) if "beepyio" in f.f_code.co_filename]
    assert frames
    return "\n".join(f"{name} = {value!r}" for frame in frames for name, value in frame.f_locals.items())


WRONG = [
    {"base_url": "http://api.example.invalid"},
    {"timeout": 0},
    {"max_tries": "3"},
    {"user_agent": ""},
]


@pytest.mark.parametrize("option", WRONG)
def test_a_wrong_option_shows_no_key_in_a_crash_report(option: dict[str, Any]) -> None:
    with pytest.raises(BeepyConfigError) as caught:
        Beepy(KEY, **option)
    assert KEY not in variables_of(caught.value)


@pytest.mark.parametrize("url", ["", "http://api.example.invalid"])
def test_from_env_shows_no_key_in_a_crash_report(monkeypatch: pytest.MonkeyPatch, url: str) -> None:
    monkeypatch.setenv("BEEPY_API_KEY", KEY if url else f"{KEY} x")
    monkeypatch.setenv("BEEPY_API_URL", url)
    with pytest.raises(BeepyConfigError) as caught:
        Beepy.from_env()
    assert KEY not in variables_of(caught.value)


@pytest.mark.parametrize("api_key", [f"{KEY} x", f"{KEY}\u00e9", KEY.encode()])
def test_a_bad_key_is_in_no_variable_of_a_crash_report(api_key: Any) -> None:
    with pytest.raises(BeepyConfigError) as caught:
        Beepy(api_key)
    assert KEY not in variables_of(caught.value)


@pytest.mark.parametrize("base_url", [KEY, f"https://name:{KEY}@api.example.invalid"])
def test_a_refused_address_is_in_no_variable_of_a_crash_report(base_url: str) -> None:
    with pytest.raises(BeepyConfigError) as caught:
        Beepy("other", base_url=base_url)
    assert KEY not in variables_of(caught.value)


def test_certificates_that_cannot_be_loaded_show_no_key(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail() -> None:
        raise OSError("no certificates")

    monkeypatch.setattr("beepyio._http._tls_context", fail)
    with pytest.raises(OSError, match="no certificates") as caught:
        Beepy(KEY)
    assert KEY not in variables_of(caught.value)


class Word(str, enum.Enum):  # noqa: UP042  the older way, which prints as its Python name
    OPEN = "open"
    GET = "GET"


class Number(int, enum.Enum):
    TWO = 2


def test_an_enum_is_sent_as_its_value(serve: Serve) -> None:
    seen, handler = in_turn(http(200, {"id": "p1", "data": []}))
    client = Beepy(KEY, base_url=serve(handler), user_agent=Word.OPEN)
    client.posts.list(status=Word.OPEN, tag=[Word.OPEN], limit=Number.TWO)
    client.request(Word.GET, "/v1/posts", idempotency_key=Word.OPEN)
    assert seen[0].startswith(b"GET /v1/posts?status=open&tag=open&limit=2 HTTP/1.1\r\n")
    assert b"\r\nUser-Agent: open beepy-sdk-python/" in seen[0]
    assert seen[1].startswith(b"GET /v1/posts HTTP/1.1\r\n")
    assert b"\r\nIdempotency-Key: open\r\n" in seen[1]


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
