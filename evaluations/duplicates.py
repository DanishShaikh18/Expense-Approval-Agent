"""Match each transformed receipt against every clean original using Phase 3 OCR."""

import json
from pathlib import Path
from typing import Any

from backend.core.config import Settings
from backend.domain.contracts import Evidence
from backend.domain.financial import compare, fingerprint
from pipelines.generation.receipts import validate
from pipelines.ocr import parse


def evaluate(folder: Path) -> dict[str, Any]:
    rows = json.loads((folder / "manifest.json").read_text(encoding="utf8"))
    validate(rows)
    transcripts = {
        r["file"]: r["text"]
        for r in json.loads((folder / "results.json").read_text(encoding="utf8"))
        if r["mode"] == "processed"
    }
    originals = [r for r in rows if r["variant"] == "clean"]
    if len(originals) != 80 or len(rows) != 168:
        raise ValueError("Incomplete v1 corpus")
    signatures = {}
    for r in rows:
        name = r["file"]
        evidence = Evidence.model_validate_json(json.dumps(parse(transcripts[name])))
        signatures[name] = fingerprint((folder / name).read_bytes(), r["sha256"], evidence)
    report: dict[str, Any] = {}
    for split in ("development", "held_out"):
        tp = fp = fn = tn = exact = 0
        errors = []
        for r in rows:
            if r["split"] != split or r["variant"] == "clean":
                continue
            for ref in originals:
                same = r["sha256"] == ref["sha256"]
                match = same or bool(compare(signatures[r["file"]], signatures[ref["file"]]))
                expected = r["source_id"] == ref["source_id"]
                if match != expected:
                    errors.append(
                        [r["file"], ref["file"], "missed" if expected else "false positive"]
                    )
                exact += int(same and expected)
                tp += int(match and expected)
                fp += int(match and not expected)
                fn += int(not match and expected)
                tn += int(not match and not expected)
        report[split] = dict(
            tp=tp,
            fp=fp,
            fn=fn,
            tn=tn,
            exact=exact,
            precision=tp / max(1, tp + fp),
            recall=tp / (tp + fn),
            errors=errors,
        )
    return report


if __name__ == "__main__":
    result = evaluate(Settings().data_dir / "receipts-v1")
    (Path(__file__).parent / "reports" / "duplicates.json").write_text(
        json.dumps(result, indent=2), encoding="utf8"
    )
    print(result)
