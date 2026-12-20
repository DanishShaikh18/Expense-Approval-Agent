"""Live OCR and optional selective vision on separately authored layouts."""

import json
import sys
from typing import Any

from backend.ai.extraction import selective
from backend.core.config import Settings
from backend.domain.contracts import Evidence
from pipelines.generation.challenge import cases, draw
from pipelines.ocr import breakdown, engine, parse, preprocess, read


def run(cfg: Settings) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    with engine(cfg.data_dir / "tessdata") as api:
        for doc in cases():
            image = draw(doc)
            text = read(api, preprocess(image))
            fields = parse(text)
            evidence = Evidence.model_validate_json(json.dumps(fields | breakdown(text)))
            _, route, attempts, suggestions = selective(cfg, image, evidence, text)
            expected = dict(
                merchant=doc.name,
                receipt_number=doc.identifier,
                transaction_date=doc.day.isoformat(),
                total_minor=doc.total,
                currency=doc.currency,
            )
            errors = [k for k, v in expected.items() if fields[k] != v]
            rows.append(
                dict(
                    layout=doc.layout,
                    expected=expected,
                    ocr=fields,
                    errors=errors,
                    route=route,
                    attempts=attempts,
                    suggestions=suggestions,
                )
            )
            print(doc.layout, route, errors, flush=True, file=sys.stderr)
    return dict(
        runtime=type(api).__name__,
        model=cfg.vision_model if cfg.mode == "live" else None,
        complete_headers=sum(not r["errors"] for r in rows),
        false_totals=sum(
            r["expected"]["total_minor"] is None and r["ocr"]["total_minor"] is not None
            for r in rows
        ),
        inference_attempts=sum(r["attempts"] for r in rows),
        calls=sum(r["attempts"] > 0 for r in rows),
        cases=rows,
    )


if __name__ == "__main__":
    print(json.dumps(run(Settings()), indent=2))
