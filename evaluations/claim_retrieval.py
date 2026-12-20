"""Claim-scoped citation evaluation. Category is supplied by a synthetic claim."""

import json
from pathlib import Path
from typing import Any

from backend.ai.policy_search import claim_search
from backend.core.config import Settings
from backend.domain.policy import load
from pipelines.policies import Encoder


def evaluate(folder: Path) -> dict[str, Any]:
    policy = load()[-1]
    rules = {r.id: r for r in policy.rules}
    encoder = Encoder(folder)
    rows: list[dict[str, Any]] = []
    for line in Path("evaluations/policy_queries.tsv").read_text(encoding="utf8").splitlines():
        kind, labels, question = line.split("\t")
        expected = labels.split()
        categories = {rules[k].category for k in expected} - {"all"}
        category = next(iter(categories), "airfare")
        for method, model in (("keyword", None), ("hybrid", encoder)):
            actual, hits = claim_search(policy, category, [], question, folder, model)
            if actual not in {method, "abstained"}:
                raise ValueError("Index unavailable")
            ids = [h["code"] for h in hits]
            if any(
                h["citation"] != policy.cite(rules[h["code"]])
                or h["text"] != rules[h["code"]].body()
                or rules[h["code"]].category not in {"all", category}
                for h in hits
            ):
                raise ValueError("Ungrounded answer")
            rows.append(
                dict(
                    method=method,
                    kind=kind,
                    category=category,
                    question=question,
                    expected=expected,
                    returned=ids,
                    relevant=len(set(expected) & set(ids)),
                )
            )
    report: dict[str, Any] = {}
    for method in ("keyword", "hybrid"):
        subset = [r for r in rows if r["method"] == method]
        returned = sum(len(r["returned"]) for r in subset)
        relevant = sum(r["relevant"] for r in subset)
        report[method] = dict(
            n=len(subset),
            returned=returned,
            relevant=relevant,
            recall_at_3=sum(r["relevant"] / len(r["expected"]) for r in subset) / len(subset),
            precision=relevant / returned if returned else None,
            abstentions=sum(not r["returned"] for r in subset),
        )
    return dict(policy=policy.version, summary=report, queries=rows)


if __name__ == "__main__":
    result = evaluate(Settings().data_dir / "bge")
    Path("evaluations/claim-retrieval.json").write_text(
        json.dumps(result, indent=2) + "\n", encoding="utf8"
    )
    print(result["summary"])
