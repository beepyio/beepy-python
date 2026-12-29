# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Joystery Ltd
"""`api.txt` against the package, and against the names that all Beepy SDKs share."""

import ast
import itertools
import json
import os
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

import beepyio
from beepyio import testing
from scripts import api

BODY = "str | Mapping[str, Any] | Sequence[Any]"
PLAIN = {"string": "str", "integer": "int", "boolean": "bool", "any": "Any", "WaitEnd": "str"}
OPTIONS = {"idempotency_key": "str | None = None", "timeout": "float = 600.0"}


def test_the_file_is_fresh() -> None:
    assert api.FILE.read_text("utf-8").splitlines() == api.lines()


def test_every_exported_name_is_in_the_file() -> None:
    lines = api.lines()
    of_helper = [line.removeprefix("testing.") for line in lines if line.startswith("testing.")]
    assert {re.split(r"[.(:]", line)[0] for line in lines} == {*beepyio.__all__, "testing"}
    assert {re.split(r"[.(:]", line)[0] for line in of_helper} == set(testing.__all__)


def without_comment(made: ast.ClassDef) -> Iterator[str]:
    """The class itself, its methods, and what its `__init__` sets, where no text explains them."""
    if not ast.get_docstring(made):
        yield made.name
    for function in [node for node in made.body if isinstance(node, ast.FunctionDef)]:
        if not function.name.startswith("_") and not ast.get_docstring(function):
            yield f"{made.name}.{function.name}"
        if function.name == "__init__":
            for node, after in itertools.pairwise([*function.body, ast.Pass()]):
                if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Attribute):
                    name = node.targets[0].attr
                    if not name.startswith("_") and not isinstance(getattr(after, "value", None), ast.Constant):
                        yield f"{made.name}.{name}"


def test_every_public_name_has_a_comment() -> None:
    names = ("_client", "_errors", "_models", "_resources", "_webhook", "testing")
    files = [Path(beepyio.__file__).parent / f"{name}.py" for name in names]
    classes = [
        node for file in files for node in ast.parse(file.read_text("utf-8")).body if isinstance(node, ast.ClassDef)
    ]
    assert {made.name for made in classes} >= {*beepyio.__all__, "FakeBeepy", "SentRequest", "SignedEvent"}
    assert testing.signed_event.__doc__
    assert [name for made in classes for name in without_comment(made)] == []


class Kit:
    """The lines that the kit's description of the interface comes to in Python."""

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
        ours = [t for t in self.models["ours"] if "python" in t["languages"]]
        for owner in self.models["returned"] + ours:
            if not owner["fields"]:
                continue  # the class with the webhook check, which has a method and no field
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
            kind = "BeepyApiError" if error["type"] == "details" else base  # as its meaning says
            yield f"{name}({kind}{f', {also}' if also else ''})"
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
        if op["op"] == "approved_for":
            written = op["names"]["python"]["with_arguments"].removeprefix("approved_for(").removesuffix(")")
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
            elif arguments[argument].get("default"):
                by_place.append(f"{argument}: str = {arguments[argument]['default']!r}")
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

    def webhook(self, op: dict[str, Any]) -> Iterator[str]:
        """The one op that is not on the client: its class is made with arguments of its own."""
        types = {"string": "str", "seconds": "float", "raw body": "bytes | str", "map<string>": "Mapping[str, str]"}
        secret, tolerance = op["constructor"]
        made = f"Webhook({secret['name']}, {tolerance['name']}={tolerance['default']})"
        assert tolerance["names"]["python"] == made
        yield (
            f"Webhook({secret['name']}: {types[secret['type']]}, "
            f"{tolerance['name']}: {types[tolerance['type']]} = {tolerance['default']}) -> None"
        )
        assert op["names"]["python"]["signature"] == "Webhook(secret).verify(payload, headers)"
        arguments = ", ".join(f"{a['name']}: {types[a['type']]}" for a in op["arguments"])
        yield f"Webhook.verify({arguments}) -> {op['returns']['type']}"

    def helper(self) -> Iterator[str]:
        """The names of `beepyio.testing`."""
        about = self.interface["testing"]
        assert about["module"]["python"] == testing.__name__
        types = PLAIN | {
            "map<string>": "Mapping[str, str]",
            "map<any>": "Mapping[str, Any]",
            "SentRequest[]": "list[SentRequest]",
            "PostCreate[]": "list[dict[str, Any]]",  # as they were sent
            "AskCreate[]": "list[dict[str, Any]]",
        }

        def arguments(owner: dict[str, Any]) -> str:
            return ", ".join(f"{a['name']}: {types[a['type']]}" for a in owner["arguments"])

        fake = about["fake"]["type"]["python"]
        yield f"{about['fake']['make']['python']} -> None"
        yield f"{fake}.{about['fake']['client']['python']}: {self.interface['client']['type']['python']}"
        yield f"{fake}.{about['fake']['async_client']['python']}: {self.interface['client']['async']['python']['type']}"
        for line in about["script"]:
            yield f"{fake}.{line['python'].removesuffix('()')}({arguments(line)}) -> None"
        for read in about["reads"]:
            yield f"{fake}.{read['python']}: {types[read['type']]}"
        made, _ = about["signed_event"]["python"].split("(")
        yield f"{made}({arguments(about['signed_event'])}) -> SignedEvent"
        returned = PLAIN | {"map<string>": "dict[str, str]", "raw body": "bytes"}
        for kind in about["types"]:
            yield kind["name"]
            for field in kind["fields"]:
                hint = returned[field["type"]]
                optional = " | None" if field["optional"] and hint != "Any" else ""
                yield f"{kind['name']}.{field['name']}: {hint}{optional}"

    def lines(self) -> list[str]:
        ops = [
            line
            for op in self.interface["ops"]
            if op.get("on") != ["testing"]  # `helper` has them
            for line in (self.webhook(op) if op["op"] == "webhook.verify" else self.method(op))
        ]
        ours = [*self.client(), *ops]
        awaited = [self.with_await(line) for line in ours if line.startswith("Beepy")]
        helper = [f"testing.{line}" for line in self.helper()]
        return sorted([*self.types(), *self.errors(), *ours, *awaited, *helper])

    def with_await(self, line: str) -> str:
        """The same line for the client for `async` code: only the calls are awaited."""
        about = self.interface["client"]["async"]["python"]
        assert about["from_env"] == f"{about['type']}.from_env()"
        is_call = not line.startswith(("Beepy(", "Beepy.from_env("))
        return f"{about['type']}{(line.replace(' -> ', ' -> async ') if is_call else line).removeprefix('Beepy')}"


@pytest.mark.skipif("BEEPY_KIT_DIR" not in os.environ, reason="needs the kit")
def test_the_file_is_what_the_kit_describes() -> None:
    assert api.lines() == Kit(Path(os.environ["BEEPY_KIT_DIR"], "interface")).lines()
