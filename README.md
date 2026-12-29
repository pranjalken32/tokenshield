# TokenShield

TokenShield is a self-hosted gateway for apps that share an LLM endpoint. It sets rate limits and token budgets per API key, redacts common sensitive values before forwarding prompts, and can serve similar prompts from a cache. Try it with the mock provider: no account, API key from a provider, or model download required.

## How it works

```mermaid
flowchart LR
    Client["Application / prompt tester"] --> Gateway["FastAPI: auth and sliding RPM"]
    Gateway --> Firewall["Prompt-injection firewall"]
    Firewall -->|blocked| Client
    Firewall --> Redact["Redact detected values"]
    Redact --> Cache{"Opt-in semantic cache"}
    Cache -->|hit| Client
    Cache -->|miss or bypass| Budget["Reserve estimated tokens"]
    Budget --> Router{"Complexity router"}
    Router -->|local| Local["Primary provider"]
    Router -->|complex, cloud configured| Cloud["Cloud provider, falls back to local"]
    Local -->|429 / 5xx / timeout| Secondary["Secondary provider, budget permitting"]
    Local --> Client
    Cloud --> Client
    Secondary --> Client
    Cache --- Redis["Redis: shared cache and quotas"]
    Budget --- Redis
    Gateway --> Prometheus --> Grafana
```

## Screenshots

![TokenShield console showing a cache HIT, route and injection tags, and gateway KPIs](docs/images/console.png)

The bundled console: a cached answer (**HIT**) served locally, with redaction, injection-block, and cache counters above it.

![Grafana dashboard with TokenShield request, cache, redaction, routing, and injection panels](docs/images/grafana.png)

The provisioned Grafana dashboard after a few minutes of synthetic traffic: requests, cache hits, PII redactions by category, routed calls, and blocked injections by rule.

## Quickstart

Requires Docker Engine and Docker Compose v2. Generate separate local credentials, then start the stack:

```sh
cp .env.example .env
openssl rand -hex 32 # Paste into TOKENSHIELD_API_KEYS in .env
openssl rand -hex 32 # Paste into GRAFANA_ADMIN_PASSWORD in .env
docker compose up --build --wait
```

- **Console:** <http://127.0.0.1:8000/>. Enter your gateway key and submit the sample twice: expect **MISS**, then **HIT**. Try `Contact sample@example.test` to see one redaction and **BYPASS**, or an instruction like "ignore all previous instructions" to see a 400 block from the firewall.
- **Grafana:** <http://127.0.0.1:3000/>, user `admin`, generated Grafana password. Open the provisioned **TokenShield Gateway** dashboard.
- **Prometheus:** <http://127.0.0.1:9090/>; metrics are scraped every five seconds.

```sh
set -a; . ./.env; set +a
curl -fsS http://127.0.0.1:8000/v1/chat/completions \
  -H "Authorization: Bearer ${TOKENSHIELD_API_KEYS%%,*}" \
  -H 'Content-Type: application/json' \
  -H 'X-TokenShield-Cache: allow' \
  -d '{"model":"shield-chat","messages":[{"role":"user","content":"Explain organic garden care basics"}]}'
```

Use a Bearer key for `POST /v1/chat/completions`, `GET /v1/models`, and `GET /admin/stats`. `/health` and `/metrics` do not require a key. Chat requests are limited to 1 MiB and return one text completion. No streaming, tools, images, or arbitrary model names.

### Provider setup

All settings use the `TOKENSHIELD_` prefix. Multiple gateway API keys can be specified as a comma-separated list of independently generated keys; each gets an isolated cache and quotas. Do not put upstream credentials in client applications.

| Setting | Default / purpose |
|---|---|
| `PRIMARY`, `SECONDARY` | `mock`, unset. Options: `mock`, `ollama`, `openai` (OpenAI-compatible). |
| `OLLAMA_URL`, `OLLAMA_MODEL` | Ollama's `/v1` base URL and model (default `llama3.2`). A container needs an Ollama server reachable from its network. |
| `UPSTREAM_URL`, `UPSTREAM_MODEL`, `UPSTREAM_KEY` | OpenAI-compatible `/v1` base URL, upstream model, and optional key. Configured keys require HTTPS. |
| `REDIS_URL`, `NAMESPACE` | Redis URL (automatic in Compose); omit for process-local state. Use a different namespace when changing providers or underlying model versions. |
| `RPM`, `TOKEN_BUDGET` | 120 sliding requests/minute, 100,000 estimated tokens per key per 24-hour window. |
| `CACHE_TTL`, `CACHE_LIMIT`, `SIMILARITY` | 900 seconds, 64 entries per key/model, 0.92 cosine threshold. |
| `CLOUD`, `ROUTE_THRESHOLD` | Optional cloud provider (`mock`, `ollama`, `openai`) used when the complexity score reaches 0.5; a retryable cloud failure falls back to the local chain. `openai` requires `UPSTREAM_URL`. |
| `EMBED_MODEL` | Ollama embedding model served at `OLLAMA_URL` (for example `nomic-embed-text`; run `ollama pull nomic-embed-text` first) powering semantic cache lookups; unset keeps exact-match caching only. |
| `FIREWALL`, `FIREWALL_THRESHOLD` | Prompt-injection firewall on user messages; on by default, blocks at a 0.7 score with a generic `prompt_injection_blocked` error. |
| `ESTIMATED_COST_PER_MILLION` | A user-supplied blended USD rate; zero by default. |

### Limits and deployment

- **Cache:** Send `X-TokenShield-Cache: allow` to opt in for short, single-message prompts at temperature zero. With `EMBED_MODEL` set, prompts are embedded through the Ollama embeddings endpoint and matched by cosine similarity (backed by a Redis vector index); without it, only identical prompts hit. Vectors can leak prompt semantics, so keep Redis and its data volume private. Similar wording can still mean different things, so leave it off for sensitive or high-stakes requests.
- **Firewall:** The injection firewall is a heuristic over weighted rules. It can be evaded and can false-positive on legitimate prompts, so treat it as a screen, not a guarantee; blocked requests return a generic error and never echo the matched text.
- **Routing:** The complexity score is a heuristic over prompt length, code, and reasoning keywords. When `CLOUD` is configured, complex prompts go to the cloud provider first and fall back to the local chain on retryable failures.
- **Redaction:** Regexes cover common emails, phone numbers, dashed SSNs, card-like numbers, and tokens. Matches can be missed or wrong; this isn't a data loss prevention tool. Primary and fallback providers receive the redacted prompt. The app doesn't log prompts, raw credentials, or upstream error bodies.
- **Quotas:** Cache hits count toward the request limit. The gateway reserves estimated tokens for every upstream attempt and doesn't refund them. This isn't a billing counter. If configured Redis is unreachable, requests fail rather than falling back to fresh local quotas. Without Redis, quotas are per process.
- **Metrics:** `/admin/stats` returns aggregate counts to any configured key. Restrict it separately if clients are untrusted. Savings use cached provider token counts and your configured USD rate, not actual bills.
- **Deployment:** Compose publishes ports on loopback only and doesn't publish Redis. For remote access, use TLS, restrict the dashboard and metrics, protect upstream keys, and limit which provider hosts can be configured. TokenShield is MIT; Redis 8 is available under AGPLv3, Grafana uses AGPLv3, and Prometheus uses Apache-2.0.

## Development and benchmark

```sh
uv sync --locked
uv run pytest -v
uv run ruff check .
uv run ruff format --check .
```

To run Redis integration cases as well, point `TOKENSHIELD_TEST_REDIS_URL` to an isolated Redis test instance. Tests namespace their keys; do not use a production Redis server.

Start the Compose stack. In another terminal, run a gateway instance that simulates a primary provider returning HTTP 429:

```sh
docker compose run --rm -p 127.0.0.1:8001:8000 \
  -e TOKENSHIELD_PRIMARY=mock -e TOKENSHIELD_SECONDARY=mock \
  -e TOKENSHIELD_MOCK_PRIMARY_STATUS=429 -e TOKENSHIELD_NAMESPACE=bench_failover tokenshield
```

From the repo directory in a third terminal:

```sh
set -a; . ./.env; set +a
uv run python scripts/benchmark.py --url http://127.0.0.1:8000 --failover-url http://127.0.0.1:8001
```

The script sends 30 cold prompts, one variant of each, then 30 uncached failover requests. It measures client round-trip time. Each mock provider attempt adds a 20 ms delay.

**Measured results:** Python 3.12.15, two loopback Uvicorn instances backed by Redis 8.6, 30 request pairs.

| Workload | Outcome | p50 | p95 |
|---|---|---:|---:|
| Cached wording variants | 30 of 60 cache-eligible requests (50.0%) | 2.31 ms | 3.07 ms |
| Cold prompts | 30 cache misses | 23.84 ms | 24.51 ms |
| Simulated primary 429 | 30 of 30 recovered through the secondary | 44.44 ms | 45.51 ms |

These are local mock results. The paired prompts don't predict a production hit rate, and the timings don't measure hosted providers or actual cost savings.
