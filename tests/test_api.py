# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Joystery Ltd
"""`api.txt` against the package, and against the names that all Beepy SDKs share."""

import json
import os
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

import beepyio
from scripts import api

BODY = "str | Mapping[str, Any] | Sequence[Any]"
PLAIN = {"string": "str", "integer": "int", "boolean": "bool", "any": "Any", "WaitEnd": "str"}
OPTIONS = {"idempotency_key": "str | None = None", "timeout": "float = 600.0"}


def test_the_file_is_fresh() -> None:
    assert api.FILE.read_text("utf-8").splitlines() == api.lines()


def test_every_exported_name_is_in_the_file() -> None:
    assert {re.split(r"[.(:]", line)[0] for line in api.lines()} == set(beepyio.__all__)


class Kit:
    """The lines that the kit's description of the interface comes to in Python, without the webhook names for now."""

    def __init__(self, folder: Path) -> None:
        self.interface = json.loads((folder / "interface.json").read_text("utf-8"))
        self.models = json.loads((folder / "models.json").read_text("utf-8"))
        self.texts = PLAIN | {values["name"]: "str" for values in self.models["lists"]}
        self.requests = {t["name"]: {f["name"]: f for f in t["fields"]} for t in self.models["request"]["types"]}

    def type(self, name: str) -> str:
        """The type of a field that is returned."""
        if name.endswith("[]"):
            return f"list[{self.type(name[:-2])}]"
        if inner := re.fullmatch("map<(.+)>", name):
            return f"dict[str, {self.texts.get(inner[1], inner[1])}]"
        return self.texts.get(name, name)

    def given(self, name: str) -> str:
        """The type of an argument: wider than what is returned, and objects are plain dicts."""
        if name.endswith("[]"):
            return f"Sequence[{self.given(name[:-2])}]"
        return BODY if name == "any" else self.texts.get(name, "Mapping[str, Any]")

    def fields(self, owner: dict[str, Any]) -> Iterator[str]:
        for field in owner["fields"]:
            hint = self.type(field["type"])
            optional = " | None" if field["optional"] and hint != "Any" else ""
            yield f"{owner['python']}.{field['name']}: {hint}{optional}"

    def types(self) -> Iterator[str]:
        ours = [t for t in self.models["ours"] if "python" in t["languages"] and not t["name"].startswith("Webhook")]
        for owner in self.models["returned"] + ours:
            yield owner["name"]
            yield from self.fields(owner | {"python": owner["name"]})
            if owner.get("extra"):
                yield f"{owner['name']}.extra: dict[str, Any]"
            if owner.get("replayed"):
                yield f"{owner['name']}.replayed: bool"

    def errors(self) -> Iterator[str]:
        base = self.interface["errors"]["base"]["python"]
        yield f"{base}(Exception)"
        for error in self.interface["errors"]["types"]:
            name, also = re.fullmatch(r"(\w+)(?: \(also a (\w+)\))?", error["python"]).groups()  # type: ignore[union-attr]
            if error["type"] != "webhook":
                yield f"{name}({base}{f', {also}' if also else ''})"
                yield from self.fields(error | {"python": name})

    def client(self) -> Iterator[str]:
        types = {
            "base_url": "str",
            "timeout": "float",
            "max_tries": "int",
            "user_agent": "str | None",
            "on_retry": "Callable[[BeepyError, float, int], None] | None",
        }
        options = {o["name"]: o for o in self.interface["client"]["options"] if o["python"]}
        assert options.pop("api_key")["python"] == "api_key (first argument)"
        defaults = {name: float(o["default_s"]) if "default_s" in o else o["default"] for name, o in options.items()}
        named = [f"{name}: {types[name]} = {default!r}" for name, default in sorted(defaults.items())]
        yield f"Beepy(api_key: str, *, {', '.join(named)}) -> None"
        yield self.interface["client"]["from_env"]["python"] + " -> Self"

    def method(self, op: dict[str, Any]) -> Iterator[str]:
        name, written = re.fullmatch(r"([\w.]+)\((.*)\)", op["names"]["python"]["signature"].split(" · ")[0]).groups()  # type: ignore[union-attr]
        arguments = {a["name"]: a for a in op["arguments"]}
        by_place, by_name = [], []
        if op["op"] == "approved":
            by_place = [f"{a['name']}: {self.type(a['type'])} = {a['default']!r}" for a in op["arguments"]]
        for part in [p for p in written.split(", ") if p]:
            argument = part.split("=")[0]
            if part == "…":
                body = next(a for a in op["arguments"] if a["in"] in ("body", "query"))
                fields = self.requests[body["type"]]
                by_name += [f"{n}: {self.given(fields[n]['type'])}" for n in body["required"]]
                by_name += [f"{n}: {self.given(fields[n]['type'])} | None = None" for n in body["optional"]]
                by_name += [f"{o}: {OPTIONS[o]}" for o in op["options"]]
            elif argument == "ask":
                by_place.append("ask: Ask | str")  # as the note of the op says
            elif argument == "timeout":
                by_place += [] if by_name else [f"timeout: {OPTIONS['timeout']}"]
            else:
                kind = arguments[argument]["type"]
                hint = {"any": "Any", "map<any>": "Mapping[str, Any] | None"}.get(kind, self.given(kind))
                default = "" if arguments[argument]["required"] else " = None"
                by_place.append(f"{argument}: {hint}{' | None' if default and hint == 'str' else ''}{default}")
        returns = op["returns"]["type"] and self.type(op["returns"]["type"])
        returns = f"Page[{op['returns']['of']}]" if returns == "Page" else returns
        call = ", ".join(by_place + (["*", *sorted(by_name)] if by_name else []))
        for start in op.get("on", ["Beepy"]):
            yield f"{start}.{name.removeprefix('ask.')}({call}) -> {returns}"

    def lines(self) -> list[str]:
        ops = [line for op in self.interface["ops"] if op["op"] != "webhook.verify" for line in self.method(op)]
        return sorted([*self.types(), *self.errors(), *self.client(), *ops])


@pytest.mark.skipif("BEEPY_KIT_DIR" not in os.environ, reason="needs the kit")
def test_the_file_is_what_the_kit_describes() -> None:
    assert api.lines() == Kit(Path(os.environ["BEEPY_KIT_DIR"], "interface")).lines()
