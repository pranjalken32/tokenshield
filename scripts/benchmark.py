import argparse
import math
import os
import statistics
import time
from collections import defaultdict

import httpx


def measure(client, model, prompt, cache):
    start = time.perf_counter()
    response = client.post(
        "/v1/chat/completions",
        headers={"X-TokenShield-Cache": "allow" if cache else "off"},
        json={
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": 32,
        },
    )
    response.raise_for_status()
    return response.headers, (time.perf_counter() - start) * 1000


def summarize(label, times):
    p95 = sorted(times)[math.ceil(len(times) * 0.95) - 1]
    print(f"{label}: n={len(times)}, p50={statistics.median(times):.2f} ms, p95={p95:.2f} ms")


def main():
    parser = argparse.ArgumentParser(
        description="Benchmark the demo gateway against deterministic mocked providers"
    )
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--failover-url", required=True)
    parser.add_argument("--pairs", type=int, default=30)
    args = parser.parse_args()
    if not 1 <= args.pairs <= 100:
        parser.error("--pairs must be between 1 and 100")
    if not (key := os.getenv("TOKENSHIELD_API_KEYS", "").split(",")[0]):
        parser.error("set TOKENSHIELD_API_KEYS to the configured demo key")
    options = {"headers": {"Authorization": "Bearer " + key}, "timeout": 15, "trust_env": False}
    results = defaultdict(list)
    run = str(time.time_ns()).translate(str.maketrans("0123456789", "abcdefghij"))
    with httpx.Client(base_url=args.url, **options) as client:
        health = client.get("/health")
        health.raise_for_status()
        model = client.get("/v1/models").raise_for_status().json()["data"][0]["id"]
        for index in range(args.pairs):
            prompt = f"Explain organic garden care basics experiment{run} case{index}"
            headers, elapsed = measure(client, model, prompt, True)
            results[headers["X-TokenShield-Cache"]].append(elapsed)
            headers, elapsed = measure(
                client,
                model,
                f"Explain basics of organic garden care experiment{run} case{index}",
                True,
            )
            results[headers["X-TokenShield-Cache"]].append(elapsed)
    if len(results["HIT"]) != args.pairs or len(results["MISS"]) != args.pairs:
        raise SystemExit(f"Expected equal hits/misses; observed { {k: len(v) for k, v in results.items()} }")
    print(f"Cache backend: {health.json()['storage']}")
    hits, total = len(results["HIT"]), 2 * args.pairs
    print(f"Semantic cache hit rate: {hits}/{total} ({100 * hits / total:.1f}%)")
    summarize("Cached", results["HIT"])
    summarize("Uncached", results["MISS"])
    with httpx.Client(base_url=args.failover_url, **options) as client:
        model = client.get("/v1/models").raise_for_status().json()["data"][0]["id"]
        failover = []
        for index in range(args.pairs):
            headers, elapsed = measure(client, model, f"Test failover {index}", False)
            if headers["X-TokenShield-Attempts"] != "2" or headers["X-TokenShield-Provider"] != "mock":
                raise SystemExit(
                    "Failover was not observed; start the secondary benchmark server as documented"
                )
            failover.append(elapsed)
        print(f"Failover recovery: {len(failover)}/{args.pairs} requests")
        summarize("Failover", failover)


if __name__ == "__main__":
    main()
