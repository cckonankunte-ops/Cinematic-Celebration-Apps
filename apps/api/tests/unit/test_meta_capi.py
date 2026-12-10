"""Meta Conversions API client: classification and the HTTP request (no network)."""

from __future__ import annotations

import json

import httpx
import pytest

from app.core.config import settings
from app.integrations.meta_capi import GRAPH_HOST, HttpxMetaClient, classify

PIXEL = "1044754388639823"
TOKEN = "EAAtesttokenvalue1234567890abcdef"


@pytest.fixture(autouse=True)
def token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "META_CAPI_ACCESS_TOKEN", TOKEN)
    monkeypatch.setattr(settings, "META_GRAPH_API_VERSION", "v27.0")


def recording(status: int = 200, body: str = '{"events_received":1}', **headers: str):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, text=body, headers=headers)

    return HttpxMetaClient(transport=httpx.MockTransport(handler)), seen


# --- classify ---------------------------------------------------------------------------
@pytest.mark.parametrize("status", [200, 201, 204])
def test_2xx_is_sent(status: int) -> None:
    assert classify(status) == "sent"


@pytest.mark.parametrize("status", [408, 429, 500, 502, 503, 504])
def test_busy_or_server_errors_retry(status: int) -> None:
    assert classify(status) == "retry"


@pytest.mark.parametrize("status", [301, 400, 401, 403, 404, 422])
def test_other_answers_fail(status: int) -> None:
    assert classify(status) == "failed"


def test_network_errors_retry() -> None:
    assert classify(None) == "retry"
    assert classify(200, httpx.ReadTimeout("slow")) == "retry"


# --- send_event -------------------------------------------------------------------------
def test_send_posts_one_event_with_the_token_in_the_body() -> None:
    client, seen = recording()

    result = client.send_event(
        pixel_id=PIXEL, event={"event_name": "Lead"}, test_event_code=None
    )

    assert result.outcome == "sent" and result.http_status == 200
    (request,) = seen
    assert request.method == "POST"
    assert str(request.url) == f"{GRAPH_HOST}/v27.0/{PIXEL}/events"
    assert TOKEN not in str(request.url)
    body = json.loads(request.content)
    assert body == {"data": [{"event_name": "Lead"}], "access_token": TOKEN}


def test_send_includes_the_test_event_code_only_when_set() -> None:
    client, seen = recording()

    client.send_event(pixel_id=PIXEL, event={}, test_event_code="TEST123")
    client.send_event(pixel_id=PIXEL, event={}, test_event_code="")

    assert json.loads(seen[0].content)["test_event_code"] == "TEST123"
    assert "test_event_code" not in json.loads(seen[1].content)


def test_redirects_are_not_followed() -> None:
    client, seen = recording(302, "", location="https://evil.example/steal")

    result = client.send_event(pixel_id=PIXEL, event={}, test_event_code=None)

    assert len(seen) == 1 and result.outcome == "failed" and result.http_status == 302


def test_a_timeout_is_a_retry_with_no_status() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    client = HttpxMetaClient(transport=httpx.MockTransport(handler))

    result = client.send_event(pixel_id=PIXEL, event={}, test_event_code=None)

    assert result.outcome == "retry" and result.http_status is None
    assert result.body == "ReadTimeout"


def test_error_bodies_are_kept_short() -> None:
    client, _ = recording(400, "x" * 20000)

    result = client.send_event(pixel_id=PIXEL, event={}, test_event_code=None)

    assert result.outcome == "failed" and len(result.body) <= 8000


@pytest.mark.parametrize("pixel", ["", "abc", "123/../456", "1@evil.com", "1" * 33])
def test_a_bad_pixel_id_is_refused_before_any_request(pixel: str) -> None:
    client, seen = recording()

    with pytest.raises(ValueError):
        client.send_event(pixel_id=pixel, event={}, test_event_code=None)
    assert seen == []


@pytest.mark.parametrize("version", ["", "27.0", "v27", "v27.0/../x", "@evil.com"])
def test_a_bad_api_version_is_refused(
    monkeypatch: pytest.MonkeyPatch, version: str
) -> None:
    monkeypatch.setattr(settings, "META_GRAPH_API_VERSION", version)
    client, seen = recording()

    with pytest.raises(ValueError):
        client.send_event(pixel_id=PIXEL, event={}, test_event_code=None)
    assert seen == []


# --- check_connection -------------------------------------------------------------------
def test_check_connection_reads_id_and_name() -> None:
    client, seen = recording(200, '{"id":"1044754388639823","name":"Cinematic"}')

    result = client.check_connection(pixel_id=PIXEL)

    assert result.outcome == "sent"
    (request,) = seen
    assert request.method == "GET"
    assert request.url.path == f"/v27.0/{PIXEL}"
    assert request.url.params["fields"] == "id,name"
    assert request.url.host == "graph.facebook.com"
