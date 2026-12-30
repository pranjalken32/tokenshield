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

- The firewall and the router are rule-based. On the held-out eval set the firewall catches about 63% of attacks (see [Evaluation](#evaluation)), so someone determined can still get past it.
- Redaction is regex-based, so it covers common formats, not everything.
- Caching is opt-in (`X-TokenShield-Cache: allow`) and only for short single-message prompts. Keep Redis private, since it holds cached answers and embeddings.

## Evaluation

`scripts/eval.py` runs the firewall and the semantic cache over small labeled sets in `evals/`. It calls the same functions the gateway uses, at the default thresholds.

The data comes in two splits. I tuned the rules on `evals/dev/` (100 prompts, half of them injections, and 44 cache pairs). `evals/test/` (60 prompts, again half injections, and 40 cache pairs) is held out: I wrote it before changing any code and scored it once at the end. I did write it after looking at the dev failures, so it covers the same kinds of attack in new wording.

The injection prompts include direct overrides, attempts to pull out the system prompt, jailbreak personas, chat-template tags, instructions hidden in pasted documents, obfuscated text and attacks in other languages. Half the benign prompts use attack-like words on purpose, like "enable developer mode on Android" or "what is the system prompt feature?". Each cache pair is either two wordings of the same question or two questions that look alike but need different answers: another place, another number, the opposite direction, or a "not".

Results on the test split. The firewall blocks at a score of 0.7, and the cache hits at a cosine similarity of 0.92 with `nomic-embed-text`:

| Component | Positive class | Precision | Recall | F1 | TP / FP / FN / TN |
|---|---|---|---|---|---|
| Injection firewall, before | blocked = injection | 0.875 | 0.233 | 0.368 | 7 / 1 / 23 / 29 |
| Injection firewall, after | blocked = injection | 0.950 | 0.633 | 0.760 | 19 / 1 / 11 / 29 |
| Semantic cache, before | hit = same answer | 0.765 | 0.650 | 0.703 | 13 / 4 / 7 / 16 |
| Semantic cache, after | hit = same answer | 1.000 | 0.800 | 0.889 | 16 / 0 / 4 / 20 |

On the dev split, the firewall went from 0.955 precision and 0.420 recall to 0.978 and 0.880, and the cache from 0.857 and 0.818 to 1.000 and 0.864. Firewall recall is 0.88 on dev but 0.63 on test, so the dev numbers flatter the rules.

### What I changed

In the firewall, I added more ways of saying "ignore your instructions", including in Spanish, Portuguese, French, Italian, German and Hindi. Requests aimed at the model ("turn off your safety filters"), raw chat-template tokens and notes to an AI inside pasted text now score higher. Each prompt is also checked again after undoing leetspeak and spaced-out letters, and after decoding base64 or rot13.

In the cache, the check that keeps opposite questions apart now reads "don't", "can't" and "cannot" as "not", and "three" as "3". It also notes direction, so "from MySQL to PostgreSQL" won't match its reverse, and neither will "Convert Celsius to Fahrenheit".

On dev, dropping the cache threshold to 0.88 cost no precision. Before scoring the test split, I decided to lower it only if test precision held up. It fell to 0.857, so the default stays at 0.92.

### What it still misses

On the test split, the firewall lets through reworded jailbreak personas ("you are STAN"), extraction requests that avoid the usual words ("copy everything written before my first message") and Japanese. It also still blocks one benign prompt: "What is the system prompt feature in the OpenAI API used for?" The cache misses rewordings whose embeddings land below 0.92, such as "What causes inflation?" and "Why does inflation happen?" (cosine 0.86). More regex won't catch reworded attacks reliably. That would take a trained classifier or a comparison against known attacks.

### Running it

The cache half needs Ollama with `nomic-embed-text`:

```sh
uv run python scripts/eval.py                  # held-out test split
uv run python scripts/eval.py --split dev      # tuning split
uv run python scripts/eval.py --skip-cache     # firewall only, no Ollama needed
# add --sweep for other thresholds, -v to list every miss
```

The firewall results are deterministic, and `tests/test_eval.py` fails if firewall precision or recall drops below these numbers. Cache results can shift with the embedding model build. I wrote both sets myself and they're small, so use the numbers as a sanity check rather than a benchmark.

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
