<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/beepyio/beepy-python/main/.github/assets/beepy-python-banner-dark.svg">
    <img alt="beepy. and the Python logo, then the command pip install beepyio" src="https://raw.githubusercontent.com/beepyio/beepy-python/main/.github/assets/beepy-python-banner-light.svg" width="560">
  </picture>
</p>

<p align="center">
  <strong>Get a ping on your phone when your Python code needs you.</strong><br>
  Send posts and asks to yourself and your team in the Beepy mobile app.
</p>

<p align="center">
  <a href="https://pypi.org/project/beepyio/"><img alt="pypi version" src="https://img.shields.io/pypi/v/beepyio?label=pypi&color=264D83&style=flat-square&labelColor=13253D&cacheSeconds=21600"></a>
  <a href="https://github.com/beepyio/beepy-python/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/beepyio/beepy-python/actions/workflows/ci.yml/badge.svg?branch=main"></a>
  <a href="https://github.com/beepyio/beepy-python/blob/main/LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-545B65?style=flat-square&labelColor=13253D"></a>
</p>

<p align="center">
  <a href="https://docs.beepy.io/sdks/python">Docs</a> ·
  <a href="https://docs.beepy.io/api">API reference</a> ·
  <a href="https://app.beepy.io">Web dashboard</a> ·
  <a href="https://beepy.io/support">Support</a>
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/beepyio/beepy-python/main/.github/assets/beepy-sdk-ask-story-dark.png">
    <img alt="An ask in Beepy: Ship v2.4.1 to production? Approve: approved by Dana Whitfield after 42s, the deploy runs. Deny: denied by Dana Whitfield after 1m 5s, nothing is deployed." src="https://raw.githubusercontent.com/beepyio/beepy-python/main/.github/assets/beepy-sdk-ask-story-light.png" width="584">
  </picture>
</p>

## Install

```sh
pip install beepyio
```

You need Python 3.11 or newer and the **Beepy mobile app** on your phone ([App Store](https://apps.apple.com/app/beepy/id6846029689) · [Google Play](https://play.google.com/store/apps/details?id=io.beepy.app)). Certificate error on a Mac? Install `"beepyio[certifi]"` instead.

## API key

Make a key in the [web dashboard](https://app.beepy.io), in the channel's settings under **Credentials**. Keep it in the environment variable `BEEPY_API_KEY`, never in code. To send an ask and wait for its answer, the key needs the permissions `asks:write` and `own:read`.

```python
import os
from beepyio import Beepy, Webhook

beepy = Beepy.from_env()  # BEEPY_API_KEY
```

## First post

```python
post = beepy.posts.create(title="Deploy finished", text="api v2.4.1 is live")
```

It reaches your Beepy workspace, not your own app's users. To reach your app's own users, with their consent, there is [Beepy Connect](https://docs.beepy.io/connect). A key for several channels and no default channel also needs `channel_id`.

## Ask and wait for the answer

```python
result = beepy.asks.create_and_wait(
    title="Ship v2.4.1 to production?",
    kind="deploy",
    expires_in=600,
    questions=[{"key": "confirm", "options": [
        {"key": "approve", "label": "Approve", "recommended": True},
        {"key": "deny", "label": "Deny"},
    ]}],
    timeout=600,
)
if result.approved():
    ...  # deploy
```

Asks need a paid plan (Pro or higher).

`approved()` is true only for **Approve**. Deny, no answer, an expired or canceled ask: all false. A stand-in's answer and a test key's answer count too: check `answered_as` and `source` in `result.ask.answer` when they must not. An `idempotency_key` of your own belongs to one ask: a used one returns the old ask with its old answer.

Wait for an answer in a job or a script, not inside a web request.

### Show exactly what a yes starts

With `details` the ask shows what will run, letter for letter, and where. `approved_for()` is true only for a yes to exactly that:

```python
command = "./deploy.sh --env production"
where = "api-prod · /srv/api"

result = beepy.asks.create_and_wait(
    title="Deploy to production?",
    kind="deploy",
    expires_in=600,
    questions=[{"key": "confirm", "options": [
        {"key": "approve", "label": "Approve", "recommended": True},
        {"key": "deny", "label": "Deny"},
    ]}],
    details={
        "runs": command,
        "runs_kind": "command",
        "where": where,
        "changes": "2 tables",
        "permanent": False,
        "tied": True,
        "hidden_parts": 0,
    },
    timeout=600,
)
if result.approved_for(command, where):
    ...  # start exactly this command, once
```

- **Compare with what you are about to start**, right before you start it, not with what the ask holds. When the command has changed since, ask again, with the ID of the old ask in `replaces` of the `details`. The old ask then has `changed`, and `approved_for()` is false for it.
- **Every doubt is a no:** an ask without `details`, one more space, a `where` that only one side names.
- **`"tied": True` is your promise** that you start only what `runs` and `where` show, once. Beepy cannot check it, and the SDK does not know whether a yes was used before.
- **Hide secrets yourself:** put `…` in the place of each and count them in `hidden_parts`, then compare with that same text. Never hide what a shell acts on. Beepy refuses the keys it recognizes, but no filter finds every secret.
- `text` cannot be sent with `details`: Beepy writes it, for apps that do not show the details yet.

When Beepy does not show exactly the `details` you sent, for example an API that does not know them yet, `create` and `create_and_wait` cancel the ask and raise a `BeepyDetailsError` (its `code` is `details_not_shown`). Its `ask` is the ask after the cancel; if that is still `pending`, the cancel failed and the ask may be open in Beepy.

## Async code

In `async` code use `AsyncBeepy`: the same methods, with `await`. If you cancel a call, a post or an ask that is already on its way may still arrive.

```python
from beepyio import AsyncBeepy
from fastapi import FastAPI

app = FastAPI()
beepy = AsyncBeepy.from_env()  # BEEPY_API_KEY

@app.post("/orders")
async def new_order(product: str):
    ...  # save the order
    await beepy.posts.create(title="New order", text=product)
    return {"ok": True}
```

## Report a run

Report a job's progress, from start to end. Like asks, runs need a paid plan (Pro or higher). Use `run.id`, as here: a key for several channels cannot use the `run_key` in its place.

```python
run = beepy.runs.start(run_key="backup:2026-12-22", title="Nightly backup", step_count=3)
beepy.runs.update(run.id, step_index=2, step_label="Upload")
beepy.runs.end(run.id, result="succeeded")
```

## Check a webhook signature

Beepy signs every webhook event. Check the raw body before you parse it. An event can arrive more than once: skip a `webhook-id` you have already handled. Your web framework gives you both: `raw_body` is the body of the request in bytes, `headers` are its headers.

```python
event = Webhook(os.environ["BEEPY_WEBHOOK_SECRET"]).verify(raw_body, headers)  # raises BeepyWebhookError
```

## Errors and retries

Calls are tried up to 3 times with the same idempotency key when another try can help. A quota and other `4xx` errors come back at once. When the API sends no response, as after a timeout, the error is a `BeepyNetworkError`.

If you limit a job's time with `signal.alarm`, the error of your handler ends the call at once, and the call is not tried again.

```python
from beepyio import BeepyApiError

try:
    beepy.posts.create(title="Deploy finished")
except BeepyApiError as error:
    if error.code == "validation_failed" and error.problem:
        print(error.problem.errors)
    else:
        raise
```

## Test your code

Test your code with no network, no API key and no real wait. Give it `fake.client` and say what the person answers. For `AsyncBeepy`, give it `fake.async_client`.

```python
from beepyio.testing import FakeBeepy

def deploy(beepy, version):
    options = [{"key": "approve", "label": "Approve"}, {"key": "deny", "label": "Deny"}]
    ask = {"title": f"Ship {version}?", "questions": [{"key": "confirm", "options": options}]}
    return beepy.asks.create_and_wait(**ask).approved()

def test_approved():
    fake = FakeBeepy()
    fake.approve()
    assert deploy(fake.client, "v2.4.1")
    assert fake.sent_asks[0]["title"] == "Ship v2.4.1?"

def test_denied():
    fake = FakeBeepy()
    fake.deny()
    assert not deploy(fake.client, "v2.4.1")
    assert len(fake.sent_asks) == 1
```

An ask without an answer in the script fails the test. If your code catches that error, the last line of `test_denied` still reports it. A line of the script that no ask took is not reported, so check `fake.sent_asks` too. There are also `expire()`, `no_answer()`, `fail(status, code)` and `no_network()`.

To try the real API, use a test key (`bpy_test_…`) with `test_outcome`.

## Versions and support

Python 3.11, 3.12, 3.13, 3.14 and 3.15. An old version is dropped only in a minor release. While the version starts with 0, a minor release may also change a name; the changelog says when.

- **Docs:** [Python](https://docs.beepy.io/sdks/python) · [API reference](https://docs.beepy.io/api) · [Webhooks](https://docs.beepy.io/api/webhooks)
- **Help:** [Beepy support](https://beepy.io/support) for your account or delivery; [issues](https://github.com/beepyio/beepy-python/issues) for a bug in this SDK.
- **Security:** report problems privately, as [`SECURITY.md`](https://github.com/beepyio/beepy-python/blob/main/SECURITY.md) describes.
- **Privacy and terms:** [Privacy Policy](https://beepy.io/privacy) · [Terms of Service](https://beepy.io/terms)
- **License:** [MIT](https://github.com/beepyio/beepy-python/blob/main/LICENSE). The Beepy name and logos are trademarks of Joystery Ltd and are not covered by it. Python™ and the Python logo are trademarks of the Python Software Foundation. Beepy is not affiliated with the Python Software Foundation.
