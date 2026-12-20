"""Paired evaluation. Recall is macro averaged per question. MRR uses first relevant hit."""

import json
from pathlib import Path
from statistics import mean, median
from time import perf_counter
from typing import Any

from backend.ai.policy_search import Search
from backend.core.config import Settings
from backend.domain.policy import load
from pipelines.policies import REV, Encoder, fingerprint

HERE = Path(__file__).parent


def score(expected: set[str], ranked: list[str]) -> dict[str, float]:
    return {
        "recall1": len(expected.intersection(ranked[:1])) / len(expected),
        "recall3": len(expected.intersection(ranked[:3])) / len(expected),
        "mrr": next((1 / i for i, r in enumerate(ranked, 1) if r in expected), 0.0),
    }


def benchmark() -> dict[str, Any]:
    folder = Settings().data_dir / "bge"
    policy = next(p for p in load() if p.version == "us-v2")
    index = Search(policy, folder, Encoder(folder))
    records: list[dict[str, Any]] = []
    queries = (HERE / "policy_queries.tsv").read_text(encoding="utf8").splitlines()
    try:
        for method in ("keyword", "semantic"):
            for line in queries:
                group, labels, q = line.split("\t")
                expected = set(labels.split())
                if not expected <= {r.id for r in policy.rules}:
                    raise ValueError("Unknown relevance label")
                start = perf_counter()
                docs = index.search(q, method, len(policy.rules))
                ms = round((perf_counter() - start) * 1000, 3)
                ids = [d.metadata["rule"] for d in docs]
                records.append(
                    dict(
                        group=group,
                        method=method,
                        query=q,
                        expected=sorted(expected),
                        hits=ids[:3],
                        ms=ms,
                        **score(expected, ids),
                    )
                )
    finally:
        index.close()
    summary = {}
    for name in ("all", "literal", "paraphrase", "multi"):
        for kind in ("keyword", "semantic"):
            batch = [r for r in records if r["method"] == kind and name in ("all", r["group"])]
            summary[f"{name}_{kind}"] = {
                metric: round(mean(r[metric] for r in batch), 4)
                for metric in ("recall1", "recall3", "mrr")
            }
            summary[f"{name}_{kind}"]["median_ms"] = median(r["ms"] for r in batch)
    return dict(
        version=policy.version,
        index=fingerprint(policy),
        model=REV,
        summary=summary,
        records=records,
    )


if __name__ == "__main__":
    result = benchmark()
    (Settings().data_dir / "retrieval.json").write_text(
        json.dumps(result, indent=2), encoding="utf8"
    )
    print(result["summary"])
