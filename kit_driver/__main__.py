# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Joystery Ltd
"""The driver: reads one call per line, passes it to the SDK, and writes back what came. It judges nothing."""

import dataclasses
import json
import os
import sys
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from beepyio import Beepy, BeepyApiError, BeepyConfigError, BeepyError, BeepyNetworkError
from beepyio._version import __version__

_PATH_ARGUMENTS = ("post_id", "ask_id", "run", "channel_id")
_CLIENT_OPTIONS = {"timeout_s": "timeout", "max_tries": "max_tries", "user_agent": "user_agent"}
_NOT_THE_APIS = ("extra", "replayed")


class DriverError(Exception):
    """The driver could not do its work; never the SDK's doing."""


def _access() -> dict[str, list[str]]:
    """The way to the method of each op, as the kit names it."""
    interface = json.loads(Path(os.environ["BEEPY_KIT_DIR"], "interface", "interface.json").read_text("utf-8"))
    return {op["op"]: op["names"]["python"]["access"] for op in interface["ops"] if "on" not in op}


def _method(client: Beepy, access: list[str]) -> Callable[..., Any] | None:
    found: Any = client
    for name in access:
        found = getattr(found, name, None)
    return found if callable(found) else None


def _written(value: object) -> Any:
    """An object with the API's names, from its typed fields and its `extra`."""
    if isinstance(value, list):
        return [_written(item) for item in value]
    if isinstance(value, dict):
        return {name: _written(item) for name, item in value.items()}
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
        case _:
            return {"type": "driver", "message": f"{type(error).__name__}: {error}"}


def _kit_sleep(kit_url: str) -> Callable[[float], None]:
    def sleep(seconds: float) -> None:
        request = urllib.request.Request(  # noqa: S310  the kit's own address
            f"{kit_url}/__kit/sleep", json.dumps({"s": seconds}).encode(), {"Content-Type": "application/json"}
        )
        try:
            with urllib.request.urlopen(request, timeout=5) as answer:  # noqa: S310
                answer.read()
        except OSError as error:
            raise DriverError(f"the kit's sleep failed: {error}") from error

    return sleep


def _arguments(args: dict[str, Any]) -> tuple[list[Any], dict[str, Any]]:
    """The positional and the keyword arguments of the method."""
    rest = dict(args)
    first = [rest.pop(name) for name in _PATH_ARGUMENTS if name in rest]
    named = {**rest.pop("body", {}), **rest.pop("query", {})}
    return first, named | rest


def _call(message: dict[str, Any], access: dict[str, list[str]]) -> dict[str, Any]:
    retries: list[dict[str, Any]] = []

    def on_retry(error: BeepyError, wait_s: float, next_try: int) -> None:
        heard = {name: value for name, value in _error(error).items() if name in ("type", "status", "code", "reason")}
        retries.append({**heard, "wait_s": wait_s, "next_try": next_try})

    try:
        given = message["client"]
        options = {name: given[key] for key, name in _CLIENT_OPTIONS.items() if key in given}
        client = Beepy(given["api_key"], base_url=message["base_url"], on_retry=on_retry, **options)
        client._http.sleep = _kit_sleep(message["kit_url"])
        method = _method(client, access.get(message["op"], ["no such op"]))
        if method is None:
            raise DriverError(f"no op {message['op']}")
        first, named = _arguments(message["args"])
        result = method(*first, **named)
    except Exception as error:
        problem = error.problem if isinstance(error, BeepyApiError) else None
        return {
            "ok": False,
            "error": _error(error),
            "extra_keys": list(problem.extra if problem else {}),
            "retries": retries,
        }
    replayed = {"replayed": result.replayed} if hasattr(result, "replayed") else {}
    extra_keys = list(getattr(result, "extra", {}))
    return {"ok": True, "result": _written(result), **replayed, "extra_keys": extra_keys, "retries": retries}


def _hello(access: dict[str, list[str]]) -> dict[str, Any]:
    client = Beepy("bpy_test_example")
    ops = [op for op, way in access.items() if _method(client, way) is not None]
    return {"sdk": "python", "version": __version__, "protocol": 1, "ops": ops}


def main() -> None:
    """Answers every line of standard input with one line."""
    access = _access()
    for line in sys.stdin:
        message = json.loads(line)
        answer = _hello(access) if message["cmd"] == "hello" else {"id": message["id"], **_call(message, access)}
        sys.stdout.write(json.dumps(answer) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
