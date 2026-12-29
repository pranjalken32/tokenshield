import os
from typing import Literal

from pydantic import AnyHttpUrl, BaseModel, Field, SecretStr, model_validator


class Settings(BaseModel):
    api_keys: tuple[SecretStr, ...] = Field(min_length=1, max_length=100)
    redis_url: SecretStr | None = None
    namespace: str = Field(default="tokenshield", pattern=r"^[a-zA-Z0-9_-]+$")
    model: str = Field(default="shield-chat", pattern=r"^[a-zA-Z0-9_.:/-]{1,100}$")
    primary: Literal["mock", "ollama", "openai"] = "mock"
    secondary: Literal["mock", "ollama", "openai"] | None = None
    upstream_url: AnyHttpUrl | None = None
    upstream_key: SecretStr | None = None
    upstream_model: str = "llama3.2"
    ollama_url: AnyHttpUrl = AnyHttpUrl("http://localhost:11434/v1")
    ollama_model: str = "llama3.2"
    provider_timeout: float = Field(default=10, gt=0, le=120)
    rpm: int = Field(default=120, ge=1, le=100_000)
    token_budget: int = Field(default=100_000, ge=1)
    cache_ttl: int = Field(default=900, ge=1, le=86_400)
    cache_limit: int = Field(default=64, ge=1, le=128)
    similarity: float = Field(default=0.92, ge=0.5, le=1)
    mock_delay_ms: int = Field(default=20, ge=0, le=5000)
    mock_primary_status: Literal[429, 500, 503] | None = None
    estimated_cost_per_million: float = Field(default=0, ge=0, allow_inf_nan=False)
    cloud: Literal["mock", "ollama", "openai"] | None = None
    route_threshold: float = Field(default=0.5, ge=0, le=1)
    embed_model: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9_.:/-]{1,100}$")
    firewall: bool = True
    firewall_threshold: float = Field(default=0.7, gt=0, le=1)

    @model_validator(mode="after")
    def validate_config(self) -> "Settings":
        for key in self.api_keys:
            secret = key.get_secret_value()
            if len(secret) < 24 or not secret.isascii() or not secret.isalnum():
                raise ValueError("API keys must have at least 24 ASCII letters or digits")
        if self.primary == self.secondary and self.primary != "mock":
            raise ValueError("use two distinct upstreams")
        if "openai" in (self.primary, self.secondary, self.cloud) and self.upstream_url is None:
            raise ValueError("set TOKENSHIELD_UPSTREAM_URL for the OpenAI-compatible provider")
        for url in (self.upstream_url, self.ollama_url):
            if url and (url.username or url.password or url.query or url.fragment):
                raise ValueError("upstream base URLs must not contain userinfo, queries, or fragments")
        if self.upstream_key and self.upstream_url and self.upstream_url.scheme != "https":
            raise ValueError("OpenAI-compatible provider credentials require HTTPS")
        return self

    @classmethod
    def from_env(cls) -> "Settings":
        data = {
            name: value
            for name in cls.model_fields
            if (value := os.environ.get(f"TOKENSHIELD_{name.upper()}"))
        }
        data["api_keys"] = tuple(data.get("api_keys", "").split(","))
        try:
            if "mock_primary_status" in data:
                data["mock_primary_status"] = int(data["mock_primary_status"])
            return cls.model_validate(data)
        except ValueError:
            raise RuntimeError("Invalid TokenShield configuration; review the README") from None
