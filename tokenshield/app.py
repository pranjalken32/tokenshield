import hashlib
import secrets
import time
from collections import Counter
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

import httpx
from fastapi import Depends, FastAPI, Header, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Histogram, generate_latest
from prometheus_client import Counter as Metric
from redis.asyncio import Redis
from redis.exceptions import RedisError
from starlette.types import ASGIApp, Receive, Scope, Send

from .cache import SemanticCache
from .config import Settings
from .embeddings import Embedder
from .firewall import injection_score
from .models import ChatRequest, ProviderResult
from .pii import redact
from .providers import ProviderError, build_cloud, build_providers
from .ratelimit import Quotas
from .router import complexity

STATIC = Path(__file__).with_name("static")
MAX_REQUEST_BYTES = 1024 * 1024


def error(status: int, code: str) -> JSONResponse:
    return JSONResponse(
        {"error": {"type": code, "code": code, "message": code.replace("_", " ")}},
        status_code=status,
    )


class LimitChatBody:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] != "/v1/chat/completions" or scope["method"] != "POST":
            await self.app(scope, receive, send)
            return
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            if len(body) + len(message.get("body", b"")) > MAX_REQUEST_BYTES:
                await error(413, "request_too_large")(scope, receive, send)
                return
            body.extend(message.get("body", b""))
            if not message.get("more_body"):
                break

        async def replay():
            if body:
                original = bytes(body)
                body.clear()
                return {"type": "http.request", "body": original}
            return {"type": "http.request", "body": b""}

        await self.app(scope, replay, send)


class Rejected(Exception):
    def __init__(self, status: int, code: str):
        self.status, self.code = status, code


class Metrics:
    def __init__(self):
        self.registry = CollectorRegistry()
        self.requests = Metric(
            "tokenshield_requests_total", "Chat outcomes", ["outcome"], registry=self.registry
        )
        self.cache = Metric("tokenshield_cache_hits_total", "Cache hits", registry=self.registry)
        self.redactions = Metric(
            "tokenshield_pii_redactions_total",
            "Detected values redacted",
            ["category"],
            registry=self.registry,
        )
        self.failovers = Metric("tokenshield_failovers_total", "Failover attempts", registry=self.registry)
        self.latency = Histogram(
            "tokenshield_request_latency_seconds",
            "Chat duration",
            ["cache"],
            registry=self.registry,
        )
        self.savings = Metric(
            "tokenshield_estimated_cost_saved_usd",
            "Estimated avoided cost",
            registry=self.registry,
        )
        self.injections = Metric(
            "tokenshield_injection_blocked_total",
            "Blocked prompt injections",
            ["rule"],
            registry=self.registry,
        )
        self.routes = Metric(
            "tokenshield_routes_total",
            "Routed upstream calls",
            ["route"],
            registry=self.registry,
        )

    def stats(self) -> dict:
        values = {
            sample.labels["outcome"]: int(sample.value)
            for family in self.requests.collect()
            for sample in family.samples
            if sample.name.endswith("_total")
        }
        hits = self.cache.collect()[0].samples[0].value
        routes = {
            sample.labels["route"]: int(sample.value)
            for family in self.routes.collect()
            for sample in family.samples
            if sample.name.endswith("_total")
        }
        redactions = sum(
            sample.value
            for metric in self.redactions.collect()
            for sample in metric.samples
            if sample.name.endswith("_total")
        )
        return {
            "requests": sum(values.values()),
            "outcomes": values,
            "cache_hits": int(hits),
            "pii_redactions": int(redactions),
            "failovers": int(self.failovers.collect()[0].samples[0].value),
            "injections_blocked": values.get("blocked", 0),
            "routes": routes,
            "estimated_cost_saved_usd": self.savings.collect()[0].samples[0].value,
        }


def create_app(
    settings: Settings | None = None, transport: httpx.AsyncBaseTransport | None = None
) -> FastAPI:
    metrics = Metrics()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        config = settings or Settings.from_env()
        redis = (
            Redis.from_url(config.redis_url.get_secret_value(), socket_timeout=2, socket_connect_timeout=2)
            if config.redis_url
            else None
        )
        try:
            if redis is not None:
                await redis.ping()
            async with httpx.AsyncClient(
                timeout=config.provider_timeout,
                transport=transport,
                trust_env=False,
                follow_redirects=False,
            ) as client:
                app.state.config, app.state.redis, app.state.client = config, redis, client
                app.state.cache = SemanticCache(
                    redis,
                    config.namespace,
                    config.cache_ttl,
                    config.cache_limit,
                    config.similarity,
                )
                app.state.quota = Quotas(redis, config.namespace, config.rpm, config.token_budget)
                app.state.providers = build_providers(config)
                app.state.cloud = build_cloud(config)
                app.state.embedder = (
                    Embedder(str(config.ollama_url), config.embed_model) if config.embed_model else None
                )
                yield
        finally:
            if redis is not None:
                await redis.aclose()

    app = FastAPI(title="TokenShield", lifespan=lifespan)
    app.add_middleware(LimitChatBody)
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.exception_handler(Rejected)
    async def rejected_handler(request: Request, exc: Rejected) -> JSONResponse:
        return error(exc.status, exc.code)

    @app.exception_handler(RequestValidationError)
    async def validation_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
        return error(422, "invalid_request")

    @app.exception_handler(RedisError)
    async def redis_handler(request: Request, exc: RedisError) -> JSONResponse:
        return error(503, "storage_unavailable")

    def authorized(request: Request, authorization: str = Header(default="")) -> str:
        scheme, _, credential = authorization.partition(" ")
        if scheme.lower() != "bearer" or not credential.isascii() or len(credential) > 256:
            raise Rejected(401, "invalid_api_key")
        matched = False
        for key in request.app.state.config.api_keys:
            matched |= secrets.compare_digest(key.get_secret_value(), credential)
        if not matched:
            raise Rejected(401, "invalid_api_key")
        return hashlib.sha256(credential.encode()).hexdigest()

    @app.get("/", include_in_schema=False)
    async def console() -> FileResponse:
        return FileResponse(
            STATIC / "index.html",
            headers={
                "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; "
                "connect-src 'self'; base-uri 'none'; frame-ancestors 'none'",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
            },
        )

    @app.get("/health")
    async def health(request: Request) -> dict:
        redis = request.app.state.redis
        if redis is not None:
            await redis.ping()
        return {"status": "ok", "storage": "redis" if redis is not None else "memory"}

    @app.get("/metrics", include_in_schema=False)
    async def prometheus() -> Response:
        return Response(generate_latest(metrics.registry), headers={"Content-Type": CONTENT_TYPE_LATEST})

    @app.get("/admin/stats", dependencies=[Depends(authorized)])
    async def stats() -> JSONResponse:
        return JSONResponse(metrics.stats(), headers={"Cache-Control": "no-store"})

    @app.get("/v1/models", dependencies=[Depends(authorized)])
    async def models(request: Request) -> dict:
        return {
            "object": "list",
            "data": [
                {
                    "id": request.app.state.config.model,
                    "object": "model",
                    "created": 0,
                    "owned_by": "tokenshield",
                }
            ],
        }

    @app.post("/v1/chat/completions")
    async def complete(
        chat: ChatRequest,
        request: Request,
        tenant: str = Depends(authorized),
        x_tokenshield_cache: str = Header(default=""),
    ) -> JSONResponse:
        state = request.app.state
        start = time.perf_counter()
        cache_status = "BYPASS"
        outcome = "error"
        try:
            if chat.model != state.config.model:
                raise Rejected(404, "model_not_found")
            limit = await state.quota.reserve(tenant, request=True)
            if limit:
                outcome = limit
                raise Rejected(429, limit)
            injection = 0.0
            injection_rules: list[str] = []
            if state.config.firewall:
                for message in chat.messages:
                    if message.role != "user":
                        continue
                    score, matched = injection_score(message.content)
                    injection = max(injection, score)
                    injection_rules.extend(rule for rule in matched if rule not in injection_rules)
            if injection >= state.config.firewall_threshold:
                for rule in injection_rules:
                    metrics.injections.labels(rule).inc()
                outcome = "blocked"
                raise Rejected(400, "prompt_injection_blocked")
            counts: Counter[str] = Counter()
            safe_messages = []
            for message in chat.messages:
                content, detections = redact(message.content)
                counts.update(detections)
                safe_messages.append(message.model_copy(update={"content": content}))
            for category, count in counts.items():
                metrics.redactions.labels(category).inc(count)
            sanitized = chat.model_copy(update={"messages": safe_messages})
            cacheable = (
                x_tokenshield_cache == "allow"
                and not counts
                and chat.temperature == 0
                and len(chat.messages) == 1
                and chat.messages[0].role == "user"
                and len(chat.messages[0].content) <= 512
            )
            cx = complexity(sanitized)
            route = "cloud" if state.cloud and cx >= state.config.route_threshold else "local"
            providers = (state.cloud, *state.providers) if route == "cloud" else state.providers
            prompt = safe_messages[0].content
            vector = None
            if cacheable and state.embedder is not None:
                vector = await state.embedder.embed(state.client, prompt)
            cached = None
            if cacheable:
                cache_status = "MISS"
                cached = await state.cache.lookup(tenant, chat.model, chat.max_tokens, prompt, vector)
            attempts = 0
            if cached:
                result, provider_name = cached
                cache_status = "HIT"
                metrics.cache.inc()
                if result.usage:
                    metrics.savings.inc(
                        result.usage.total_tokens * state.config.estimated_cost_per_million / 1e6
                    )
            else:
                metrics.routes.labels(route).inc()
                result: ProviderResult | None = None
                for index, provider in enumerate(providers):
                    limit = await state.quota.reserve(tenant, sanitized.reserved_tokens)
                    if limit:
                        outcome = limit
                        raise Rejected(429, limit)
                    attempts += 1
                    if index:
                        metrics.failovers.inc()
                    try:
                        result = await provider.complete(state.client, sanitized)
                    except ProviderError as exc:
                        if not exc.retryable:
                            break
                    else:
                        provider_name = provider.name
                        break
                if result is None:
                    raise Rejected(502, "upstream_unavailable")
                if cacheable and attempts == 1 and not redact(result.choices[0].message.content)[1]:
                    await state.cache.save(
                        tenant, chat.model, chat.max_tokens, prompt, result, provider_name, vector
                    )
            outcome = "success"
            body = {
                "id": "chatcmpl-" + uuid4().hex,
                "object": "chat.completion",
                "created": int(time.time()),
                "model": chat.model,
                **result.model_dump(exclude_none=True),
            }
            if cached:
                body["usage"] = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
            return JSONResponse(
                body,
                headers={
                    "Cache-Control": "no-store",
                    "X-TokenShield-Cache": cache_status,
                    "X-TokenShield-Provider": provider_name,
                    "X-TokenShield-Route": route,
                    "X-TokenShield-Complexity": f"{cx:.2f}",
                    "X-TokenShield-Injection-Score": f"{injection:.2f}",
                    "X-TokenShield-Redactions": str(sum(counts.values())),
                    "X-TokenShield-Attempts": str(attempts),
                    "X-TokenShield-Latency-Ms": f"{(time.perf_counter() - start) * 1000:.2f}",
                },
            )
        finally:
            metrics.requests.labels(outcome).inc()
            metrics.latency.labels(cache_status.lower()).observe(time.perf_counter() - start)

    return app
