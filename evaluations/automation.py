"""Paired live OCR submissions through FastAPI. No reviewer calls or injected facts."""

import base64
import json
import secrets
import shutil
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient

from backend.api import create_app
from backend.core.config import Settings
from backend.database import schema as db
from backend.database.engine import database
from pipelines.generation.enterprise import DEGRADED, generate, image, seed
from pipelines.generation.history import seed_database

DAY = date(2026, 12, 18)
Row = dict[str, Any]


def run(folder: Path, records: bool, cases: list[Row]) -> list[Row]:
    shutil.copytree(Settings().data_dir / "tessdata", folder / "tessdata")
    ledger = database(folder / "expenses.sqlite")
    results = []
    try:
        with ledger.connect() as conn:
            command.upgrade(Config("alembic.ini", attributes={"connection": conn}), "head")
        seed_database(ledger)
        if records:
            seed(ledger, DAY)
        keys = {r["employee_id"]: secrets.token_hex(24) for r in cases}
        keys["EMP001"] = secrets.token_hex(24)
        app = create_app(Settings(data_dir=folder), ledger, keys, today=lambda: DAY)
        with TestClient(app) as api:
            for case in cases:
                cid = "R831" if case["scenario"] == "duplicate" else case["source_id"]
                body = dict(
                    claim_id=cid,
                    category=case["category"],
                    expense_date=case["evidence"]["transaction_date"],
                    currency="USD",
                    amount_minor=case["claim_minor"],
                    image_base64=base64.b64encode(image(case)).decode(),
                    mode="ocr",
                )
                response = api.post(
                    "/claims",
                    json=body,
                    headers={"Authorization": "Bearer " + keys[case["employee_id"]]},
                )
                response.raise_for_status()
                result = response.json()
                with ledger.connect() as conn:
                    link = conn.scalar(
                        sa.select(db.matches.c.transaction_id).where(db.matches.c.claim_id == cid)
                    )
                    stored = conn.scalar(sa.select(db.claims.c.status).where(db.claims.c.id == cid))
                if (
                    stored != result["status"]
                    or bool(link) != (stored == "approved")
                    or stored not in {"review", "approved"}
                ):
                    raise RuntimeError("Settlement invariant failed " + cid)
                results.append(
                    dict(
                        id=cid,
                        scenario=case["scenario"],
                        category=case["category"],
                        eligible=case["scenario"] in ("standard", *DEGRADED),
                        status=stored,
                        signals=[f["code"] for f in result["signals"]],
                    )
                )
    finally:
        ledger.dispose()
    return results


def score(rows: list[Row]) -> Row:
    approved = [r for r in rows if r["status"] == "approved"]
    correct = sum(r["eligible"] for r in approved)
    eligible = sum(r["eligible"] for r in rows)
    return dict(
        total=len(rows),
        eligible=eligible,
        approved=len(approved),
        review=len(rows) - len(approved),
        false_approvals=len(approved) - correct,
        missed=eligible - correct,
        automation=len(approved) / len(rows),
        precision=correct / len(approved) if approved else None,
        recall=correct / eligible if eligible else None,
    )


if __name__ == "__main__":
    cases = generate(DAY)[2]
    report: Row = {}
    with TemporaryDirectory() as root:
        for name in ("receipt_only", "enterprise"):
            rows = run(Path(root) / name, name == "enterprise", cases)
            report[name] = dict(summary=score(rows), cases=rows)
            print(name, score(rows), flush=True)
    Path("evaluations/automation.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf8"
    )
    if (
        report["enterprise"]["summary"]["false_approvals"]
        or not report["enterprise"]["summary"]["approved"]
    ):
        raise SystemExit("Unsafe or inactive automation")
