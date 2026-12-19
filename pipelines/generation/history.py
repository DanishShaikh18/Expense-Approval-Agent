"""Generate a versioned USD history covering the twelve completed calendar months."""

import argparse
import hashlib
import json
from datetime import date, datetime, timedelta
from random import Random
from typing import Any

import sqlalchemy as sa

from backend.database import schema as db
from backend.database.engine import database

VERSION = "history-v1"
DEFAULT_DATE = date(2026, 12, 1)
DEPARTMENTS = ("Sales", "Engineering", "Operations", "Finance", "Marketing")
# Typical transaction size in cents and monthly department cap in cents.
CATEGORIES = {
    "meals": (2800, 140000),
    "transport": (3400, 120000),
    "hotel": (16500, 380000),
    "airfare": (36000, 600000),
    "supplies": (4200, 110000),
    "software": (7500, 150000),
    "training": (12500, 180000),
    "events": (9000, 120000),
}
Rows = dict[str, list[dict[str, Any]]]


def month(start: date, offset: int) -> date:
    year, index = divmod(start.month - 1 + offset, 12)
    return date(start.year + year, index + 1, 1)


def generate(seed: int, as_of: date) -> Rows:
    rng = Random(seed)
    rows: Rows = {
        t.name: []
        for t in (db.departments, db.categories, db.employees, db.budgets, db.claims, db.audit)
    }
    for category in CATEGORIES:
        rows["expense_categories"].append(dict(id=category, name=category.title()))
    for i, dept in enumerate(DEPARTMENTS):
        rows["departments"].append(dict(id=dept, name=dept))
        travel = dept in {"Sales", "Marketing"}
        for j in range(10):
            emp = f"EMP{i * 10 + j + 1:03}"
            role = "manager" if j == 0 else "senior" if j < 4 else "associate"
            rows["employees"].append(dict(id=emp, department_id=dept, role=role))
        for offset in range(-12, 1):
            period = month(as_of, offset)
            for category, (_, cap) in CATEGORIES.items():
                multiplier = 2 if travel and category in {"hotel", "airfare", "transport"} else 1
                rows["budgets"].append(
                    dict(
                        department_id=dept,
                        category=category,
                        period=period,
                        currency="USD",
                        cap_minor=cap * multiplier,
                    )
                )
    remaining = {
        (b["department_id"], b["category"], b["period"]): b["cap_minor"] for b in rows["budgets"]
    }
    for employee in rows["employees"]:
        travel = employee["department_id"] in {"Sales", "Marketing"}
        weights = [30, 20, 14, 10, 8, 5, 5, 8] if travel else [25, 14, 4, 2, 20, 18, 12, 5]
        for offset in range(-12, 0):
            period = month(as_of, offset)
            days = (month(period, 1) - period).days
            count = rng.randint(3, 5) + int(period.month in {6, 11, 12})
            for _ in range(count):
                category = rng.choices(list(CATEGORIES), weights)[0]
                amount = CATEGORIES[category][0] * rng.randint(45, 160) // 100
                if employee["role"] == "manager":
                    amount = amount * 5 // 4
                outlier = rng.randrange(50) == 0
                expense_date = period + timedelta(days=rng.randrange(days))
                cid = f"HIST-{len(rows['expense_claims']) + 1:05}"
                status = "rejected" if outlier or rng.randrange(20) == 0 else "approved"
                bucket = (employee["department_id"], category, period)
                if amount > remaining[bucket]:
                    status = "rejected"
                if status == "approved":
                    remaining[bucket] -= amount
                rows["expense_claims"].append(
                    dict(
                        id=cid,
                        employee_id=employee["id"],
                        department_id=employee["department_id"],
                        category=category,
                        period=period,
                        currency="USD",
                        amount_minor=amount * (5 if outlier else 1),
                        expense_date=expense_date,
                        note="Synthetic history",
                        status=status,
                    )
                )
                rows["audit_events"].append(
                    dict(
                        id="event-" + cid,
                        claim_id=cid,
                        event_type=status,
                        actor="generator",
                        details={"outlier": outlier},
                        created_at=datetime.combine(expense_date, datetime.min.time()),
                    )
                )
    return rows


def digest(rows: Rows) -> str:
    return hashlib.sha256(json.dumps(rows, sort_keys=True, default=str).encode()).hexdigest()


def seed_database(engine: sa.Engine, seed: int = 42, as_of: date = DEFAULT_DATE) -> dict[str, Any]:
    rows = generate(seed, as_of)
    counts = {name: len(records) for name, records in rows.items()}
    manifest = dict(
        id="history",
        version=VERSION,
        seed=seed,
        as_of=as_of,
        digest=digest(rows),
        counts=counts,
    )
    with engine.connect().execution_options(immediate=True) as conn, conn.begin():
        existing = conn.execute(sa.select(db.datasets)).mappings().first()
        if existing and existing != manifest:
            raise ValueError("Different dataset already present. Use a separate data directory.")
        if not existing:
            for name, records in rows.items():
                table = db.metadata.tables[name]
                if conn.scalar(sa.select(sa.func.count()).select_from(table)):
                    raise ValueError(f"Refusing to mix synthetic data with existing {name}")
                conn.execute(table.insert(), records)
            conn.execute(db.datasets.insert(), manifest)
        # Match all generated keys and fields, allowing unrelated later application rows.
        for name, records in rows.items():
            table = db.metadata.tables[name]
            keys = list(table.primary_key.columns.keys())
            expected = {tuple(r[k] for k in keys): r for r in records}
            if len(expected) != len(records):
                raise ValueError(f"Duplicate keys in {name}")
            for record in conn.execute(sa.select(table)).mappings():
                key = tuple(record[k] for k in keys)
                if key in expected and expected.pop(key) != record:
                    raise ValueError(f"Modified {name} record {key}")
            if expected:
                raise ValueError(f"Missing or duplicate records in {name}")
        if conn.exec_driver_sql("PRAGMA foreign_key_check").first():
            raise ValueError("Foreign key validation failed")
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--as-of", type=date.fromisoformat, default=DEFAULT_DATE)
    args = parser.parse_args()
    engine = database()
    try:
        print(json.dumps(seed_database(engine, args.seed, args.as_of), default=str, indent=2))
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
