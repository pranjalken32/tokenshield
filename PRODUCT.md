# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users
Primary: people reviewing TokenShield as a showcase project (recruiters, hiring engineers, peers) who land on the GitHub README or run the stack locally and open the console for a few minutes to understand what the gateway does.
Secondary: developers trying the gateway locally, pasting a gateway key and sending test prompts to see caching, redaction, routing and injection blocking.

## Product Purpose
TokenShield is a self-hosted, OpenAI-compatible gateway that sits between apps and LLM providers. It enforces per-key rate limits and token budgets, redacts common sensitive values before prompts leave, blocks prompt-injection attempts, serves similar prompts from an embedding cache, and routes simple prompts to a local model while escalating complex ones to a cloud model. Success for the console: a reviewer understands each control within a minute and sees it work on a real request.

## Positioning
One small, self-hosted gateway that makes privacy (redaction, injection firewall) and cost controls (semantic cache, local-first routing, budgets) visible per request through response headers, live counters and a provisioned Grafana dashboard.

## Operating Context
Runs locally via Docker Compose (gateway, Redis, Prometheus, Grafana) with Ollama on the host. The console is a single static page served by the FastAPI app at `/`, under a strict CSP (`script-src 'self'`, `style-src 'self'`, no inline scripts or styles). Screenshots of the console and Grafana are embedded in the README.

## Capabilities and Constraints
- Console: gateway API key (password field), prompt textarea, opt-in approximate caching, send, refresh stats; response tags for cache status, provider, route + complexity, injection score, redactions, latency; KPI cards for requests, cache hits, redactions, failovers, injections blocked, estimated savings.
- Vanilla HTML/CSS/JS only (`tokenshield/static/`), no build step, no external fonts, CDNs or network assets (CSP `default-src 'none'`).
- The cloud provider is currently a mock; estimated savings are zero unless a cost rate is configured.
- Never display or persist the API key; never echo blocked prompt text.

## Brand Commitments
Name "TokenShield", "T" monogram mark, existing dark console look and mint accent. Copy is plain and factual.

## Evidence on Hand
Real local metrics from the running stack; README screenshots at `docs/images/console.png` and `docs/images/grafana.png`. No users, testimonials, benchmarks against hosted providers, or cost figures exist; do not invent them.

## Product Principles
1. Show, don't claim: every control is visible on a real request.
2. Privacy by default: nothing sensitive is shown, stored, or echoed.
3. Honest numbers: label estimates and mocks as such.
4. Small and self-hosted: no external dependencies in the UI.

## Accessibility & Inclusion
Target WCAG 2.2 AA: keyboard operable, visible focus, sufficient contrast on the dark theme, live regions for results.
