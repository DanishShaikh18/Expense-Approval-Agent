"""Scoped ledger rollups and recorded evaluation summaries for the local UI."""

import json
from pathlib import Path
from typing import Any

import sqlalchemy as sa

from backend.database import schema as db


def overview(engine: sa.Engine, employee: str | None) -> dict[str, Any]:
    c, h, b, d = db.claims.c, db.reservations.c, db.budgets.c, db.departments.c
    held = sa.case(
        (
            sa.and_(h.claim_id.is_not(None), h.released_at.is_(None), c.status != "approved"),
            c.amount_minor,
        ),
        else_=0,
    )
    dims = [c.period, c.currency, d.name, c.status]
    totals = (
        sa.select(
            *dims,
            sa.func.sum(c.amount_minor).label("amount"),
            sa.func.sum(held).label("held"),
            sa.func.count().label("count"),
        )
        .select_from(db.claims)
        .join(db.departments, d.id == c.department_id)
        .outerjoin(db.reservations, h.claim_id == c.id)
        .group_by(*dims)
    )
    if employee:
        totals = totals.where(c.employee_id == employee)
    caps = (
        sa.select(b.period, b.currency, d.name, sa.func.sum(b.cap_minor).label("cap"))
        .join(db.departments, d.id == b.department_id)
        .group_by(b.period, b.currency, d.name)
    )
    with engine.connect() as conn:
        return dict(
            rows=[dict(row) for row in conn.execute(totals).mappings()],
            budgets=[] if employee else [dict(row) for row in conn.execute(caps).mappings()],
        )


def reports() -> dict[str, Any]:
    root = Path("evaluations/reports/phase9")
    report = json.loads((root.parent / "end-to-end.json").read_text(encoding="utf8"))
    models = []
    for mode in ("ocr", "text", "vision"):
        data = json.loads((root / f"compare-{mode}.json").read_text(encoding="utf8"))
        errors = [
            dict(file=r["file"], fields=list(r["errors"]))
            for r in data["records"]
            if r["errors"] or r["error"]
        ]
        models.append(
            dict(
                mode=mode,
                model=data["model"],
                version=data["version"],
                summary={
                    **data["summary"],
                    "exact": [report["extraction"]["exact_headers"][mode], data["summary"]["n"]],
                },
                errors=errors,
            )
        )
    retrieval = json.loads((root / "retrieval.json").read_text(encoding="utf8"))
    duplicates = json.loads((root / "duplicates.json").read_text(encoding="utf8"))
    return dict(
        models=models,
        retrieval=retrieval["summary"],
        duplicates=duplicates["held_out"],
        items=report["extraction"]["items"],
        decisions={k: report[k]["summary"] for k in ("employee", "trusted")},
    )
