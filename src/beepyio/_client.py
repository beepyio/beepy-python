# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Joystery Ltd
"""The client and its options."""

import os
import re
import sys
from collections.abc import Callable, Mapping
from typing import Any, Self
from urllib.parse import unquote, urlsplit

from beepyio._errors import BeepyConfigError, BeepyError
from beepyio._http import ApiKey, Http, header_text, headers_of, json_of, plain, seconds
from beepyio._models import RawResponse
from beepyio._resources import Asks, Channels, Key, Posts, Runs
from beepyio._version import __version__

_BASE_URL = "https://api.beepy.io"
_THIS_COMPUTER = ("127.0.0.1", "localhost", "::1")
_USER_AGENT = f"beepy-sdk-python/{__version__} python/{sys.version_info.major}.{sys.version_info.minor}"


class Beepy:
    """The Beepy API with one key. It keeps no connection open, and threads may share it.

    Every call blocks until its answer is there. In `async` code, call it with `asyncio.to_thread`.
    """

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = _BASE_URL,
        timeout: float = 15.0,
        max_tries: int = 3,
        user_agent: str | None = None,
        on_retry: Callable[[BeepyError, float, int], None] | None = None,
    ) -> None:
        """Makes a client.

        `api_key` is an API key from the web dashboard. Keep it out of your code: `from_env` reads it from the
        environment. `base_url` is the API address; only change it for tests. `timeout` is the time limit of one call in
        seconds, and `max_tries` how often a call is tried in all.
        `user_agent` is a product token that stands in front of the SDK's own. `on_retry` hears every retry before its
        wait: the error, the wait in seconds, and the number of the next try.
        """
        key = ApiKey(api_key)
        del api_key  # an error from here on may end up in a crash report that lists the variables
        self._base_url = ""  # the client can be printed from here on
        fault = _fault_of_url(base_url)
        if fault is not None:
            del base_url  # it may hold a password, or the key in the wrong place
            raise BeepyConfigError(fault)
        key.check()
        self._base_url = base_url.rstrip("/")
        url = urlsplit(base_url)
        http = Http(
            api_key=key,
            base_url=self._base_url,
            origin=f"{url.scheme}://{url.netloc}",
            proxies=url.hostname not in _THIS_COMPUTER,  # one could read the key: it may be plain HTTP
            user_agent=_USER_AGENT if user_agent is None else f"{header_text('user_agent', user_agent)} {_USER_AGENT}",
            timeout=seconds("timeout", timeout),
            max_tries=_checked_tries(max_tries),
            on_retry=on_retry,
        )
        self._http = http
        self.key = Key(http)
        """The key itself: what it may do, and how to revoke it."""
        self.posts = Posts(http)
        """Send, read, resolve and retract posts."""
        self.asks = Asks(http)
        """Send asks and wait for their answers."""
        self.runs = Runs(http)
        """Report the progress of a job."""
        self.channels = Channels(http)
        """The channels this key reaches."""

    @classmethod
    def from_env(cls) -> Self:
        """A client with the key in `BEEPY_API_KEY` and, when it is set, the API address in `BEEPY_API_URL`."""
        if not os.environ.get("BEEPY_API_KEY", "").strip():  # in no variable, for the same reason as in `__init__`
            raise BeepyConfigError("the environment variable BEEPY_API_KEY is not set")
        return cls(os.environ["BEEPY_API_KEY"], base_url=os.environ.get("BEEPY_API_URL", "").strip() or _BASE_URL)

    def request(
        self,
        method: str,
        path: str,
        query: Mapping[str, Any] | None = None,
        json: Any = None,
        idempotency_key: str | None = None,
    ) -> RawResponse:
        """Calls any operation of the API, also one that has no method here, with the same key, errors and time limit.

        `path` starts with `/v1/`, `query` holds what stands behind the `?`, and `json` is the body. A `GET` and a
        `DELETE` are tried again like every other call, and any other method only with an `idempotency_key`.
        """
        if not isinstance(method, str) or not re.fullmatch("[A-Z]+", method):
            raise BeepyConfigError("method must be an HTTP method in capital letters, such as GET")
        answer = self._http.call(
            plain(method),
            _checked_path(path),
            query=query,
            body=json,
            idempotency_key=None if idempotency_key is None else header_text("idempotency_key", idempotency_key),
            only_once=method not in ("GET", "DELETE") and idempotency_key is None,
        )
        return RawResponse(status=answer.status, headers=headers_of(answer), json=json_of(answer))

    def __repr__(self) -> str:
        return f"Beepy(base_url={self._base_url!r})"


def _fault_of_url(base_url: object) -> str | None:
    """What is wrong with an API address, if anything. It is not quoted."""
    if not isinstance(base_url, str) or any(not "!" <= character <= "~" for character in base_url):
        return "base_url is not a URL"
    try:
        url = urlsplit(base_url)
        host = url.hostname or ""
        host.encode("idna")
        usable = bool(host) and url.port != 0
    except ValueError:
        usable = False
    if not usable or url.scheme not in ("https", "http"):
        return "base_url is not a URL that starts with https://"
    if "@" in url.netloc or "?" in base_url or "#" in base_url:
        return "base_url must hold no user name, password, query or fragment"
    if url.scheme == "http" and host not in _THIS_COMPUTER:
        return "base_url must use https; plain http is only for 127.0.0.1, localhost and [::1]"
    return None


def _checked_path(path: object) -> str:
    """A path that stays under the API address, whatever a server or a proxy makes of it."""
    if not isinstance(path, str) or not path.startswith("/v1/"):
        raise BeepyConfigError("path must be a text that starts with /v1/")
    if any(not "!" <= character <= "~" or character in "?#\\" for character in path):
        raise BeepyConfigError("path holds a character that must be percent-encoded, or a query: use query for that")
    if any(unquote(part) in (".", "..") for part in path.split("/")):
        raise BeepyConfigError("path must have no part that is . or ..")
    return path


def _checked_tries(max_tries: object) -> int:
    """Below 1 counts as 1."""
    if isinstance(max_tries, bool) or not isinstance(max_tries, int):
        raise BeepyConfigError("max_tries must be a whole number")
    return max(1, max_tries)
