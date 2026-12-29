import json
import os
import secrets
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from tokenshield.app import MAX_REQUEST_BYTES, create_app
from tokenshield.config import Settings
from tokenshield.pii import redact


@pytest.fixture(params=["memory", "redis"])
def storage(request):
    if request.param == "redis":
        return os.getenv("TOKENSHIELD_TEST_REDIS_URL") or pytest.skip("Redis integration URL not set")
    return None


def client_settings(**changes):
    keys = [secrets.token_hex(24), secrets.token_hex(24)]
    settings = Settings(
        api_keys=keys,
        namespace="test_" + uuid4().hex,
        mock_delay_ms=0,
        **changes,
    )
    return settings, [{"Authorization": "Bearer " + key} for key in keys]


def send(client, headers, prompt="Describe organic garden care basics", cache=True, **options):
    return client.post(
        "/v1/chat/completions",
        headers=headers | {"X-TokenShield-Cache": "allow" if cache else "off"},
        json={"model": "shield-chat", "messages": [{"role": "user", "content": prompt}]} | options,
    )


@pytest.mark.parametrize(
    ("example", "category"),
    [
        ("someone@example.test", "email"),
        ("+1 (202) 555-0107", "phone"),
        ("000-00-0000", "ssn"),
        ("0000 0000 0000 0000", "credit_card"),
        ("Bearer " + secrets.token_hex(24), "secret"),
        ("sk-" + secrets.token_hex(24), "secret"),
    ],
)
def test_redaction_categories(example, category):
    cleaned, counts = redact(f"Example: {example}")
    assert example not in cleaned
    assert cleaned == f"Example: [REDACTED_{category.upper()}]"
    assert counts == {category: 1}


def test_redaction_clean():
    assert redact("No contact information here.") == ("No contact information here.", {})


def test_empty_and_oversized_bodies_are_rejected():
    cfg, (key, _) = client_settings()
    with TestClient(create_app(cfg)) as client:
        empty = client.post("/v1/chat/completions", headers=key)
        assert empty.status_code == 422
        marker = b"synthetic " * (MAX_REQUEST_BYTES // 10 + 1)
        large = client.post("/v1/chat/completions", headers=key, content=marker)
        assert large.status_code == 413
        assert large.json()["error"]["code"] == "request_too_large"


EMBEDDINGS = {
    "describe organic garden care basics": [1.0, 0.0, 0.0],
    "describe organic garden basics care": [0.99, 0.14, 0.0],
    "describe organic garden care basics without soil": [1.0, 0.0, 0.0],
    "explain cloud infrastructure billing": [0.0, 1.0, 0.0],
}


def test_cache_hits_semantic_misses_and_tenant_isolation(storage):
    fail = {"on": False}

    def upstream(request):
        if fail["on"]:
            return httpx.Response(500)
        vector = EMBEDDINGS.get(json.loads(request.content)["input"].casefold())
        if vector is None or not request.url.path.endswith("/embeddings"):
            return httpx.Response(404)
        return httpx.Response(200, json={"data": [{"embedding": vector, "index": 0}]})

    config, (first, second) = client_settings(redis_url=storage, embed_model="test-embed")
    with TestClient(create_app(config, httpx.MockTransport(upstream))) as client:
        for key, prompt, outcome, expected_usage in [
            (first, "Describe organic garden care basics", "MISS", 10),
            (first, "Describe organic garden basics care", "HIT", 0),
            (second, "Describe organic garden care basics", "MISS", 10),
            (first, "Explain cloud infrastructure billing", "MISS", 10),
            (first, "Describe organic garden care basics without soil", "MISS", 10),
        ]:
            response = send(client, key, prompt)
            assert response.status_code == 200
            assert response.headers["X-TokenShield-Cache"] == outcome
            assert response.json()["usage"]["total_tokens"] == expected_usage
        fail["on"] = True
        for prompt, outcome, expected_usage in [
            ("Describe organic garden care basics", "HIT", 0),
            ("Recommend balcony container plants", "MISS", 10),
        ]:
            response = send(client, first, prompt)
            assert response.status_code == 200
            assert response.headers["X-TokenShield-Cache"] == outcome
            assert response.json()["usage"]["total_tokens"] == expected_usage
        response = send(client, first, cache=False)
        assert response.headers["X-TokenShield-Cache"] == "BYPASS"
        assert client.get("/health").json()["storage"] == ("redis" if storage else "memory")


def test_rate_limit_and_token_budget(storage):
    config, (first, second) = client_settings(redis_url=storage, rpm=2, token_budget=130)
    with TestClient(create_app(config)) as client:
        assert send(client, first, "Small prompt", max_tokens=32).status_code == 200
        assert send(client, first, "Small prompt", max_tokens=32).headers["X-TokenShield-Cache"] == "HIT"
        assert send(client, first).json()["error"]["code"] == "rate_limit"
        rejected = send(client, second, "Small prompt", max_tokens=256)
        assert rejected.status_code == 429
        assert rejected.json()["error"]["code"] == "token_budget"
        assert send(client, second, "Small prompt", max_tokens=32).status_code == 200


def test_api_metrics_auth_and_egress_redaction(storage):
    source = "anonymize@example.test"

    def upstream(request):
        body = json.loads(request.content)
        assert body["messages"] == [{"role": "user", "content": "Contact [REDACTED_EMAIL]"}]
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "Clean"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 4, "completion_tokens": 1, "total_tokens": 5},
            },
        )

    cfg, (key, _) = client_settings(
        redis_url=storage,
        primary="openai",
        upstream_url="https://provider.example.test/v1",
    )
    with TestClient(create_app(cfg, httpx.MockTransport(upstream))) as client:
        assert client.get("/").status_code == 200
        assert client.get("/admin/stats").status_code == 401
        assert client.get("/v1/models", headers=key).json()["data"][0]["id"] == "shield-chat"
        for _ in range(2):
            response = send(client, key, f"Contact {source}")
            assert response.status_code == 200
            assert response.headers["X-TokenShield-Redactions"] == "1"
            assert response.headers["X-TokenShield-Cache"] == "BYPASS"
        assert client.get("/admin/stats", headers=key).json()["pii_redactions"] == 2
        metrics = client.get("/metrics").text
        assert 'tokenshield_pii_redactions_total{category="email"} 2.0' in metrics
        assert "tokenshield_request_latency_seconds_bucket" in metrics
        assert "tokenshield_estimated_cost_saved_usd_total" in metrics
        assert source not in metrics
        malformed = send(client, key, stream=source)
        assert malformed.status_code == 422 and source not in malformed.text


@pytest.mark.parametrize("upstream_status", [429, 500, 503, "timeout"])
def test_failover_on_retryable_failure(upstream_status):
    def upstream(request):
        if upstream_status == "timeout":
            raise httpx.ReadTimeout("simulated timeout", request=request)
        return httpx.Response(upstream_status)

    cfg, (key, _) = client_settings(
        primary="openai",
        secondary="mock",
        upstream_url="https://provider.example.test/v1",
    )
    with TestClient(create_app(cfg, httpx.MockTransport(upstream))) as client:
        for _ in range(2):
            response = send(client, key)
            assert response.status_code == 200
            assert response.headers["X-TokenShield-Provider"] == "mock"
            assert response.headers["X-TokenShield-Attempts"] == "2"
            assert response.headers["X-TokenShield-Cache"] == "MISS"
        assert client.get("/admin/stats", headers=key).json()["failovers"] == 2


def test_nonretryable_error_and_budget_prevent_failover():
    for status, budget, code in [(400, 1000, "upstream_unavailable"), (429, 80, "token_budget")]:
        cfg, (key, _) = client_settings(
            primary="openai",
            secondary="mock",
            upstream_url="https://provider.example.test/v1",
            token_budget=budget,
        )
        route = httpx.MockTransport(lambda _: httpx.Response(status, text="private upstream details"))
        with TestClient(create_app(cfg, route)) as client:
            response = send(client, key, "a short prompt", max_tokens=32)
            assert response.json()["error"]["code"] == code
            assert "private upstream details" not in response.text
            assert client.get("/admin/stats", headers=key).json()["failovers"] == 0
