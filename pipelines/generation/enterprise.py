"""Synthetic employee-paid feed and pre-approved business records, upstream of images."""

import argparse
import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import sqlalchemy as sa

from backend.core.config import Settings
from backend.database import schema as db
from backend.database.engine import database
from pipelines.generation.receipts import render, transform

Row = dict[str, Any]
# Each document supplies category-specific attestations. Unknowns stay absent.
PURCHASES = (
    (
        "transport",
        "Loop Cabs",
        "Airport fare",
        3200,
        "Client site transfer",
        "route",
        dict(route=True, commute=False),
    ),
    (
        "supplies",
        "Desk Depot",
        "Gel pens",
        2450,
        "Workshop materials",
        "requisition",
        dict(asset=False),
    ),
    (
        "airfare",
        "Vale Air",
        "Economy fare",
        32000,
        "Customer visit",
        "itinerary",
        dict(itinerary=True, upgrade=False),
    ),
    (
        "hotel",
        "Bay Inn",
        "Room night",
        14500,
        "Annual summit",
        "folio",
        dict(folio=True, extras=False),
    ),
    (
        "software",
        "Nimbus Labs",
        "Monthly plan",
        5600,
        "QA sandbox",
        "IT",
        dict(it_approved=True, private_account=False),
    ),
    (
        "training",
        "Learn Works",
        "Workshop fee",
        11000,
        "Staff development",
        "LMS",
        dict(training_approved=True),
    ),
    (
        "events",
        "City Forums",
        "Day pass",
        7500,
        "Supplier conference",
        "agenda",
        dict(agenda=True, leisure=False),
    ),
    (
        "meals",
        "River Deli",
        "Team lunch",
        2600,
        "Planning lunch",
        "roster",
        dict(guest_list=True, alcohol=False),
    ),
)
DEGRADED = ("blur", "skew", "jpeg", "shadow", "faded", "sideways", "low_res")
SCENARIOS = (
    ("standard",) * 8
    + (
        "pending",
        "company_paid",
        "reversed",
        "denied",
        "missing",
        "ambiguous",
        "amount",
        "crop",
        "over_limit",
        "personal",
        "unknown",
        "merchant",
        "category",
        "unmatched",
        "currency",
        "split",
    )
    + DEGRADED
)


def generate(day: date) -> tuple[list[Row], list[Row], list[Row]]:
    transactions: list[Row] = []
    approvals: list[Row] = []
    receipts: list[Row] = []
    for i, scenario in enumerate(SCENARIOS):
        category, merchant, item, base, purpose, doc, attest = PURCHASES[i % 8]
        when = day - timedelta(days=i)
        uid = f"EMP{2 + i // 8 + 10 * (i % 4):03}"
        number = str((day - date(2020, 1, 1)).days * 100 + i)
        key = f"{day:%Y%m%d}-{number}"
        subtotal = base + i * 11 if scenario != "over_limit" else 16000
        tax = (subtotal * 825 + 5000) // 10000
        tip = 300 if category == "meals" else 0
        total = subtotal + tax + tip
        checks = dict(
            attest, personal=scenario == "personal", split=scenario == "split", exception=False
        )
        if scenario == "unknown":
            del checks["personal"]
        auth = dict(
            id="AUTH-" + key,
            employee_id=uid,
            category=category if scenario != "category" else "meals",
            purpose=purpose,
            document=f"{doc}-{key}",
            approved=scenario != "denied",
            checks=checks,
            attendees=2 if category == "meals" else None,
            nights=1 if category == "hotel" else None,
        )
        txn = dict(
            id="TX-" + key,
            employee_id=uid,
            day=when,
            merchant=merchant if scenario != "merchant" else "Other Store",
            receipt_number=number,
            currency="EUR" if scenario == "currency" else "USD",
            amount_minor=total,
            authorization_id=None if scenario == "missing" else auth["id"],
            status=scenario if scenario in {"pending", "company_paid", "reversed"} else "posted",
        )
        if scenario != "unmatched":
            if txn["authorization_id"]:
                approvals.append(auth)
            transactions.append(txn)
            if scenario == "ambiguous":
                transactions.append(txn | dict(id="OTHER-" + key, authorization_id=None))
        evidence = dict(
            merchant=merchant,
            transaction_date=when.isoformat(),
            receipt_number=number,
            currency="USD",
            items=[dict(description=item, amount_minor=subtotal)],
            subtotal_minor=subtotal,
            tax_minor=tax,
            tip_minor=tip,
            total_minor=total,
        )
        receipts.append(
            dict(
                source_id=f"R{800 + i}",
                category=category,
                city="Austin",
                layout=i % 4,
                evidence=evidence,
                misleading=False,
                employee_id=uid,
                claim_minor=total + int(scenario == "amount"),
                scenario=scenario,
            )
        )
    receipts.append(receipts[0] | dict(scenario="duplicate"))
    return transactions, approvals, receipts


def seed(engine: sa.Engine, day: date) -> list[Row]:
    transactions, approvals, receipts = generate(day)
    with engine.connect().execution_options(immediate=True) as conn, conn.begin():
        for table, rows in ((db.authorizations, approvals), (db.transactions, transactions)):
            for row in rows:
                old = (
                    conn.execute(sa.select(table).where(table.c.id == row["id"])).mappings().first()
                )
                if old is None:
                    conn.execute(table.insert(), row)
                elif old != row:
                    raise ValueError("Enterprise feed drift: " + row["id"])
    return receipts


def image(row: Row) -> bytes:
    from io import BytesIO

    img, cut = render(row)
    if row["scenario"] in (*DEGRADED, "crop"):
        img = transform(img, row["scenario"], cut)
    data = BytesIO()
    img.save(data, format="PNG")
    return data.getvalue()


def export(folder: Path, rows: list[Row]) -> None:
    folder.mkdir(exist_ok=True, parents=True)
    manifest = []
    for row in rows:
        file = ("duplicate" if row["scenario"] == "duplicate" else row["source_id"]) + ".png"
        (folder / file).write_bytes(image(row))
        manifest.append(
            dict(
                file=file,
                employee=row["employee_id"],
                category=row["category"],
                date=row["evidence"]["transaction_date"],
                amount_minor=row["claim_minor"],
            )
        )
    (folder / "claims.json").write_text(json.dumps(manifest, indent=2), encoding="utf8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--as-of", type=date.fromisoformat, default=date.today())
    day = parser.parse_args().as_of
    engine = database()
    try:
        export(Settings().data_dir / "enterprise" / day.isoformat(), seed(engine, day))
    finally:
        engine.dispose()
