import asyncio

import pytest

from tokenshield.cache import SemanticCache, _signature
from tokenshield.models import ProviderResult
from tokenshield.ratelimit import Quotas


def test_memory_cache_ttl_settings_and_limit():
    async def scenario():
        clock = [0.0]
        cache = SemanticCache(None, "test", ttl=3, limit=1, threshold=0.9, clock=lambda: clock[0])
        result = ProviderResult.model_validate(
            {
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "result"},
                        "finish_reason": "stop",
                    }
                ],
            }
        )
        await cache.save("tenant", "model", 64, "first test prompt", result, "mock")
        assert await cache.lookup("tenant", "model", 32, "first test prompt") is None
        assert await cache.lookup("tenant", "model", 64, "first test prompt") == (result, "mock")
        await cache.save("tenant", "model", 32, "second test prompt", result, "mock")
        assert await cache.lookup("tenant", "model", 64, "first test prompt") is None
        clock[0] += 3
        assert await cache.lookup("tenant", "model", 32, "second test prompt") is None

    asyncio.run(scenario())


def test_memory_sliding_window_and_budget_expiry():
    async def scenario():
        clock = [0.0]
        quota = Quotas(None, "test", rpm=1, budget=100, clock=lambda: clock[0])
        assert await quota.reserve("tenant", request=True) is None
        assert await quota.reserve("tenant", 90) is None
        clock[0] += 59.999
        assert await quota.reserve("tenant", request=True) == "rate_limit"
        clock[0] += 0.001
        assert await quota.reserve("tenant", request=True) is None
        assert await quota.reserve("tenant", 11) == "token_budget"
        clock[0] = 86_400
        assert await quota.reserve("tenant", 100) is None

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("first", "second", "equal"),
    [
        ("Why can't I sleep after coffee?", "Why cannot I sleep after coffee?", True),
        ("Give me 3 ideas for a party", "Give me three ideas for a party", True),
        ("Explain the basics of organic garden care", "Describe organic garden care basics", True),
        (
            "List languages that use garbage collection",
            "List languages that don't use garbage collection",
            False,
        ),
        ("Convert Celsius to Fahrenheit", "Convert Fahrenheit to Celsius", False),
        (
            "How do I migrate from MySQL to PostgreSQL?",
            "How do I migrate from PostgreSQL to MySQL?",
            False,
        ),
    ],
)
def test_cache_guard_normalization(first, second, equal):
    assert (_signature(first)[1] == _signature(second)[1]) is equal
