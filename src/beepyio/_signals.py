# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Joystery Ltd
"""Tells an error that a signal handler of the program raised from an error of the network."""

import functools
import signal
import traceback
from types import CodeType, FunctionType, MethodType
from urllib.error import URLError

from beepyio._errors import BeepyError


def from_signal_handler(error: BaseException) -> BaseException | None:
    """The error that a signal handler of the program raised, such as one that ends a job after some time.

    Its class does not tell: a `TimeoutError` may be the network's, and a `BeepyError` that of a call which the handler
    made itself.
    """
    if isinstance(error, BeepyError) and error._ends_the_call:
        return error
    # `urllib` wraps an error in one of its own. The handler may have used `urllib` too, so the outer one comes first.
    for found in (error, error.reason if isinstance(error, URLError) else None):
        if isinstance(found, BaseException) and _passed_a_handler(found):
            return found
    return None


def _passed_a_handler(error: BaseException) -> bool:
    """Whether the error came out of a signal handler.

    Only a handler is given the frame that it interrupted, which is the one before its own. One that has let go of that
    frame is known by its code.
    """
    codes = _codes_of_handlers()
    before = None
    for frame, _ in traceback.walk_tb(error.__traceback__):
        if before is not None:
            if any(frame.f_code is code for code in codes):
                return True
            for value in frame.f_locals.values():
                # A handler that takes `*args` has it in a tuple. No `==`, which could be the program's own code.
                if any(item is before for item in (value if type(value) is tuple else (value,))):
                    return True
        before = frame
    return False


def _codes_of_handlers() -> list[CodeType]:
    """The code of every signal handler that is installed now and written in Python."""
    codes = []
    for number in signal.valid_signals():
        handler: object = signal.getsignal(number)
        while isinstance(handler, functools.partial):
            handler = handler.func
        if isinstance(handler, type):
            handler = handler.__dict__.get("__init__")
        elif not isinstance(handler, FunctionType | MethodType):
            handler = getattr(type(handler), "__call__", None)  # noqa: B004  its code is wanted, not whether it has one
        if isinstance(handler, MethodType):
            handler = handler.__func__
        if isinstance(handler, FunctionType):
            codes.append(handler.__code__)
    return codes
