# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Joystery Ltd
"""The webhook check, beyond the signed messages of the kit: the wrong uses of it, and what a framework hands over."""

import base64
import hashlib
import hmac
import json
import math
import time
import traceback
from collections.abc import Callable
from email.message import Message
from typing import Any

import pytest

from beepyio import BeepyConfigError, BeepyError, BeepyWebhookError, Webhook

RAW = b"example-key-not-a-real-one"
SECRET = "whsec_" + base64.b64encode(RAW).decode()
BODY = b'{"type":"ask.answered","timestamp":"2026-12-03T04:22:40Z","data":{}}'
NOW = 1_796_271_760


def signature(body: bytes, event_id: str = "msg_example", timestamp: str = str(NOW), key: bytes = RAW) -> str:
    signed = f"{event_id}.{timestamp}.".encode() + body
    return "v1," + base64.b64encode(hmac.digest(key, signed, hashlib.sha256)).decode()


def headers(body: bytes = BODY, others: dict[str, str] | None = None) -> dict[str, str]:
    good = {"webhook-id": "msg_example", "webhook-timestamp": str(NOW), "webhook-signature": signature(body)}
    return good | (others or {})


def at(now: float, tolerance: float = 300) -> Webhook:
    webhook = Webhook(SECRET, tolerance)
    webhook._now = lambda: now
    return webhook


def reason_of(call: Callable[[], object]) -> str:
    with pytest.raises(BeepyWebhookError) as caught:
        call()
    return caught.value.reason


@pytest.mark.parametrize(
    "secret", [None, b"whsec_YQ==", "", "whsec_", "whsec_whsec_YQ==", " \n", "whsec_ \n", "whsec_é", 7]
)
def test_a_bad_secret_is_refused_without_being_quoted(secret: Any) -> None:
    with pytest.raises(BeepyWebhookError) as caught:
        Webhook(secret)
    assert str(caught.value) == "the webhook check failed: bad_secret"


@pytest.mark.parametrize("secret", [f"{SECRET}\n", f" \t{SECRET}\r\n", f" {SECRET.removeprefix('whsec_')} "])
def test_white_space_around_the_secret_is_cut_off(secret: str) -> None:
    webhook = Webhook(secret)
    webhook._now = lambda: NOW
    assert webhook.verify(BODY, headers()).id == "msg_example"


@pytest.mark.parametrize("tolerance", [0, -1, math.nan, math.inf, 10**400, "300", None, True])
def test_no_tolerance_switches_the_time_check_off(tolerance: Any) -> None:
    with pytest.raises(BeepyConfigError, match="tolerance"):
        Webhook(SECRET, tolerance)


def test_the_tolerance_is_the_one_given() -> None:
    assert at(NOW + 10, tolerance=10).verify(BODY, headers()).id == "msg_example"
    assert reason_of(lambda: at(NOW + 10.4, tolerance=10).verify(BODY, headers())) == "timestamp_out_of_tolerance"


def test_the_clock_is_the_one_of_this_computer() -> None:
    timestamp = str(int(time.time()))
    fresh = {"webhook-timestamp": timestamp, "webhook-signature": signature(BODY, timestamp=timestamp)}
    assert Webhook(SECRET).verify(BODY, headers(BODY, fresh)).type == "ask.answered"
    assert reason_of(lambda: Webhook(SECRET).verify(BODY, headers())) == "timestamp_out_of_tolerance"


def test_a_text_is_the_same_as_its_bytes() -> None:
    body = '{"type":"post.on_it","data":{"name":"Zoë"}}'
    assert at(NOW).verify(body, headers(body.encode())) == at(NOW).verify(body.encode(), headers(body.encode()))


@pytest.mark.parametrize("payload", [json.loads(BODY), None, [], 7])
def test_a_body_that_was_parsed_is_a_wrong_use(payload: Any) -> None:
    with pytest.raises(BeepyConfigError, match="raw body"):
        at(NOW).verify(payload, headers())


@pytest.mark.parametrize("wrong", [None, "webhook-id: a", list(headers().items())])
def test_headers_that_are_no_mapping_are_a_wrong_use(wrong: Any) -> None:
    with pytest.raises(BeepyConfigError, match="headers"):
        at(NOW).verify(BODY, wrong)


def test_the_mapping_of_a_framework_will_do() -> None:
    message = Message()
    for name, value in headers().items():
        message[name.title()] = value
    assert at(NOW).verify(BODY, message).id == "msg_example"  # type: ignore[arg-type]


@pytest.mark.parametrize("value", [b"msg_example", ["msg_example"], None])
def test_a_header_that_is_no_text_is_missing(value: Any) -> None:
    assert reason_of(lambda: at(NOW).verify(BODY, headers(BODY, {"webhook-id": value}))) == "missing_header"


@pytest.mark.parametrize("name", ["webhook-id", "webhook-timestamp", "webhook-signature"])
def test_the_first_of_a_double_header_counts(name: str) -> None:
    good = headers()
    message = Message()
    for header, value in [*good.items(), (name.title(), "7")]:
        message[header] = value
    assert at(NOW).verify(BODY, message).id == "msg_example"  # type: ignore[arg-type]
    for first in ("7", ""):
        with pytest.raises(BeepyWebhookError):
            at(NOW).verify(BODY, {name.title(): first} | good)


@pytest.mark.parametrize("timestamp", ["١٧٩٦٢٧١٧٦٠", f" {NOW}", f"{NOW}\n", f"-{NOW}", "1_796_271_760"])
def test_only_plain_digits_are_a_time(timestamp: str) -> None:
    signed = {"webhook-timestamp": timestamp, "webhook-signature": signature(BODY, timestamp=timestamp)}
    assert reason_of(lambda: at(NOW).verify(BODY, headers(BODY, signed))) == "bad_timestamp"


@pytest.mark.parametrize(
    "changed",
    [
        {"webhook-id": "msg_other"},
        {"webhook-id": "\udcff"},
        {"webhook-timestamp": str(NOW + 1)},
        {"webhook-signature": "v1,"},
        {"webhook-signature": "v1, v1,= v1,é"},
        {"webhook-signature": signature(BODY).removeprefix("v1,")},
        {"webhook-signature": signature(BODY).replace("v1,", "v1a,")},
        {"webhook-signature": signature(BODY)[:-6]},
        {"webhook-signature": signature(BODY, key=b"")},
        {"webhook-signature": signature(BODY, key=SECRET.encode())},
    ],
)
def test_anything_else_than_the_signature_is_refused(changed: dict[str, str]) -> None:
    assert reason_of(lambda: at(NOW).verify(BODY, headers(BODY, changed))) == "no_matching_signature"


def test_a_text_that_is_no_unicode_is_refused() -> None:
    assert reason_of(lambda: at(NOW).verify('{"type":"\udcff"}', headers())) == "no_matching_signature"


@pytest.mark.parametrize("body", [b"", b"\xff", b"[" * 100_000, b"null", b'{"type":null}', b'{"n":%b}' % (b"9" * 5000)])
def test_a_signed_body_that_is_no_event_is_refused(body: bytes) -> None:
    assert reason_of(lambda: at(NOW).verify(body, headers(body))) == "bad_payload"


def test_a_body_is_not_read_before_its_signature_is_checked() -> None:
    assert reason_of(lambda: at(NOW).verify(b"no json", headers())) == "no_matching_signature"


@pytest.mark.parametrize("rest", [{}, {"timestamp": 7, "data": [1]}, {"timestamp": None, "data": None}])
def test_an_event_without_the_rest_reads_as_empty(rest: dict[str, Any]) -> None:
    body = json.dumps({"type": "post.archived"} | rest).encode()
    event = at(NOW).verify(body, headers(body))
    assert (event.timestamp, event.data, event.ask, event.run) == ("", {}, None, None)


@pytest.mark.parametrize("options", [["approve", None], ["approve", 7], "approve"])
def test_an_ask_that_cannot_be_read_in_full_is_none(options: Any) -> None:
    data = {"ask": {"status": "answered", "answer": {"answers": {"confirm": {"options": options}}}}, "run": "a"}
    body = json.dumps({"type": "ask.answered", "data": data}).encode()
    event = at(NOW).verify(body, headers(body))
    assert (event.ask, event.run) == (None, None)
    assert event.data == data


def variables_of(error: BaseException) -> str:
    frames = [f for f, _ in traceback.walk_tb(error.__traceback__) if "beepyio" in f.f_code.co_filename]
    assert frames
    return "\n".join(f"{name} = {value!r}" for frame in frames for name, value in frame.f_locals.items())


@pytest.mark.parametrize("given", [(SECRET, 0), (SECRET, "300"), (f"{SECRET}!", 300), (SECRET.encode(), 300)])
def test_a_wrong_option_shows_no_secret_in_a_crash_report(given: tuple[Any, Any]) -> None:
    with pytest.raises(BeepyError) as caught:
        Webhook(*given)
    assert SECRET.removeprefix("whsec_") not in variables_of(caught.value)


@pytest.mark.parametrize("kind", [bytearray, memoryview])
def test_bytes_of_another_kind_are_a_body(kind: Callable[[bytes], Any]) -> None:
    assert at(NOW).verify(kind(BODY), headers()).type == "ask.answered"
    assert reason_of(lambda: at(NOW).verify(kind(BODY + b" "), headers())) == "no_matching_signature"


def test_large_whole_numbers_come_back_unchanged() -> None:
    data = {"n": 2**63 - 1, "ask": {"id": "a1", "metadata": {"n": -(2**63)}}}
    body = json.dumps({"type": "ask.answered", "data": data}).encode()
    event = at(NOW).verify(body, headers(body))
    assert event.data == data
    assert event.ask is not None
    assert event.ask.metadata == {"n": -(2**63)}


def test_half_an_emoji_can_be_printed() -> None:
    body = json.dumps({"type": "ask.answered", "data": {"ask": {"title": "\ud83d"}}}).encode()
    event = at(NOW).verify(body, headers(body))
    assert event.ask is not None
    assert event.ask.title == "\ufffd"
    f"{event}".encode()


def test_half_an_emoji_anywhere_in_an_event_can_be_printed() -> None:
    half = "\ud83d"
    data = {half: [half], "ask": {"title": half}, "run": {"id": half}}
    body = json.dumps({"type": half, "timestamp": half, "data": data}).encode()
    event = at(NOW).verify(body, headers(body))
    assert (event.type, event.timestamp, event.run and event.run.id) == ("\ufffd", "\ufffd", "\ufffd")
    assert event.data == {"\ufffd": ["\ufffd"], "ask": {"title": "\ufffd"}, "run": {"id": "\ufffd"}}


@pytest.mark.parametrize("status", ["superseded", "Answered", ""])
def test_a_status_that_is_new_is_no_approval(status: str) -> None:
    ask = {"id": "a1", "status": status, "answer": {"answers": {"confirm": {"options": ["approve"]}}}}
    body = json.dumps({"type": "ask.answered", "data": {"ask": ask}}).encode()
    event = at(NOW).verify(body, headers(body))
    assert event.ask is not None
    assert event.ask.approved() is False


def test_the_secret_never_shows() -> None:
    webhook = at(NOW)
    assert repr(webhook) == "Webhook(tolerance=300)"
    with pytest.raises(BeepyWebhookError) as caught:
        webhook.verify(BODY + b" ", headers())
    frames = [frame.f_locals for frame, _ in traceback.walk_tb(caught.value.__traceback__)][1:]
    expected = hmac.digest(RAW, f"msg_example.{NOW}.".encode() + BODY + b" ", hashlib.sha256)
    assert frames
    assert not [text for text in map(repr, frames) if SECRET in text or repr(RAW) in text or repr(expected) in text]
