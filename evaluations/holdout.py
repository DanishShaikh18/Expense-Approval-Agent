"""Compare OCR runtimes on untouched layouts, with no model or approval calls."""

import json
import shutil
from pathlib import Path
from typing import Any

from backend.core.config import Settings
from pipelines.generation.challenge import draw_holdout, holdout
from pipelines.ocr import WasmEngine, engine, parse, preprocess, read


def measure(api: Any) -> list[dict[str, Any]]:
    rows = []
    for doc in holdout():
        expected = dict(
            merchant=doc.name,
            receipt_number=doc.identifier,
            transaction_date=doc.day.isoformat(),
            total_minor=doc.total,
            currency=doc.currency,
        )
        fields = parse(read(api, preprocess(draw_holdout(doc))))
        rows.append(
            dict(
                layout=doc.layout,
                expected=expected,
                predicted=fields,
                errors=[k for k in expected if expected[k] != fields[k]],
            )
        )
    return rows


if __name__ == "__main__":
    folder = Settings().data_dir / "tessdata"
    report = {}
    with engine(folder) as api:
        report[type(api).__name__] = measure(api)
    if "WasmEngine" not in report and (node := shutil.which("node")):
        report["WasmEngine"] = measure(WasmEngine(node, folder.resolve()))
    Path("evaluations/holdout.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf8"
    )
    for name, results in report.items():
        print(name, [(r["layout"], r["errors"]) for r in results])
