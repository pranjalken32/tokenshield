from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["system", "developer", "user", "assistant"]
    content: Annotated[str, StringConstraints(min_length=1, max_length=12_000)]

    @field_validator("content")
    @classmethod
    def unicode_content(cls, value: str) -> str:
        value.encode("utf-8")
        return value


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: Annotated[str, StringConstraints(min_length=1, max_length=100)]
    messages: list[Message] = Field(min_length=1, max_length=16)
    temperature: float = Field(default=0, ge=0, le=2)
    max_tokens: int = Field(default=256, ge=1, le=4096)
    stream: Literal[False] = False

    @property
    def reserved_tokens(self) -> int:
        return sum(len(m.content.encode("utf-8")) + 8 for m in self.messages) + self.max_tokens + 16


class CompletionMessage(BaseModel):
    role: Literal["assistant"]
    content: str = Field(max_length=32_000)


class Choice(BaseModel):
    index: Literal[0]
    message: CompletionMessage
    finish_reason: Literal["stop", "length", "content_filter"]


class Usage(BaseModel):
    prompt_tokens: int = Field(ge=0)
    completion_tokens: int = Field(ge=0)
    total_tokens: int = Field(ge=0)


class ProviderResult(BaseModel):
    choices: list[Choice] = Field(min_length=1, max_length=1)
    usage: Usage | None = None
