"""Re-score saved synthetic predictions, without OCR or model calls."""

import json
from pathlib import Path
from typing import Any

from evaluations.compare import FIELDS, summarize


def replay(folder: Path) -> dict[str, Any]:
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf8"))
    expected = {
        r["file"]: r for r in manifest if r["split"] == "held_out" and r["variant"] != "duplicate"
    }
    if len(expected) != 32:
        raise ValueError("Unexpected held-out set")
    scores = {}
    for mode in ("ocr", "text", "vision"):
        saved = json.loads((folder / f"compare-{mode}.json").read_text(encoding="utf8"))
        records = saved["records"]
        if saved["mode"] != mode or [r["file"] for r in records] != list(expected):
            raise ValueError(f"Incomplete or unpaired {mode} run")
        for r in records:
            source = expected[r["file"]]
            if source["sha256"] != r["sha256"] or source["variant"] != r["variant"]:
                raise ValueError(f"Incorrect source for {r['file']}")
            truth = {k: source["evidence"][k] for k in FIELDS}
            if source["variant"] == "crop":
                truth.update(total_minor=None, currency=None)
            r["errors"] = {
                k: [v, r["prediction"].get(k)]
                for k, v in truth.items()
                if v != r["prediction"].get(k)
            }
        scores[mode] = summarize(records)
        if scores[mode] != saved["summary"]:
            raise ValueError(f"Summary mismatch for {mode}")
    return scores


if __name__ == "__main__":
    import argparse

    from backend.core.config import Settings

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, nargs="?", default=Settings().data_dir / "receipts-v1")
    print(json.dumps(replay(parser.parse_args().folder), indent=2))
