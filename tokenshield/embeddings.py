import math
from dataclasses import dataclass

import httpx


@dataclass(frozen=True)
class Embedder:
    base_url: str
    model: str

    async def embed(self, client: httpx.AsyncClient, text: str) -> list[float] | None:
        try:
            response = await client.post(
                self.base_url.rstrip("/") + "/embeddings",
                json={"model": self.model, "input": text},
                timeout=10,
            )
        except httpx.HTTPError:
            return None
        if not response.is_success:
            return None
        try:
            vector = response.json()["data"][0]["embedding"]
        except (ValueError, KeyError, IndexError, TypeError):
            return None
        if (
            not isinstance(vector, list)
            or not 1 <= len(vector) <= 8192
            or not all(isinstance(value, int | float) and math.isfinite(value) for value in vector)
        ):
            return None
        return [float(value) for value in vector]
