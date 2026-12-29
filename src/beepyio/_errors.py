# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Joystery Ltd
"""What a call can fail with."""

from beepyio._models import Ask, Problem


class BeepyError(Exception):
    """The base of every error this package raises."""

    _ends_the_call = False  # true for one that a signal handler raised during a call: no other try, no longer wait


class BeepyConfigError(BeepyError, ValueError):
    """A bad option or argument. It is raised before any request is sent."""


class BeepyNetworkError(BeepyError):
    """No answer came from the API: a time-out, a dropped connection, a refused certificate, a redirect."""

    def __init__(self, url: str, reason: str) -> None:
        super().__init__(url, reason)
        self.url = url
        """The scheme and host of the API address."""
        self.reason = reason
        """`timeout`, `redirect`, or the short code or message of the platform."""

    def __str__(self) -> str:
        return f"no answer from {self.url}: {self.reason}"


class BeepyApiError(BeepyError):
    """The API answered with an error. Tell errors apart by `code`."""

    def __init__(
        self,
        status: int,
        code: str,
        problem: Problem | None = None,
        request_id: str | None = None,
        retry_after_s: int | None = None,
    ) -> None:
        super().__init__(status, code, problem, request_id, retry_after_s)
        self.status = status
        """The HTTP status."""
        self.code = code
        """The code of the problem, or `http_<status>` when the answer had none."""
        self.problem = problem
        """Everything the API said about the error."""
        self.request_id = request_id
        """Names this request when you contact support."""
        self.retry_after_s = retry_after_s
        """The seconds the API asks you to wait before another try."""

    def __str__(self) -> str:
        return self.code


class BeepyDetailsError(BeepyApiError):
    """The ask was made, but it does not show the `details` that were sent: they are missing, or not the same.

    A yes to it would be a yes to something else, so the SDK has cancelled it.
    """

    def __init__(self, status: int, code: str, request_id: str | None, ask: Ask) -> None:
        super().__init__(status, code, None, request_id)
        BeepyError.__init__(self, status, code, request_id, ask)  # a copy is made from these
        self.status = status
        """The HTTP status of the answer that made the ask."""
        self.code = code
        """`details_not_shown`."""
        self.request_id = request_id
        """Names the request that made the ask when you contact support."""
        self.ask = ask
        """The ask after the cancel. When it is still `pending`, the cancel failed and it may be open in Beepy."""


class BeepyWebhookError(BeepyError):
    """A webhook event did not pass the check: do not trust it, and answer the request with a `400`."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason
        """`missing_header`, `bad_timestamp`, `timestamp_out_of_tolerance`, `no_matching_signature`, `bad_secret` or
        `bad_payload`."""

    def __str__(self) -> str:
        return f"the webhook check failed: {self.reason}"
