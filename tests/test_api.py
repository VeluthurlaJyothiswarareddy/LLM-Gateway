import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import AppConfig, Settings
from app.main import create_app

SETTINGS = Settings(
    base_url="https://gateway.test/v1",
    applications={
        "customer-support": AppConfig(route="small", api_key="key-support"),
        "document-summarizer": AppConfig(route="medium", api_key="key-docs"),
        "code-assistant": AppConfig(route="large", api_key="key-code"),
    },
)


def call(handler, application="customer-support", message="hi"):
    """Send one chat request; return the response and what the gateway received."""
    seen = []

    def record(request):
        seen.append(request)
        return handler(request)

    app = create_app(SETTINGS, httpx.MockTransport(record))
    with TestClient(app) as client:
        response = client.post(
            "/api/chat", json={"application": application, "message": message}
        )
    return response, seen


def ok(request):
    return httpx.Response(
        200,
        headers={
            "x-litellm-model-name": "azure/m",
            "x-litellm-response-cost": "3.8e-05",
            "x-litellm-attempted-fallbacks": "1",
        },
        json={
            "id": "1", "object": "chat.completion", "created": 1, "model": "m",
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": "hello"}}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
        },
    )


@pytest.mark.parametrize("name", SETTINGS.applications)
def test_each_application_uses_its_own_route_and_key(name):
    response, seen = call(ok, name)
    config = SETTINGS.applications[name]
    assert response.status_code == 200
    assert response.json()["answer"] == "hello"
    assert str(seen[0].url) == "https://gateway.test/v1/chat/completions"
    assert seen[0].headers["authorization"] == f"Bearer {config.api_key}"
    assert json.loads(seen[0].content)["model"] == config.route


@pytest.mark.parametrize(
    "upstream, expected", [(429, 429), (402, 402), (401, 502), (403, 502), (424, 502), (500, 502)]
)
def test_gateway_errors_are_mapped_and_not_retried(upstream, expected):
    response, seen = call(
        lambda r: httpx.Response(upstream, headers={"Retry-After": "17"}, json={"error": "x"})
    )
    assert response.status_code == expected
    assert len(seen) == 1
    if upstream == 429:
        assert response.headers["retry-after"] == "17"


@pytest.mark.parametrize("error, expected", [(httpx.ConnectError, 502), (httpx.ReadTimeout, 504)])
def test_network_failures(error, expected):
    def fail(request):
        raise error("down")

    assert call(fail)[0].status_code == expected


@pytest.mark.parametrize("application, message", [("unknown", "hi"), ("customer-support", "")])
def test_invalid_input_never_reaches_the_gateway(application, message):
    response, seen = call(ok, application, message)
    assert response.status_code == 422
    assert seen == []


def test_gateway_reason_is_logged(caplog):
    call(lambda r: httpx.Response(403, json={"error": "Gateway not enabled"}))
    assert "Gateway not enabled" in caplog.text


def test_azure_content_filter_is_a_client_error():
    body = {"error": {"code": "content_filter", "message": "filtered"}}
    assert call(lambda r: httpx.Response(400, json=body))[0].status_code == 400


def test_ui_is_served_and_offers_every_application():
    with TestClient(create_app(SETTINGS)) as client:
        page = client.get("/")
    assert page.status_code == 200
    for name in SETTINGS.applications:
        assert f'value="{name}"' in page.text


def test_litellm_budget_error_becomes_402():
    body = {"error": {"message": "Budget has been exceeded!", "type": "budget_exceeded", "code": "422"}}
    assert call(lambda r: httpx.Response(422, json=body))[0].status_code == 402


def test_reports_what_the_gateway_did():
    body = call(ok)[0].json()
    assert (body["model"], body["cost_usd"], body["fallback_used"]) == ("azure/m", 3.8e-05, True)


def test_missing_gateway_headers_are_tolerated():
    response, _ = call(lambda r: httpx.Response(200, json=ok(r).json()))
    body = response.json()
    assert response.status_code == 200
    assert (body["model"], body["cost_usd"], body["fallback_used"]) == (None, None, False)
