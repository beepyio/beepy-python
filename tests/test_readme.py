# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Joystery Ltd
"""The code blocks of the README, unchanged: they run against the mock API of the kit, and mypy accepts them."""

import base64
import hashlib
import hmac
import json
import os
import re
import subprocess
import sys
import time
import types
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from beepyio import BeepyApiError, BeepyDetailsError, WaitResult, WebhookEvent
from beepyio._version import __version__

FOLDER = Path(__file__).parent
KEY = "bpy_test_example"
SECRET = "whsec_" + base64.b64encode(b"example-key-not-a-real-one").decode()
UUID = {"match": "^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$"}
PARTS = re.findall(
    r"^##+ ([^\n]+)\n(?:(?!^##+ ).)*?^```python\n(.*?)^```$",
    (FOLDER.parent / "README.md").read_text("utf-8"),
    flags=re.MULTILINE | re.DOTALL,
)
BLOCKS = dict(PARTS)
ON_ITS_OWN = ("API key", "Async code", "Test your code")  # these make their client themselves
FASTAPI = """
from collections.abc import Callable
from typing import Any

class FastAPI:
    def post(self, path: str) -> Callable[[Callable[..., Any]], Callable[..., Any]]: ...
"""  # the part of FastAPI that the README uses, so that the tests need no web framework

needs_kit = pytest.mark.skipif("BEEPY_KIT_DIR" not in os.environ, reason="needs the kit")


def write(path: str, body: dict[str, Any], respond: dict[str, Any], **headers: Any) -> dict[str, Any]:
    """A `POST` that the mock expects, and its answer."""
    return {
        "request": {"method": "POST", "path": path, "headers": {"idempotency-key": UUID, **headers}, "json": body},
        "respond": respond,
    }


@contextmanager
def mock(timeline: list[dict[str, Any]]) -> Iterator[str]:
    """The address of a mock that expects exactly these requests."""
    command = ["node", str(FOLDER / "mock.mjs"), os.environ["BEEPY_KIT_DIR"]]
    call = {"timeline": timeline, "apiKey": KEY, "userAgent": f"beepy-sdk-python/{__version__}"}
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as process:  # noqa: S603
        assert process.stdin is not None
        assert process.stdout is not None
        process.stdin.write(json.dumps(call) + "\n")
        process.stdin.flush()
        yield json.loads(process.stdout.readline())
        process.stdin.close()
        assert json.loads(process.stdout.readline()) == []


def run(monkeypatch: pytest.MonkeyPatch, part: str, timeline: list[dict[str, Any]], **names: Any) -> dict[str, Any]:
    """Runs the block that makes the client and then the one of `part`, and gives the names they leave."""
    monkeypatch.setenv("BEEPY_API_KEY", KEY)
    monkeypatch.setenv("BEEPY_WEBHOOK_SECRET", SECRET)
    with mock(timeline) as url:
        monkeypatch.setenv("BEEPY_API_URL", url)
        for name in [part] if part in ON_ITS_OWN else ["API key", part]:
            exec(compile(BLOCKS[name], f"README.md, {name}", "exec"), names)  # noqa: S102  our own README
    return names


def test_every_block_is_tested() -> None:
    assert (FOLDER.parent / "README.md").read_text("utf-8").count("```python") == len(PARTS)
    assert list(BLOCKS) == [
        "API key",
        "First post",
        "Ask and wait for the answer",
        "Show exactly what a yes starts",
        "Async code",
        "Report a run",
        "Check a webhook signature",
        "Errors and retries",
        "Test your code",
    ]


@needs_kit
def test_first_post(monkeypatch: pytest.MonkeyPatch) -> None:
    body = {"title": "Deploy finished", "text": "api v2.4.1 is live"}
    timeline = [write("/v1/posts", body, {"status": 201, "fixture": "post-write-result.created"})]
    assert run(monkeypatch, "First post", timeline)["post"].id


@needs_kit
@pytest.mark.parametrize(("answer", "approved"), [("approve", True), ("deny", False)])
def test_ask_and_wait_for_the_answer(monkeypatch: pytest.MonkeyPatch, answer: str, approved: bool) -> None:
    ask = json.loads(Path(os.environ["BEEPY_KIT_DIR"], "fixtures", "ask.answered.json").read_text("utf-8"))
    given = ask["answer"] | {"answers": {"confirm": {"options": [answer]}}}
    options = [{"key": "approve", "label": "Approve", "recommended": True}, {"key": "deny", "label": "Deny"}]
    body = {
        "title": "Ship v2.4.1 to production?",
        "kind": "deploy",
        "expires_in": 600,
        "questions": [{"key": "confirm", "options": options}],
    }
    timeline = [
        write("/v1/asks", body, {"status": 201, "fixture": "ask.pending"}),
        {
            "request": {"method": "GET", "path": f"/v1/asks/{ask['id']}/wait"},
            "respond": {"status": 200, "json": ask | {"answer": given}},
        },
    ]
    result = run(monkeypatch, "Ask and wait for the answer", timeline)["result"]
    assert isinstance(result, WaitResult)
    assert (result.end, result.approved()) == ("answered", approved)


@needs_kit
@pytest.mark.parametrize(
    ("answer", "shows", "starts"), [("approve", True, True), ("deny", True, False), ("", False, False)]
)
def test_show_exactly_what_a_yes_starts(
    monkeypatch: pytest.MonkeyPatch, answer: str, shows: bool, starts: bool
) -> None:
    fixture = Path(os.environ["BEEPY_KIT_DIR"], "fixtures", "ask.answered-with-details.json")
    ask = json.loads(fixture.read_text("utf-8")) | {"title": "Deploy to production?"}
    given = ask["answer"] | {"answers": {"confirm": {"options": [answer]}}}
    pending = ask | {"status": "pending", "answer": None} | ({} if shows else {"details": None})
    sent = {
        "runs": "./deploy.sh --env production",
        "runs_kind": "command",
        "where": "api-prod · /srv/api",
        "changes": "2 tables",
        "permanent": False,
        "tied": True,
        "hidden_parts": 0,
    }
    options = [{"key": "approve", "label": "Approve", "recommended": True}, {"key": "deny", "label": "Deny"}]
    body = {
        "title": "Deploy to production?",
        "kind": "deploy",
        "expires_in": 600,
        "questions": [{"key": "confirm", "options": options}],
        "details": sent,
    }
    then = {"method": "GET", "path": f"/v1/asks/{ask['id']}/wait"}
    end = ask | {"answer": given}
    if not shows:  # as from an API that does not know the details yet
        then, end = {"method": "DELETE", "path": f"/v1/asks/{ask['id']}"}, pending | {"status": "cancelled"}
    timeline = [
        write("/v1/asks", body, {"status": 201, "json": pending}),
        {"request": then, "respond": {"status": 200, "json": end}},
    ]
    marked = BLOCKS["Show exactly what a yes starts"].replace("    ...  # start", "    started = True  # start")
    monkeypatch.setitem(BLOCKS, "Show exactly what a yes starts", marked)
    if shows:
        names = run(monkeypatch, "Show exactly what a yes starts", timeline)
        assert (names["result"].end, names.get("started", False)) == ("answered", starts)
    else:
        with pytest.raises(BeepyDetailsError) as caught:
            run(monkeypatch, "Show exactly what a yes starts", timeline)
        assert caught.value.ask.status == "cancelled"


@needs_kit
def test_async_code(monkeypatch: pytest.MonkeyPatch) -> None:
    class FastAPI:
        def post(self, path: str) -> Any:
            assert path == "/orders"
            return lambda route: route

    fastapi: Any = types.ModuleType("fastapi")
    fastapi.FastAPI = FastAPI
    monkeypatch.setitem(sys.modules, "fastapi", fastapi)
    body = {"title": "New order", "text": "Lamp"}
    timeline = [write("/v1/posts", body, {"status": 201, "fixture": "post-write-result.created"})]
    called = "\nimport asyncio\nanswer = asyncio.run(new_order('Lamp'))"
    monkeypatch.setitem(BLOCKS, "Async code", BLOCKS["Async code"] + called)
    assert run(monkeypatch, "Async code", timeline)["answer"] == {"ok": True}


@needs_kit
def test_report_a_run(monkeypatch: pytest.MonkeyPatch) -> None:
    run_id = json.loads(Path(os.environ["BEEPY_KIT_DIR"], "fixtures", "run.running.json").read_text("utf-8"))["id"]
    start = {"run_key": "backup:2026-12-22", "title": "Nightly backup", "step_count": 3}
    update = {"method": "PATCH", "path": f"/v1/runs/{run_id}", "json": {"step_index": 2, "step_label": "Upload"}}
    timeline = [
        write("/v1/runs", start, {"status": 201, "fixture": "run.running"}),
        {"request": update, "respond": {"status": 202}},
        write(f"/v1/runs/{run_id}/end", {"result": "succeeded"}, {"status": 200, "fixture": "run.succeeded"}),
    ]
    assert run(monkeypatch, "Report a run", timeline)["run"].id == run_id


@needs_kit
def test_check_a_webhook_signature(monkeypatch: pytest.MonkeyPatch) -> None:
    raw_body = b'{"type":"ask.answered","timestamp":"2026-12-03T04:22:40Z","data":{"ask":{"status":"answered"}}}'
    timestamp = str(int(time.time()))
    signed = b"msg_example." + timestamp.encode() + b"." + raw_body
    signature = base64.b64encode(hmac.digest(b"example-key-not-a-real-one", signed, hashlib.sha256)).decode()
    headers = {"Webhook-Id": "msg_example", "Webhook-Timestamp": timestamp, "Webhook-Signature": f"v1,{signature}"}
    event = run(monkeypatch, "Check a webhook signature", [], raw_body=raw_body, headers=headers)["event"]
    assert isinstance(event, WebhookEvent)
    assert (event.type, event.ask and event.ask.status) == ("ask.answered", "answered")


@needs_kit
def test_errors_and_retries(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    def answered(respond: dict[str, Any]) -> list[dict[str, Any]]:
        return [write("/v1/posts", {"title": "Deploy finished"}, respond)]

    run(monkeypatch, "Errors and retries", answered({"status": 201, "fixture": "post-write-result.created"}))
    assert capsys.readouterr().out == ""

    errors = [{"field": "title", "code": "too_long", "message": "Too long."}]
    problem = {"title": "Not valid.", "status": 422, "code": "validation_failed", "errors": errors}
    run(monkeypatch, "Errors and retries", answered({"status": 422, "problem": problem}))
    assert "too_long" in capsys.readouterr().out

    problem = {"title": "Not allowed.", "status": 403, "code": "missing_scope"}
    with pytest.raises(BeepyApiError, match="missing_scope"):
        run(monkeypatch, "Errors and retries", answered({"status": 403, "problem": problem}))


def pytest_says(folder: Path, code: str) -> str:
    """What pytest says about a file of tests."""
    (folder / "test_deploy.py").write_text(code, "utf-8")
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(folder)]
    return subprocess.run(command, capture_output=True, text=True, check=False, cwd=folder).stdout  # noqa: S603


def test_test_your_code(tmp_path: Path) -> None:
    said = pytest_says(tmp_path, BLOCKS["Test your code"])
    assert "2 passed" in said, said


# Code that takes every error as a no.
CARELESS = {
    "except": """
def deploy(beepy, version):
    try:
        return ask(beepy, version)
    except BaseException:
        return False
""",
    "thread": """
from concurrent.futures import ThreadPoolExecutor

def deploy(beepy, version):
    with ThreadPoolExecutor() as pool:
        asked = pool.submit(ask, beepy, version)
    return asked.exception() is None and asked.result()
""",
    "task": """
import asyncio

def deploy(beepy, version):
    async def main():
        asked = asyncio.create_task(asyncio.to_thread(ask, beepy, version))
        return (await asyncio.gather(asked, return_exceptions=True))[0] is True
    return asyncio.run(main())
""",
    "async client": """
import asyncio

def deploy(beepy, version):
    async def main():
        asked = asyncio.create_task(ask(beepy, version))
        await asyncio.wait([asked])
        return asked.exception() is None and asked.result()
    return asyncio.run(main())
""",
}


@pytest.mark.parametrize("way", CARELESS)
def test_the_last_line_reports_a_mistake_that_the_code_hides(tmp_path: Path, way: str) -> None:
    code = (
        BLOCKS["Test your code"]
        .replace("def deploy(", "def ask(")
        .replace("def test_approved", CARELESS[way] + "\ndef test_approved")
    )
    if way == "async client":
        code = code.replace("def ask(", "async def ask(").replace("fake.client", "fake.async_client")
        code = code.replace(
            "return beepy.asks.create_and_wait(**ask).approved()",
            "return (await beepy.asks.create_and_wait(**ask)).approved()",
        )
    said = pytest_says(tmp_path, code)
    assert "2 passed" in said, said
    forgotten = code.replace("    fake.deny()\n", "")
    said = pytest_says(tmp_path, forgotten)
    assert "1 failed, 1 passed" in said, said
    assert "Nobody was told how to answer" in said
    last_line = "    assert len(fake.sent_asks) == 1\n"
    assert last_line in forgotten
    assert "2 passed" in pytest_says(tmp_path, forgotten.replace(last_line, ""))  # without it nobody would hear


@pytest.mark.parametrize("part", BLOCKS)
def test_mypy_accepts_the_block(tmp_path: Path, part: str) -> None:
    script = tmp_path / "readme.py"
    given = "raw_body: bytes = b''\nheaders: dict[str, str] = {}\n"
    script.write_text(given + ("" if part in ON_ITS_OWN else BLOCKS["API key"]) + BLOCKS[part], "utf-8")
    (tmp_path / "fastapi.pyi").write_text(FASTAPI, "utf-8")
    # A route and a test have no types of their own, as is usual. What stands in them is checked all the same.
    is_untyped = part in ("Async code", "Test your code")
    options = [f"--allow-untyped-{what}" for what in ("defs", "calls")] if is_untyped else []
    options += ["--allow-incomplete-defs"] if is_untyped else []
    command = [sys.executable, "-m", "mypy", "--strict", *options, "--config-file=", str(script)]
    done = subprocess.run(command, capture_output=True, text=True, check=False)  # noqa: S603
    assert done.returncode == 0, done.stdout
