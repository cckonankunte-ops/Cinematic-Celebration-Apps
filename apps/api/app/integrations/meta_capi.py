"""Meta Conversions API client (the only code that talks to Meta).

- Sends one event per request to ``https://graph.facebook.com/{version}/{pixel}/events``.
  The host is a constant; the version and pixel id are checked before the URL is built,
  so a bad settings value can never send the token anywhere else.
- The access token travels only in the HTTPS request body (or query for the read-only
  check), never in a log. Redirects are not followed.
- Timeout at most 10 seconds.
- ``classify`` decides, from the HTTP status or the network error alone, whether a
  failure is worth retrying. It is pure so it can be tested on its own.

Endpoint, body shape and ``test_event_code`` placement checked against Meta's
"Using the API" page on 4 Dec 2026. The read-only check (``GET /{pixel}?fields=id,name``)
uses fields listed in Meta's Ad Pixel reference.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal, Protocol

import httpx

from app.core.config import settings

GRAPH_HOST = "https://graph.facebook.com"
_VERSION = re.compile(r"^v\d+\.\d+$")
_PIXEL = re.compile(r"^\d{1,32}$")
_MAX_BODY = 8000

Outcome = Literal["sent", "retry", "failed"]


@dataclass(frozen=True)
class MetaResult:
    outcome: Outcome
    http_status: int | None  # None for a network error or timeout
    body: str  # raw text, cut short; the caller makes it safe before storing it


class MetaClient(Protocol):
    def send_event(
        self, *, pixel_id: str, event: dict, test_event_code: str | None
    ) -> MetaResult: ...

    def check_connection(self, *, pixel_id: str) -> MetaResult: ...


def classify(http_status: int | None, error: BaseException | None = None) -> Outcome:
    """2xx sent; network trouble, 408, 429 and 5xx retry; any other 4xx failed."""
    if error is not None or http_status is None:
        return "retry"
    if 200 <= http_status < 300:
        return "sent"
    if http_status in (408, 429) or http_status >= 500:
        return "retry"
    return "failed"


def _base_path(pixel_id: str) -> str:
    version = settings.META_GRAPH_API_VERSION
    if not _VERSION.match(version):
        raise ValueError("META_GRAPH_API_VERSION must look like v27.0.")
    if not _PIXEL.match(pixel_id):
        raise ValueError("The Pixel ID must be digits only.")
    return f"/{version}/{pixel_id}"


class HttpxMetaClient:
    def __init__(self, *, transport: httpx.BaseTransport | None = None) -> None:
        # Tests pass a fake transport; production uses the real network.
        self._transport = transport

    def _call(
        self, method: str, path: str, *, json: dict | None = None, params: dict | None = None
    ) -> MetaResult:
        timeout = min(float(settings.META_REQUEST_TIMEOUT_SECONDS), 10.0)
        try:
            with httpx.Client(
                base_url=GRAPH_HOST,
                timeout=timeout,
                transport=self._transport,
                follow_redirects=False,
            ) as client:
                response = client.request(method, path, json=json, params=params)
        except httpx.HTTPError as exc:
            return MetaResult(classify(None, exc), None, type(exc).__name__)
        return MetaResult(
            classify(response.status_code), response.status_code, response.text[:_MAX_BODY]
        )

    def send_event(
        self, *, pixel_id: str, event: dict, test_event_code: str | None
    ) -> MetaResult:
        body: dict = {"data": [event], "access_token": settings.META_CAPI_ACCESS_TOKEN}
        if test_event_code:
            body["test_event_code"] = test_event_code
        return self._call("POST", f"{_base_path(pixel_id)}/events", json=body)

    def check_connection(self, *, pixel_id: str) -> MetaResult:
        """Read the dataset's id and name: proves the token works, sends no event."""
        return self._call(
            "GET",
            _base_path(pixel_id),
            params={"fields": "id,name", "access_token": settings.META_CAPI_ACCESS_TOKEN},
        )


def get_meta_client() -> MetaClient:
    """The client the job and the admin check use; tests replace this."""
    return HttpxMetaClient()
