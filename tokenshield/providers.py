import asyncio
from dataclasses import dataclass

import httpx
from pydantic import ValidationError

from .config import Settings
from .models import ChatRequest, ProviderResult


class ProviderError(Exception):
    def __init__(self, *, retryable: bool):
        self.retryable = retryable


@dataclass(frozen=True)
class Provider:
    name: str
    base_url: str = ""
    model: str = ""
    key: str | None = None
    mock_delay_ms: int = 0
    mock_status: int | None = None

    async def complete(self, client: httpx.AsyncClient, chat: ChatRequest) -> ProviderResult:
        if self.name == "mock":
            await asyncio.sleep(self.mock_delay_ms / 1000)
            if self.mock_status:
                raise ProviderError(retryable=True)
            return ProviderResult.model_validate(
                {
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": "TokenShield mock response."},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 6, "completion_tokens": 4, "total_tokens": 10},
                }
            )
        url = self.base_url.rstrip("/") + "/chat/completions"
        headers = {"Authorization": f"Bearer {self.key}"} if self.key else {}
        try:
            response = await client.post(url, json=chat.model_dump() | {"model": self.model}, headers=headers)
        except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError):
            raise ProviderError(retryable=True) from None
        if not response.is_success:
            raise ProviderError(retryable=response.status_code == 429 or response.status_code >= 500)
        try:
            return ProviderResult.model_validate(response.json())
        except (ValueError, ValidationError):
            raise ProviderError(retryable=False) from None


def _provider(name: str, settings: Settings, mock_status: int | None = None) -> Provider:
    if name == "mock":
        return Provider(name, mock_delay_ms=settings.mock_delay_ms, mock_status=mock_status)
    if name == "ollama":
        return Provider(name, str(settings.ollama_url), settings.ollama_model)
    key = settings.upstream_key.get_secret_value() if settings.upstream_key else None
    return Provider(name, str(settings.upstream_url), settings.upstream_model, key)


def build_providers(settings: Settings) -> tuple[Provider, ...]:
    names = [settings.primary, settings.secondary]
    return tuple(
        _provider(name, settings, settings.mock_primary_status if index == 0 else None)
        for index, name in enumerate(n for n in names if n is not None)
    )


def build_cloud(settings: Settings) -> Provider | None:
    return _provider(settings.cloud, settings) if settings.cloud else None
