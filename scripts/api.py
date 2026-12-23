# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Joystery Ltd
"""Writes the public names of the package to `api.txt`: `python scripts/api.py`.

Those of `beepyio.testing` have `testing.` in front.

With `--check` it writes nothing, and fails when the file is not what a fresh run would write.
"""

import dataclasses
import difflib
import inspect
import re
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import beepyio
from beepyio import testing

FILE = Path(__file__).parent.parent / "api.txt"


def _type(hint: Any) -> str:
    """A type as a caller writes it, without the modules it comes from."""
    return re.sub(r"(beepyio\.(_\w+|testing)|collections\.abc|typing)\.|~", "", inspect.formatannotation(hint))


def _call(function: Callable[..., Any]) -> str:
    """The arguments and the result, with `async` when the call is awaited. Arguments by name have no order: sorted."""
    signature = inspect.signature(function)
    by_place: list[str] = []
    by_name: list[str] = []
    for p in signature.parameters.values():
        if p.name == "self":
            continue
        default = "" if p.default is p.empty else f" = {p.default!r}"
        (by_name if p.kind is p.KEYWORD_ONLY else by_place).append(f"{p.name}: {_type(p.annotation)}{default}")
    arguments = by_place + (["*", *sorted(by_name)] if by_name else [])
    returns = signature.return_annotation
    is_async = "async " if inspect.iscoroutinefunction(function) else ""
    return f"({', '.join(arguments)})" + ("" if returns is signature.empty else f" -> {is_async}{_type(returns)}")


def _methods(name: str, thing: object) -> Iterator[str]:
    for method, function in inspect.getmembers(thing, callable):
        if not method.startswith("_"):
            yield f"{name}.{method}{_call(function)}"


def _lines_of(name: str, thing: Any) -> Iterator[str]:
    if inspect.isfunction(thing):
        yield f"{name}{_call(thing)}"
        return
    if issubclass(thing, Exception):
        yield f"{name}({', '.join(base.__name__ for base in thing.__bases__)})"
        if "__init__" in vars(thing):  # an error keeps each of its arguments as a field
            for p in inspect.signature(thing).parameters.values():
                yield f"{name}.{p.name}: {_type(p.annotation)}"
        return
    if dataclasses.is_dataclass(thing):
        yield name
        yield from (f"{name}.{field.name}: {_type(field.type)}" for field in dataclasses.fields(thing))
        yield from _methods(name, thing)
        return
    yield f"{name}{_call(thing)}"
    yield from _methods(name, thing)
    for field, value in inspect.getmembers(thing, lambda member: isinstance(member, property)):
        yield f"{name}.{field}: {_type(inspect.signature(value.fget).return_annotation)}"


def lines() -> list[str]:
    """Every public name with its type or its arguments."""
    found = [line for name in beepyio.__all__ for line in _lines_of(name, getattr(beepyio, name))]
    for client in (beepyio.Beepy, beepyio.AsyncBeepy):
        for resource, thing in vars(client("bpy_test_example")).items():
            if not resource.startswith("_"):
                found += _methods(f"{client.__name__}.{resource}", thing)
    for name in testing.__all__:
        found += _lines_of(f"testing.{name}", getattr(testing, name))
    return sorted(found)


def main() -> int:
    """Writes the file, or compares it."""
    fresh = lines()
    if "--check" not in sys.argv[1:]:
        FILE.write_text("\n".join(fresh) + "\n", "utf-8")
        return 0
    written = FILE.read_text("utf-8").splitlines() if FILE.exists() else []
    sys.stdout.writelines(f"{line}\n" for line in difflib.unified_diff(written, fresh, "api.txt", "now", lineterm=""))
    return int(written != fresh)


if __name__ == "__main__":
    sys.exit(main())
