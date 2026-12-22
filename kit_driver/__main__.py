# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Joystery Ltd
"""The driver: reads one call per line, passes it to the SDK, and writes back what came. It judges nothing.

With `--async` it does the same with `AsyncBeepy`.
"""

import asyncio
import dataclasses
import inspect
import json
import os
import sys
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from beepyio import (
    Ask,
    AsyncBeepy,
    Beepy,
    BeepyApiError,
    BeepyConfigError,
    BeepyError,
    BeepyNetworkError,
    BeepyWebhookError,
    RawResponse,
    WaitResult,
    Webhook,
)
from beepyio._models import read
from beepyio._version import __version__

_CLIENT_OPTIONS = {"timeout_s": "timeout", "max_tries": "max_tries", "user_agent": "user_agent"}
_NOT_THE_APIS = ("extra", "replayed")
_IS_ASYNC = "--async" in sys.argv[1:]
_CLIENT: type[Beepy | AsyncBeepy] = AsyncBeepy if _IS_ASYNC else Beepy


class DriverError(Exception):
    """The driver could not do its work; never the SDK's doing."""


class _Clock:
    """The time of the kit. It moves only when the SDK sleeps."""

    def __init__(self, kit_url: str, now_ms: float) -> None:
        self._url = f"{kit_url}/__kit/sleep"
        self._now_ms = now_ms

    def now(self) -> float:
        return self._now_ms / 1000

    def sleep(self, seconds: float) -> None:
        request = urllib.request.Request(  # noqa: S310  the kit's own address
            self._url, json.dumps({"s": seconds}).encode(), {"Content-Type": "application/json"}
        )
        try:
            with urllib.request.urlopen(request, timeout=5) as answer:  # noqa: S310
                self._now_ms = json.load(answer)["now_ms"]
        except OSError as error:
            raise DriverError(f"the kit's sleep failed: {error}") from error

    async def async_sleep(self, seconds: float) -> None:
        self.sleep(seconds)


def _ops() -> dict[str, dict[str, Any]]:
    """Every op as the kit describes it, by its name."""
    interface = json.loads(Path(os.environ["BEEPY_KIT_DIR"], "interface", "interface.json").read_text("utf-8"))
    return {op["op"]: op for op in interface["ops"]}


def _method(start: object, op: dict[str, Any]) -> Callable[..., Any] | None:
    """The method of an op, by the way to it that the kit names."""
    found: Any = start
    for name in op["names"]["python"]["access"]:
        found = getattr(found, name, None)
    return found if callable(found) else None


async def _awaited(result: Any) -> Any:
    return await result


def _written(value: object) -> Any:
    """An object with the API's names, from its typed fields and its `extra`."""
    if isinstance(value, list):
        return [_written(item) for item in value]
    if isinstance(value, dict):
        return {name: _written(item) for name, item in value.items()}
    if isinstance(value, RawResponse):
        return {"status": value.status, "headers": value.headers, "json": value.json}
    if not dataclasses.is_dataclass(value):
        return value
    fields = {
        f.name: _written(getattr(value, f.name)) for f in dataclasses.fields(value) if f.name not in _NOT_THE_APIS
    }
    return fields | getattr(value, "extra", {})


def _error(error: Exception) -> dict[str, Any]:
    match error:
        case BeepyApiError():
            return {
                "type": "api",
                "message": str(error),
                "status": error.status,
                "code": error.code,
                "problem": _written(error.problem),
                "request_id": error.request_id,
                "retry_after_s": error.retry_after_s,
            }
        case BeepyNetworkError():
            return {"type": "network", "message": str(error), "url": error.url, "reason": error.reason}
        case BeepyConfigError():
            return {"type": "config", "message": str(error)}
        case BeepyWebhookError():
            return {"type": "webhook", "message": str(error), "reason": error.reason}
        case _:
            return {"type": "driver", "message": f"{type(error).__name__}: {error}"}


def _arguments(op: dict[str, Any], args: dict[str, Any]) -> tuple[list[Any], dict[str, Any]]:
    """The positional and the keyword arguments of the method."""
    named = {"timeout" if name == "timeout_s" else name: value for name, value in args.items()}
    first = []
    for argument in op["arguments"]:
        if argument["name"] not in named:
            continue
        if argument["in"] == "path":
            first.append(named.pop(argument["name"]))
        elif argument["in"] in ("body", "query"):
            named |= named.pop(argument["name"])
    return first, named


def _started_with(client: Beepy | AsyncBeepy, clock: _Clock, args: dict[str, Any]) -> object:
    """What the method is on: the ask, the result or the webhook secret that the kit gives, else the client."""
    if "secret" in args:
        tolerance = {"tolerance": args.pop("tolerance_s")} if "tolerance_s" in args else {}
        webhook = Webhook(args.pop("secret"), **tolerance)
        webhook._now = clock.now
        return webhook
    if "ask" in args:
        return read(Ask, args.pop("ask"))
    if "result" in args:
        result = args.pop("result")
        return WaitResult(ask=read(Ask, result["ask"]), end=result["end"])
    return client


def _call(message: dict[str, Any], ops: dict[str, dict[str, Any]]) -> dict[str, Any]:
    retries: list[dict[str, Any]] = []

    def on_retry(error: BeepyError, wait_s: float, next_try: int) -> None:
        heard = {name: value for name, value in _error(error).items() if name in ("type", "status", "code", "reason")}
        retries.append({**heard, "wait_s": wait_s, "next_try": next_try})

    try:
        given = message["client"]
        options = {name: given[key] for key, name in _CLIENT_OPTIONS.items() if key in given}
        client = _CLIENT(given["api_key"], base_url=message["base_url"], on_retry=on_retry, **options)
        clock = _Clock(message["kit_url"], message["now_ms"])
        client._http.sleep = clock.async_sleep if _IS_ASYNC else clock.sleep
        client._http.now = clock.now
        op, args = ops[message["op"]], dict(message["args"])
        method = _method(_started_with(client, clock, args), op)
        if method is None:
            raise DriverError(f"no op {message['op']}")
        first, named = _arguments(op, args)
        result = method(*first, **named)
        if inspect.isawaitable(result):
            result = asyncio.run(_awaited(result))
    except Exception as error:
        problem = error.problem if isinstance(error, BeepyApiError) else None
        return {
            "ok": False,
            "error": _error(error),
            "extra_keys": list(problem.extra if problem else {}),
            "retries": retries,
        }
    replayed = {"replayed": result.replayed} if hasattr(result, "replayed") else {}
    extra_keys = list(getattr(result.ask if isinstance(result, WaitResult) else result, "extra", {}))
    return {"ok": True, "result": _written(result), **replayed, "extra_keys": extra_keys, "retries": retries}


def _hello(ops: dict[str, dict[str, Any]]) -> dict[str, Any]:
    client, on = _CLIENT("bpy_test_example"), {"Ask": Ask, "WaitResult": WaitResult, "Webhook": Webhook}
    built = [
        name for name, op in ops.items() if all(_method(on.get(start, client), op) for start in op.get("on", ["Beepy"]))
    ]
    return {"sdk": "python", "version": __version__, "protocol": 1, "ops": built}


def main() -> None:
    """Answers every line of standard input with one line."""
    ops = _ops()
    for line in sys.stdin:
        message = json.loads(line)
        answer = _hello(ops) if message["cmd"] == "hello" else {"id": message["id"], **_call(message, ops)}
        sys.stdout.write(json.dumps(answer) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
