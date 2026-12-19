"""Compare three header extractors on the identical held-out images."""

import argparse
import hashlib
import json
import math
import statistics
import time
from contextlib import ExitStack
from typing import Any

import httpx
from PIL import Image

from backend.ai.extraction import VERSION, Extractor
from backend.core.config import Settings
from pipelines.generation.receipts import validate
from pipelines.ocr import engine, parse, preprocess, read

FIELDS = ("merchant", "transaction_date", "receipt_number", "currency", "total_minor")


def summarize(records: list[dict[str, Any]]) -> dict[str, Any]:
    times = sorted(r["ms"] for r in records)
    result: dict[str, Any] = {
        "n": len(records),
        "first_ms": records[0]["ms"],
        "p50_ms": statistics.median(times),
        "p95_ms": times[math.ceil(0.95 * len(times)) - 1],
        "failures": sum(bool(r["error"]) for r in records),
        "retries": sum(r["attempts"] > 1 for r in records),
    }
    for field in FIELDS:
        valid = [
            r for r in records if r["variant"] != "crop" or field not in ("total_minor", "currency")
        ]
        result[field] = [sum(field not in r["errors"] for r in valid), len(valid)]
    crops = [r for r in records if r["variant"] == "crop"]
    result["abstain"] = [
        sum(not r["error"] and "total_minor" not in r["errors"] for r in crops),
        len(crops),
    ]
    result["wrong_total"] = sum(
        "total_minor" in r["errors"] and r["errors"]["total_minor"][1] is not None for r in records
    )
    return result


def run(mode: str, settings: Settings) -> None:
    root = settings.data_dir / "receipts-v1"
    rows = json.loads((root / "manifest.json").read_text(encoding="utf8"))
    validate(rows)
    rows = [r for r in rows if r["split"] == "held_out" and r["variant"] != "duplicate"]
    if len(rows) != 32:
        raise ValueError("Expected 32 held-out receipts")
    llm = None if mode == "ocr" else Extractor(settings, "vision" if mode == "vision" else "text")
    model = llm.model if llm else None
    base = str(settings.ollama_url).rstrip("/")
    runtime: dict[str, Any] = {}
    if llm:
        with httpx.Client(base_url=base, trust_env=False, timeout=30) as client:
            info = client.post("/api/show", json={"model": model}).raise_for_status().json()
            runtime["details"] = info["details"]
            runtime["ollama"] = client.get("/api/version").raise_for_status().json()["version"]
            if mode == "vision" and "vision" not in info["capabilities"]:
                raise ValueError("Model does not support images")
    records: list[dict[str, Any]] = []
    path = root / f"compare-{mode}.json"
    with ExitStack() as stack:
        api = (
            None
            if mode == "vision"
            else stack.enter_context(engine(settings.data_dir / "tessdata"))
        )
        for r in rows:
            path_img = root / r["file"]
            if hashlib.sha256(path_img.read_bytes()).hexdigest() != r["sha256"]:
                raise ValueError("Image hash mismatch")
            with Image.open(path_img) as image:
                image.load()
                start = time.perf_counter()
                text = "" if api is None else read(api, preprocess(image))
                error = None
                attempts = 1
                if llm:
                    if mode == "text" and not text.strip():
                        header, error = None, "EmptyOCR"
                    else:
                        header, attempts, error = llm.extract(image if mode == "vision" else text)
                    pred = header.fields() if header else {}
                else:
                    pred = parse(text)
                elapsed = round((time.perf_counter() - start) * 1000)
            if llm and not records:
                loaded = httpx.get(base + "/api/ps", trust_env=False, timeout=15).json()["models"]
                runtime["loaded"] = [
                    {k: m.get(k) for k in ("name", "digest", "size", "size_vram", "context_length")}
                    for m in loaded
                    if m["name"] in (model, f"{model}:latest")
                ]
            truth = {k: r["evidence"][k] for k in FIELDS}
            if r["variant"] == "crop":
                truth.update(currency=None, total_minor=None)
            errors = {k: [v, pred.get(k)] for k, v in truth.items() if v != pred.get(k)}
            records.append(
                dict(
                    file=r["file"],
                    variant=r["variant"],
                    sha256=r["sha256"],
                    ms=elapsed,
                    attempts=attempts,
                    error=error,
                    errors=errors,
                    prediction=pred,
                )
            )
            path.write_text(
                json.dumps(
                    dict(
                        version=VERSION,
                        model=model,
                        runtime=runtime,
                        mode=mode,
                        summary=summarize(records),
                        records=records,
                    ),
                    indent=2,
                ),
                encoding="utf8",
            )
            print(mode, len(records), elapsed, error, flush=True)
            if len(records) == 2 and all(
                x["error"] in ("ConnectionError", "ResponseError") for x in records
            ):
                raise RuntimeError("Server unavailable for both initial calls")
    print(summarize(records))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["ocr", "text", "vision"])
    run(parser.parse_args().mode, Settings())
