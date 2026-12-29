# TokenShield

A small self-hosted gateway that sits between your apps and your LLMs. Your apps talk to it like it's the OpenAI API, and it checks every prompt before anything goes out.

You can try the whole thing with the mock provider. No accounts, keys or model downloads needed.

## What it does

- **Injection firewall:** scores every user message against common jailbreak and injection patterns ("ignore previous instructions", fake system tags, DAN-style prompts) and blocks it before it reaches any provider.
- **PII redaction:** emails, phone numbers, card numbers, SSNs and API tokens get replaced with `[REDACTED_...]` before the prompt leaves.
- **Semantic cache:** prompts are embedded with Ollama (`nomic-embed-text`) and looked up in a Redis vector index, so "describe organic garden care basics" and "explain the basics of organic garden care" get the same cached answer.
- **Routing:** simple prompts stay on a local Ollama model, which costs nothing. Longer prompts with code or multi-step reasoning go to the cloud model, and if that call fails they fall back to local.
- **Limits and failover:** requests per minute and a daily token budget per key, plus a secondary provider if the primary is down.
- **Dashboards:** Prometheus metrics and a ready-made Grafana dashboard.

## How it works

```mermaid
flowchart LR
    Client["App / console"] --> Gateway["Auth + rate limit"]
    Gateway --> Firewall["Injection firewall"]
    Firewall -->|blocked| Client
    Firewall --> Redact["Redact PII"]
    Redact --> Cache{"Semantic cache"}
    Cache -->|hit| Client
    Cache -->|miss| Budget["Token budget"]
    Budget --> Router{"Complexity router"}
    Router -->|simple| Local["Local model (Ollama)"]
    Router -->|complex| Cloud["Cloud model"]
    Cloud -.->|fails| Local
    Local --> Client
    Cloud --> Client
    Cache --- Redis["Redis"]
    Budget --- Redis
    Gateway --> Prometheus --> Grafana
```

## Screenshots

![TokenShield console showing a cache HIT and the gateway counters](docs/images/console.png)

The console. That answer came straight from the cache, and the counters on top show redactions and blocked injections from earlier requests.

![Grafana dashboard for TokenShield](docs/images/grafana.png)

The Grafana dashboard after a few minutes of test traffic.

## Getting started

You need Docker with Compose v2.

```sh
cp .env.example .env
openssl rand -hex 32   # put this in TOKENSHIELD_API_KEYS
openssl rand -hex 32   # put this in GRAFANA_ADMIN_PASSWORD
docker compose up --build --wait
```

On Windows without openssl, this does the same in PowerShell:

```powershell
$b = New-Object byte[] 32; [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b); -join ($b | % { $_.ToString('x2') })
```

Then open:

- **Console:** <http://127.0.0.1:8000/>. Paste your gateway key and use the example buttons: send "Cached answer" twice to get a **HIT**, then try "PII redaction" and "Injection attempt" to see a redacted prompt and a blocked one.
- **Grafana:** <http://127.0.0.1:3000/>, user `admin` with the password from your `.env`. The **TokenShield Gateway** dashboard is already there.
- **Prometheus:** <http://127.0.0.1:9090/>

Or straight from the terminal:

```sh
set -a; . ./.env; set +a
curl -fsS http://127.0.0.1:8000/v1/chat/completions \
  -H "Authorization: Bearer ${TOKENSHIELD_API_KEYS%%,*}" \
  -H 'Content-Type: application/json' \
  -H 'X-TokenShield-Cache: allow' \
  -d '{"model":"shield-chat","messages":[{"role":"user","content":"Explain organic garden care basics"}]}'
```

Every response tells you what happened through headers: `X-TokenShield-Cache`, `-Provider`, `-Route`, `-Complexity`, `-Injection-Score`, `-Redactions` and `-Latency-Ms`.

### Using a real model

To run it against Ollama instead of the mock, pull the models and add this to your `.env`:

```sh
ollama pull qwen2.5:7b-instruct
ollama pull nomic-embed-text
```

```sh
TOKENSHIELD_PRIMARY=ollama
TOKENSHIELD_OLLAMA_MODEL=qwen2.5:7b-instruct
TOKENSHIELD_EMBED_MODEL=nomic-embed-text
TOKENSHIELD_CLOUD=mock
TOKENSHIELD_PROVIDER_TIMEOUT=120
```

`CLOUD=mock` lets you see the routing without sending anything outside. When you want a real cloud model, set `TOKENSHIELD_CLOUD=openai` and point `UPSTREAM_URL`, `UPSTREAM_MODEL` and `UPSTREAM_KEY` at any OpenAI-compatible API.

### Settings

Everything is configured with `TOKENSHIELD_` environment variables.

| Setting | What it does |
|---|---|
| `API_KEYS` | Comma-separated gateway keys. Each key gets its own cache and limits. |
| `PRIMARY`, `SECONDARY` | Providers to use: `mock`, `ollama` or `openai`. Secondary is the fallback. |
| `CLOUD`, `ROUTE_THRESHOLD` | Where complex prompts go, and how complex is "complex" (default 0.5). |
| `OLLAMA_URL`, `OLLAMA_MODEL` | Your Ollama server and model. |
| `UPSTREAM_URL`, `UPSTREAM_MODEL`, `UPSTREAM_KEY` | Any OpenAI-compatible API (keys need HTTPS). |
| `EMBED_MODEL` | Embedding model for the semantic cache. Leave it empty and only exact repeats are cached. |
| `SIMILARITY`, `CACHE_TTL`, `CACHE_LIMIT` | Cache match threshold (0.92), how long entries live (900 s) and how many per key (64). |
| `FIREWALL`, `FIREWALL_THRESHOLD` | Turn the injection firewall on/off and set the block score (0.7). |
| `RPM`, `TOKEN_BUDGET` | 120 requests a minute and 100k tokens a day per key. |
| `PROVIDER_TIMEOUT` | How long to wait for a model, in seconds (max 120). |
| `ESTIMATED_COST_PER_MILLION` | Your cost per million tokens, used for the "savings" number. |

## Limitations

- The firewall and the router are rule-based. The firewall catches the common tricks, but someone determined can still get past it.
- Redaction is regex-based, so it covers common formats, not everything.
- Caching is opt-in (`X-TokenShield-Cache: allow`) and only for short single-message prompts. Keep Redis private, since it holds cached answers and embeddings.

## Development

```sh
uv sync --locked
uv run pytest -v
uv run ruff check .
uv run ruff format --check .
```

To also run the Redis tests, point `TOKENSHIELD_TEST_REDIS_URL` at a throwaway Redis on database 0 (the vector index only works there).

There's also a small benchmark in `scripts/benchmark.py`. It measures cache hits and failover against a running stack:

```sh
docker compose run --rm -p 127.0.0.1:8001:8000 \
  -e TOKENSHIELD_PRIMARY=mock -e TOKENSHIELD_SECONDARY=mock \
  -e TOKENSHIELD_MOCK_PRIMARY_STATUS=429 -e TOKENSHIELD_NAMESPACE=bench_failover tokenshield

set -a; . ./.env; set +a
uv run python scripts/benchmark.py --url http://127.0.0.1:8000 --failover-url http://127.0.0.1:8001
```

## License

MIT. Redis and Grafana are AGPLv3, Prometheus is Apache-2.0.
