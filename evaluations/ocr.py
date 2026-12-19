import hashlib
import json
from pathlib import Path
from typing import Any

from PIL import Image

from backend.core.config import Settings
from pipelines.generation.receipts import validate
from pipelines.ocr import engine, parse, preprocess, read


def evaluate(root: Path) -> None:
    folder = root / "receipts-v1"
    rows = json.loads((folder / "manifest.json").read_text(encoding="utf8"))
    validate(rows)
    results: list[dict[str, Any]] = []
    with engine(root / "tessdata") as api:
        for r in rows:
            path = folder / r["file"]
            if hashlib.sha256(path.read_bytes()).hexdigest() != r["sha256"]:
                raise ValueError(f"Image changed: {path}")
            with Image.open(path) as img:
                for mode, image in [("raw", img), ("processed", preprocess(img))]:
                    text = read(api, image)
                    pred = parse(text)
                    truth = {key: r["evidence"][key] for key in pred}
                    if r["variant"] == "crop":
                        truth["total_minor"] = None
                        truth["currency"] = None
                    errors = {
                        key: [val, pred[key]] for key, val in truth.items() if val != pred[key]
                    }
                    results.append(
                        dict(
                            file=r["file"],
                            variant=r["variant"],
                            split=r["split"],
                            mode=mode,
                            text=text,
                            errors=errors,
                        )
                    )
    (folder / "results.json").write_text(json.dumps(results, indent=2), encoding="utf8")
    print(json.dumps(summary(results), indent=2))


def summary(results: list[dict[str, Any]]) -> dict[str, Any]:
    metrics: dict[str, Any] = {}
    for split in ("development", "held_out"):
        for mode in ("raw", "processed"):
            batch = [
                r
                for r in results
                if r["split"] == split and r["mode"] == mode and r["variant"] != "duplicate"
            ]
            counts = {}
            for field in (
                "merchant",
                "transaction_date",
                "receipt_number",
                "currency",
                "total_minor",
            ):
                scored = [
                    r
                    for r in batch
                    if r["variant"] != "crop" or field not in ("currency", "total_minor")
                ]
                counts[field] = [sum(field not in r["errors"] for r in scored), len(scored)]
            crops = [r for r in batch if r["variant"] == "crop"]
            counts["crop_abstentions"] = [
                sum("total_minor" not in r["errors"] for r in crops),
                len(crops),
            ]
            metrics[f"{split}_{mode}"] = counts
    return metrics


if __name__ == "__main__":
    evaluate(Settings().data_dir)
