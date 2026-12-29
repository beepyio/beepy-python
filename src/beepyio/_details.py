# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Joystery Ltd
"""The details of an ask: a person must see exactly what was sent, or a yes would be one to something else."""

import re
import unicodedata
from collections.abc import Mapping
from dataclasses import fields
from typing import Any

from beepyio._errors import BeepyConfigError
from beepyio._models import AskDetails

_NAMES = {field.name for field in fields(AskDetails)}
_NOT_SENT = {"permanent": False, "tied": False, "hidden_parts": 0}  # every other line comes back as null

# What the API takes out of a line: these, and the kinds of characters below. A variation selector that stands right
# behind a symbol belongs to it and stays.
_BLANK = re.compile(
    "[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u2065\u2800\u3164\uffa0\ufff0-\ufff8\U000e0000-\U000e0fff]"
)
_NEVER_SEEN = ("Cc", "Cf", "Zl", "Zp")
_SYMBOL = "So"


def _would_change(line: str) -> bool:
    """Whether the API would take something out of a line."""
    kinds = [unicodedata.category(character) for character in line]
    if line != line.strip(" ") or _BLANK.search(line) or any(kind in _NEVER_SEEN for kind in kinds):
        return True
    befores = ["", *kinds]
    return any("\ufe00" <= c <= "\ufe0f" and before != _SYMBOL for before, c in zip(befores, line, strict=False))


def check_lines(details: object) -> None:
    """Refuses a line that the API would change: the ask would be on a phone before the two could be compared.

    `runs` is not looked at: the API keeps it as it is or refuses it.
    """
    if not isinstance(details, dict):
        return
    for name in ("about", "where", "changes", "checks"):
        line = details.get(name)
        if isinstance(line, str) and (not line or _would_change(line)):
            raise BeepyConfigError(
                f"details.{name} must be one line, not empty, without spaces at its ends and characters nobody sees"
            )


def are_shown(sent: object, shown: object) -> bool:
    """Whether the ask that came back shows the details that were sent, letter for letter, and nothing else.

    Both are JSON. A line that is new since this release is passed over, unless it was sent.
    """
    if not isinstance(sent, dict) or not isinstance(shown, dict):
        return False
    return all(_line(sent, name) == _line(shown, name) for name in _NAMES | sent.keys())


def _line(details: Mapping[str, Any], name: str) -> tuple[bool, object]:
    """A line to compare, and whether it is a yes or no: in Python `True` equals 1."""
    value = details.get(name)
    if value is None:
        value = _NOT_SENT.get(name)
    if name == "replaces" and isinstance(value, str) and value.isascii():
        value = value.lower()  # an ID; other letters may become one of an ID, as the sign for Kelvin does
    return isinstance(value, bool), value
