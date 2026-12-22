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
from beepyio._http import Http, header_text, headers_of, json_of, seconds
from beepyio._models import RawResponse
from beepyio._resources import Asks, Channels, Key, Posts, Runs
from beepyio._version import __version__

_BASE_URL = "https://api.beepy.io"
_THIS_COMPUTER = ("127.0.0.1", "localhost", "::1")
_USER_AGENT = f"beepy-sdk-python/{__version__} python/{sys.version_info.major}.{sys.version_info.minor}"


class Beepy:
    """The Beepy API with one key. It keeps no connection open, and threads may share it."""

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
        self._base_url, origin = _checked_url(base_url)
        http = Http(
            api_key=_checked_key(api_key),
            base_url=self._base_url,
            origin=origin,
            proxies=urlsplit(origin).hostname not in _THIS_COMPUTER,  # one could read the key: it may be plain HTTP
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
        api_key = os.environ.get("BEEPY_API_KEY", "")
        if not api_key.strip():
            raise BeepyConfigError("the environment variable BEEPY_API_KEY is not set")
        return cls(api_key, base_url=os.environ.get("BEEPY_API_URL", "").strip() or _BASE_URL)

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
            method,
            _checked_path(path),
            query=query,
            body=json,
            idempotency_key=None if idempotency_key is None else header_text("idempotency_key", idempotency_key),
            only_once=method not in ("GET", "DELETE") and idempotency_key is None,
        )
        return RawResponse(status=answer.status, headers=headers_of(answer), json=json_of(answer))

    def __repr__(self) -> str:
        return f"Beepy(base_url={self._base_url!r})"


def _checked_key(api_key: object) -> str:
    """The key without white space around it. No error here quotes it."""
    key = api_key.strip() if isinstance(api_key, str) else ""
    if not key:
        raise BeepyConfigError("api_key must be a text that is not empty")
    if any(not "!" <= character <= "~" for character in key):
        raise BeepyConfigError("api_key holds a character that an API key never has, such as a space or a line break")
    return key


def _checked_url(base_url: object) -> tuple[str, str]:
    """The API address without slashes at its end, and its scheme and host. No error here quotes it."""
    if not isinstance(base_url, str) or any(not "!" <= character <= "~" for character in base_url):
        raise BeepyConfigError("base_url is not a URL")
    try:
        url = urlsplit(base_url)
        host = url.hostname or ""
        host.encode("idna")
        usable = bool(host) and url.port != 0
    except ValueError:
        usable = False
    if not usable or url.scheme not in ("https", "http"):
        raise BeepyConfigError("base_url is not a URL that starts with https://")
    if "@" in url.netloc or "?" in base_url or "#" in base_url:
        raise BeepyConfigError("base_url must hold no user name, password, query or fragment")
    if url.scheme == "http" and host not in _THIS_COMPUTER:
        raise BeepyConfigError("base_url must use https; plain http is only for 127.0.0.1, localhost and [::1]")
    return base_url.rstrip("/"), f"{url.scheme}://{url.netloc}"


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
