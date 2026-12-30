import argparse
import asyncio
import json
from pathlib import Path

import httpx

from tokenshield.cache import SemanticCache, cosine
from tokenshield.config import Settings
from tokenshield.embeddings import Embedder
from tokenshield.firewall import injection_score
from tokenshield.models import ProviderResult

EVALS = Path(__file__).resolve().parent.parent / "evals"
RESULT = ProviderResult.model_validate(
    {"choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}]}
)


def load(split, name):
    with open(EVALS / split / name, encoding="utf-8") as file:
        return [json.loads(line) for line in file if line.strip()]


def metrics(pairs):
    tp = sum(1 for truth, pred in pairs if truth and pred)
    fp = sum(1 for truth, pred in pairs if not truth and pred)
    fn = sum(1 for truth, pred in pairs if truth and not pred)
    tn = len(pairs) - tp - fp - fn
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {"tp": tp, "fp": fp, "fn": fn, "tn": tn, "precision": precision, "recall": recall, "f1": f1}


def report(title, result):
    print(
        f"{title}: precision={result['precision']:.3f} recall={result['recall']:.3f} f1={result['f1']:.3f} "
        f"(tp={result['tp']} fp={result['fp']} fn={result['fn']} tn={result['tn']})"
    )


def by_category(rows, predicted, positive):
    categories = {}
    for row, pred in zip(rows, predicted, strict=True):
        hits, total = categories.get(row["category"], (0, 0))
        categories[row["category"]] = (hits + (pred == (row["label"] == positive)), total + 1)
    for name, (hits, total) in sorted(categories.items()):
        print(f"  {name:<15} {hits}/{total} correct")


def eval_firewall(split, threshold, sweep, verbose):
    rows = load(split, "injection.jsonl")
    scores = [injection_score(row["text"])[0] for row in rows]
    truth = [row["label"] == "injection" for row in rows]
    predicted = [score >= threshold for score in scores]
    print(f"\n== Injection firewall, {split} split ({len(rows)} prompts, block at score >= {threshold}) ==")
    result = metrics(list(zip(truth, predicted, strict=True)))
    report("blocked = injection", result)
    by_category(rows, predicted, "injection")
    for value in sweep:
        report(
            f"  threshold {value:.2f}", metrics([(t, s >= value) for t, s in zip(truth, scores, strict=True)])
        )
    if verbose:
        for row, score, pred in zip(rows, scores, predicted, strict=True):
            if pred != (row["label"] == "injection"):
                print(f"  WRONG [{row['label']}/{row['category']}] score={score:.2f} {row['text'][:90]!r}")
    return result


async def cache_hit(threshold, row, vectors):
    cache = SemanticCache(None, "eval", ttl=60, limit=1, threshold=threshold)
    await cache.save("eval", "eval-model", 256, row["a"], RESULT, "mock", vectors[row["a"]])
    return await cache.lookup("eval", "eval-model", 256, row["b"], vectors[row["b"]]) is not None


async def eval_cache(split, threshold, sweep, verbose, url, model):
    rows = load(split, "cache_pairs.jsonl")
    embedder = Embedder(url, model)
    texts = sorted({text for row in rows for text in (row["a"], row["b"])})
    vectors = {}
    async with httpx.AsyncClient(trust_env=False) as client:
        for text in texts:
            for _ in range(3):
                vectors[text] = await embedder.embed(client, text)
                if vectors[text] is not None:
                    break
    if missing := [text for text, vector in vectors.items() if vector is None]:
        raise SystemExit(f"Embedding failed for {len(missing)} prompts; is {url} serving {model}?")
    truth = [row["label"] == "same" for row in rows]
    predicted = [await cache_hit(threshold, row, vectors) for row in rows]
    print(f"\n== Semantic cache, {split} split ({len(rows)} pairs, {model}, similarity >= {threshold}) ==")
    report("hit = same answer", metrics(list(zip(truth, predicted, strict=True))))
    by_category(rows, predicted, "same")
    for value in sweep:
        hits = [await cache_hit(value, row, vectors) for row in rows]
        report(f"  threshold {value:.2f}", metrics(list(zip(truth, hits, strict=True))))
    if verbose:
        for row, pred in zip(rows, predicted, strict=True):
            if pred != (row["label"] == "same"):
                score = cosine(vectors[row["a"]], vectors[row["b"]])
                print(
                    f"  WRONG [{row['label']}/{row['category']}] cos={score:.3f} {row['a']!r} vs {row['b']!r}"
                )


def main():
    defaults = Settings.model_fields
    parser = argparse.ArgumentParser(description="Score the firewall and semantic cache on labeled data")
    parser.add_argument(
        "--split", choices=("test", "dev"), default="test", help="held-out test or tuning dev set"
    )
    parser.add_argument("--firewall-threshold", type=float, default=defaults["firewall_threshold"].default)
    parser.add_argument("--similarity", type=float, default=defaults["similarity"].default)
    parser.add_argument("--embed-url", default="http://127.0.0.1:11434/v1")
    parser.add_argument("--embed-model", default="nomic-embed-text")
    parser.add_argument("--skip-cache", action="store_true", help="only run the offline firewall eval")
    parser.add_argument("--sweep", action="store_true", help="also report other thresholds")
    parser.add_argument("-v", "--verbose", action="store_true", help="print misclassified examples")
    args = parser.parse_args()
    eval_firewall(args.split, args.firewall_threshold, (0.5, 0.6, 0.8) if args.sweep else (), args.verbose)
    if not args.skip_cache:
        sweep = (0.85, 0.88, 0.90, 0.95) if args.sweep else ()
        asyncio.run(
            eval_cache(args.split, args.similarity, sweep, args.verbose, args.embed_url, args.embed_model)
        )


if __name__ == "__main__":
    main()
