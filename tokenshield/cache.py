import hashlib
import json
import math
import re
import time
from collections import Counter, defaultdict, deque
from collections.abc import Callable
from dataclasses import asdict, dataclass

from redis.asyncio import Redis

from .models import ProviderResult

_WORD = re.compile(r"\w+")
_SAFETY_WORD = re.compile(r"\d|^(?:no|not|never|without|don't|cannot|except)$", re.I)


def _words(text: str) -> Counter[str]:
    return Counter(_WORD.findall(text.casefold()))


def cosine(left: Counter[str], right: Counter[str]) -> float:
    denominator = math.sqrt(sum(v * v for v in left.values()) * sum(v * v for v in right.values()))
    return sum(n * right[word] for word, n in left.items()) / denominator if denominator else 0


@dataclass(frozen=True)
class Entry:
    max_tokens: int
    digest: str
    terms: dict[str, int]
    guard: list[str]
    expires: float
    result: dict
    provider: str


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
        self.memory: dict[str, deque[Entry]] = defaultdict(lambda: deque(maxlen=self.limit))

    def _key(self, tenant: str, model: str) -> str:
        return f"{self.namespace}:cache:{tenant}:{model}"

    @staticmethod
    def _signature(prompt: str) -> tuple[str, Counter[str], list[str]]:
        terms = _words(prompt)
        digest = hashlib.sha256(prompt.encode()).hexdigest()
        hashed = {word: hashlib.sha256(word.encode()).hexdigest() for word in terms}
        guard = sorted(hashed[word] for word in terms if _SAFETY_WORD.search(word))
        return digest, Counter({hashed[word]: count for word, count in terms.items()}), guard

    async def lookup(
        self,
        tenant: str,
        model: str,
        max_tokens: int,
        prompt: str,
    ) -> tuple[ProviderResult, str] | None:
        key = self._key(tenant, model)
        if self.redis is not None:
            entries = [Entry(**json.loads(raw)) for raw in await self.redis.lrange(key, 0, self.limit - 1)]
        else:
            entries = self.memory.get(key, ())
        digest, terms, guard = self._signature(prompt)
        best: Entry | None = None
        best_score = self.threshold
        now = self.clock()
        for entry in entries:
            if entry.expires <= now or entry.max_tokens != max_tokens:
                continue
            if entry.digest == digest:
                return ProviderResult.model_validate(entry.result), entry.provider
            if entry.guard != guard or len(terms) < 3:
                continue
            score = cosine(terms, Counter(entry.terms))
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
    ) -> None:
        key = self._key(tenant, model)
        digest, terms, guard = self._signature(prompt)
        entry = Entry(
            max_tokens,
            digest,
            dict(terms),
            guard,
            self.clock() + self.ttl,
            result.model_dump(),
            provider,
        )
        if self.redis is not None:
            async with self.redis.pipeline(transaction=True) as pipe:
                pipe.lpush(key, json.dumps(asdict(entry))).ltrim(key, 0, self.limit - 1).expire(key, self.ttl)
                await pipe.execute()
        else:
            self.memory[key].appendleft(entry)
