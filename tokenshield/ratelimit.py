import time
from collections import defaultdict, deque
from collections.abc import Callable
from uuid import uuid4

from redis.asyncio import Redis

_WINDOW_MS = 60_000
_BUDGET_MS = 86_400_000

_RESERVE = """
local t = redis.call('TIME')
local now = tonumber(t[1]) * 1000 + math.floor(tonumber(t[2]) / 1000)
local rpm, amount, budget = tonumber(ARGV[1]), tonumber(ARGV[2]), tonumber(ARGV[3])
if rpm > 0 then
  redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now - 60000)
  if redis.call('ZCARD', KEYS[1]) >= rpm then return 1 end
end
if tonumber(redis.call('GET', KEYS[2]) or '0') + amount > budget then return 2 end
if rpm > 0 then
  redis.call('ZADD', KEYS[1], now, ARGV[4])
  redis.call('PEXPIRE', KEYS[1], 60000)
end
if amount > 0 then
  redis.call('INCRBY', KEYS[2], amount)
  if redis.call('PTTL', KEYS[2]) < 0 then redis.call('PEXPIRE', KEYS[2], 86400000) end
end
return 0
"""


class Quotas:
    def __init__(
        self,
        redis: Redis | None,
        namespace: str,
        rpm: int,
        budget: int,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.redis = redis
        self.namespace = namespace
        self.rpm = rpm
        self.budget = budget
        self.clock = clock
        self.requests: dict[str, deque[int]] = defaultdict(deque)
        self.spent: dict[str, tuple[int, int]] = {}

    async def reserve(self, tenant: str, amount: int = 0, *, request: bool = False) -> str | None:
        rpm = self.rpm if request else 0
        if self.redis is not None:
            key = f"{self.namespace}:quota:{{{tenant}}}"
            code = await self.redis.eval(
                _RESERVE,
                2,
                f"{key}:requests",
                f"{key}:tokens",
                rpm,
                amount,
                self.budget,
                uuid4().hex,
            )
            return {0: None, 1: "rate_limit", 2: "token_budget"}[code]
        now = int(self.clock() * 1000)
        times = self.requests[tenant]
        while times and times[0] <= now - _WINDOW_MS:
            times.popleft()
        if rpm and len(times) >= rpm:
            return "rate_limit"
        used, expiry = self.spent.get(tenant, (0, 0))
        if expiry <= now:
            used, expiry = 0, now + _BUDGET_MS
        if used + amount > self.budget:
            return "token_budget"
        if rpm:
            times.append(now)
        if amount:
            self.spent[tenant] = (used + amount, expiry)
        return None
