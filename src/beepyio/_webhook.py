# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Joystery Ltd
"""Checking that a webhook event comes from Beepy, by the rules of Standard Webhooks."""

import base64
import hashlib
import hmac
import json
import re
import time
from collections.abc import Callable, Mapping
from typing import Any, TypeVar

from beepyio._errors import BeepyConfigError, BeepyWebhookError
from beepyio._http import seconds
from beepyio._models import Ask, Run, WebhookEvent, WrongTypeError, printable, read

T = TypeVar("T")


class Webhook:
    """Checks the webhook events of one endpoint. It needs no API key and sends nothing, and threads may share it."""

    def __init__(self, secret: str, tolerance: float = 300) -> None:
        """Makes a check with the signing secret of the endpoint, with or without `whsec_` in front.

        White space around the secret is cut off; one that is empty or not base64 is a `BeepyWebhookError`. `tolerance`
        is how many seconds the time of an event may be from the clock of this computer, earlier or later. It keeps out
        an event that somebody caught and sends again.
        """
        self._tolerance = 0.0  # the object can be printed from here on
        self._secret = _decoded(secret.strip().removeprefix("whsec_") if isinstance(secret, str) else "")
        del secret  # an error from here on may end up in a crash report that lists the variables
        if not self._secret:
            raise BeepyWebhookError("bad_secret")
        self._tolerance = seconds("tolerance", tolerance)
        # A test puts its own in the place of this one.
        self._now: Callable[[], float] = time.time

    def verify(self, payload: bytes | str, headers: Mapping[str, str]) -> WebhookEvent:
        """The event of a webhook request, or a `BeepyWebhookError`: then nothing of the request can be trusted.

        `payload` is the raw body as it was received: JSON that was parsed and written again does not match. `headers`
        are those of the request, their names in any case. Beepy may send an event more than once: skip one whose `id`
        you have handled.
        """
        body = _checked_payload(payload)
        found = _checked_headers(headers)
        event_id, timestamp, signatures = (found.get(f"webhook-{name}") for name in ("id", "timestamp", "signature"))
        if not event_id or not timestamp or not signatures:
            raise BeepyWebhookError("missing_header")
        if not re.fullmatch("[0-9]{1,15}", timestamp):
            raise BeepyWebhookError("bad_timestamp")
        if abs(self._now() - int(timestamp)) > self._tolerance:
            raise BeepyWebhookError("timestamp_out_of_tolerance")
        if body is None or not self._is_signed(f"{event_id}.{timestamp}.", body, signatures):
            raise BeepyWebhookError("no_matching_signature")
        return _event(event_id, body)

    def _is_signed(self, start: str, body: bytes, signatures: str) -> bool:
        """Whether one entry is the signature of the event. There are two while the secret of an endpoint is changed."""
        expected = self._signature(start, body)
        return any(
            hmac.compare_digest(_decoded(entry.removeprefix("v1,")), expected)
            for entry in signatures.split(" ")
            if entry.startswith("v1,")
        )

    def _signature(self, start: str, body: bytes) -> bytes:
        """The signature of an event. `start` is its ID and its time, each with a dot behind it."""
        return hmac.digest(self._secret, start.encode(errors="surrogatepass") + body, hashlib.sha256)

    def __repr__(self) -> str:
        return f"Webhook(tolerance={self._tolerance:g})"


def _decoded(text: str) -> bytes:
    """The bytes that base64 text stands for, or none when it is something else."""
    try:
        return base64.b64decode(text, validate=True)
    except ValueError:
        return b""


def _checked_payload(payload: object) -> bytes | None:
    """The bytes of the body, or None for a text that no body in UTF-8 can hold."""
    if isinstance(payload, (bytes, bytearray, memoryview)):
        return bytes(payload)
    if not isinstance(payload, str):
        raise BeepyConfigError("payload must be the raw body as received, in bytes or text, not JSON that was parsed")
    try:
        return payload.encode()
    except UnicodeEncodeError:
        return None


def _checked_headers(headers: object) -> dict[str, str]:
    """The headers by their names in small letters. Web frameworks have mappings of their own, so any will do.

    The first of a header that was sent twice counts. One that is no text reads as empty.
    """
    items = getattr(headers, "items", None)
    if not callable(items):
        raise BeepyConfigError("headers must be a mapping of header names to their values")
    found: dict[str, str] = {}
    for name, value in items():
        if isinstance(name, str):
            found.setdefault(name.lower(), value if isinstance(value, str) else "")
    return found


def _event(event_id: str, body: bytes) -> WebhookEvent:
    """The event in a body whose signature is good."""
    try:
        came = json.loads(body)
        fields = printable(came)
    except (ValueError, RecursionError):
        came = fields = None
    if not isinstance(fields, dict) or not isinstance(fields.get("type"), str):
        raise BeepyWebhookError("bad_payload")
    timestamp, data = fields.get("timestamp"), fields.get("data")
    if not isinstance(data, dict):
        data = {}
    parts = came["data"] if data else {}  # `read` needs them as they came
    return WebhookEvent(
        id=event_id,
        type=fields["type"],
        timestamp=timestamp if isinstance(timestamp, str) else "",
        data=data,
        ask=_part(Ask, parts.get("ask")),
        run=_part(Run, parts.get("run")),
    )


def _part(model: type[T], value: Any) -> T | None:
    """An object inside an event. One that cannot be read in full is none: a part of it could say something else."""
    if not isinstance(value, dict):
        return None
    try:
        return read(model, value)
    except (WrongTypeError, RecursionError):
        return None
