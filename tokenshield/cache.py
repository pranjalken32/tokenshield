import hashlib
import json
import math
import re
import struct
import time
from collections import defaultdict, deque
from collections.abc import Callable
from dataclasses import dataclass

from redis.asyncio import Redis
from redis.commands.search.field import NumericField, TagField, VectorField
from redis.commands.search.index_definition import IndexDefinition, IndexType
from redis.commands.search.query import Query
from redis.exceptions import ResponseError

from .models import ProviderResult

_WORD = re.compile(r"\w+")
_SAFETY_WORD = re.compile(r"\d|^(?:no|not|never|without|except|none|nobody|nothing|neither|nor)$")
_NUMBERS = {
    word: str(value)
    for value, word in enumerate(
        "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
        "fifteen sixteen seventeen eighteen nineteen twenty".split()
    )
}
_DIRECTION = re.compile(r"\bfrom (\w+) (?:to|into) (\w+)")
_CONVERSION = re.compile(r"^\W*(?:please )?(?:convert|translate|change|turn)\b")
_CONVERSION_PAIR = re.compile(r"(\w+) (?:to|into) (\w+)")


def _canonical(prompt: str) -> str:
    text = prompt.casefold().replace("\u2019", "'")
    text = re.sub(r"\bcan't\b|\bcannot\b", "can not", text)
    text = re.sub(r"\bwon't\b", "will not", text)
    return re.sub(r"n't\b", " not", text)


def _directions(text: str) -> list[str]:
    pairs = _DIRECTION.findall(text)
    if _CONVERSION.search(text):
        pairs += _CONVERSION_PAIR.findall(text)
    return sorted({f"{left}>{right}" for left, right in pairs})


def cosine(left: list[float], right: list[float]) -> float:
    denominator = math.sqrt(sum(v * v for v in left)) * math.sqrt(sum(v * v for v in right))
    return sum(a * b for a, b in zip(left, right, strict=True)) / denominator if denominator else 0


def _pack(vector: list[float]) -> bytes:
    return struct.pack(f"<{len(vector)}f", *vector)


def _signature(prompt: str) -> tuple[str, str, int]:
    text = _canonical(prompt)
    words = [_NUMBERS.get(word, word) for word in _WORD.findall(text)]
    digest = hashlib.sha256(prompt.encode()).hexdigest()
    safety = sorted(word for word in words if _SAFETY_WORD.search(word))
    guard = hashlib.sha256("\x00".join(safety + ["\x01"] + _directions(text)).encode()).hexdigest()[:16]
    return digest, guard, len(words)


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:16]


@dataclass(frozen=True)
class Entry:
    digest: str
    guard: str
    max_tokens: int
    expires: float
    result: dict
    provider: str
    vector: list[float] | None = None


class SemanticCache:
    def __init__(
        self,
        redis: Redis | None,
        namespace: str,
        ttl: int,
        limit: int,
        threshold: float,
        clock: Callable[[], float] = time.time,
    ):
        self.redis = redis
        self.namespace = namespace
        self.ttl = ttl
        self.limit = limit
        self.threshold = threshold
        self.clock = clock
        self.memory: dict[tuple[str, str], deque[Entry]] = defaultdict(lambda: deque(maxlen=self.limit))
        self.indexed: set[int] = set()

    def _key(self, tenant: str, model: str, max_tokens: int, digest: str) -> str:
        return f"{self.namespace}:cache:{tenant}:{_hash(model)}:{max_tokens}:{digest}"

    def _order(self, tenant: str, model: str) -> str:
        return f"{self.namespace}:cacheidx-order:{tenant}:{_hash(model)}"

    def _index(self, dim: int) -> str:
        return f"{self.namespace}:cacheidx:{dim}"

    async def _ensure_index(self, dim: int) -> None:
        if dim in self.indexed:
            return
        fields = [
            TagField("tenant"),
            TagField("model"),
            TagField("guard"),
            NumericField("max_tokens"),
            VectorField(
                "vec",
                "HNSW",
                {"TYPE": "FLOAT32", "DIM": dim, "DISTANCE_METRIC": "COSINE"},
            ),
        ]
        try:
            await self.redis.ft(self._index(dim)).create_index(
                fields,
                definition=IndexDefinition(prefix=[f"{self.namespace}:cache:"], index_type=IndexType.HASH),
            )
        except ResponseError as exc:
            if "already exists" not in str(exc).casefold():
                return
        self.indexed.add(dim)

    async def lookup(
        self,
        tenant: str,
        model: str,
        max_tokens: int,
        prompt: str,
        vector: list[float] | None = None,
    ) -> tuple[ProviderResult, str] | None:
        digest, guard, words = _signature(prompt)
        if self.redis is not None:
            return await self._lookup_redis(tenant, model, max_tokens, digest, guard, words, vector)
        return self._lookup_memory(tenant, model, max_tokens, digest, guard, words, vector)

    async def _lookup_redis(
        self,
        tenant: str,
        model: str,
        max_tokens: int,
        digest: str,
        guard: str,
        words: int,
        vector: list[float] | None,
    ) -> tuple[ProviderResult, str] | None:
        raw = await self.redis.hgetall(self._key(tenant, model, max_tokens, digest))
        if raw:
            return (
                ProviderResult.model_validate(json.loads(raw[b"result"])),
                raw[b"provider"].decode(),
            )
        if vector is None or words < 3:
            return None
        query = (
            Query(
                f"(@tenant:{{{tenant}}} @model:{{{_hash(model)}}} @guard:{{{guard}}} "
                f"@max_tokens:[{max_tokens} {max_tokens}])=>[KNN 1 @vec $vec AS dist]"
            )
            .return_fields("result", "provider", "dist")
            .dialect(2)
        )
        try:
            found = await self.redis.ft(self._index(len(vector))).search(query, {"vec": _pack(vector)})
        except ResponseError:
            return None
        if not found.docs:
            return None
        entry = found.docs[0]
        dist = entry.dist
        if isinstance(dist, bytes):
            dist = dist.decode()
        if 1 - float(dist) < self.threshold:
            return None
        provider = entry.provider
        if isinstance(provider, bytes):
            provider = provider.decode()
        return ProviderResult.model_validate(json.loads(entry.result)), provider

    def _lookup_memory(
        self,
        tenant: str,
        model: str,
        max_tokens: int,
        digest: str,
        guard: str,
        words: int,
        vector: list[float] | None,
    ) -> tuple[ProviderResult, str] | None:
        now = self.clock()
        best: Entry | None = None
        best_score = self.threshold
        for entry in self.memory.get((tenant, model), ()):
            if entry.expires <= now or entry.max_tokens != max_tokens:
                continue
            if entry.digest == digest:
                return ProviderResult.model_validate(entry.result), entry.provider
            if (
                vector is None
                or entry.vector is None
                or entry.guard != guard
                or words < 3
                or len(entry.vector) != len(vector)
            ):
                continue
            score = cosine(vector, entry.vector)
            if score >= best_score:
                best, best_score = entry, score
        return (ProviderResult.model_validate(best.result), best.provider) if best else None

    async def save(
        self,
        tenant: str,
        model: str,
        max_tokens: int,
        prompt: str,
        result: ProviderResult,
        provider: str,
        vector: list[float] | None = None,
    ) -> None:
        digest, guard, _ = _signature(prompt)
        if self.redis is not None:
            await self._save_redis(tenant, model, max_tokens, digest, guard, result, provider, vector)
            return
        self.memory[(tenant, model)].appendleft(
            Entry(digest, guard, max_tokens, self.clock() + self.ttl, result.model_dump(), provider, vector)
        )

    async def _save_redis(
        self,
        tenant: str,
        model: str,
        max_tokens: int,
        digest: str,
        guard: str,
        result: ProviderResult,
        provider: str,
        vector: list[float] | None,
    ) -> None:
        key = self._key(tenant, model, max_tokens, digest)
        order = self._order(tenant, model)
        mapping = {
            "tenant": tenant,
            "model": _hash(model),
            "max_tokens": max_tokens,
            "guard": guard,
            "result": json.dumps(result.model_dump()),
            "provider": provider,
        }
        if vector is not None:
            await self._ensure_index(len(vector))
            mapping["vec"] = _pack(vector)
        async with self.redis.pipeline(transaction=True) as pipe:
            pipe.hset(key, mapping=mapping).expire(key, self.ttl).lpush(order, key)
            await pipe.execute()
        overflow = await self.redis.lrange(order, self.limit, -1)
        async with self.redis.pipeline(transaction=True) as pipe:
            if overflow:
                pipe.delete(*overflow)
            pipe.ltrim(order, 0, self.limit - 1).expire(order, self.ttl)
            await pipe.execute()
