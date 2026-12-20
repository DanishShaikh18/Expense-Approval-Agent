"""Single-process FastAPI bursts. Each size starts with a fresh ledger."""

import base64
import json
import math
import secrets
import shutil
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from time import perf_counter
from typing import Any

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient

from backend.api import create_app
from backend.core.config import Settings
from backend.database import schema as db
from backend.database.engine import database
from evaluations.automation import DAY
from pipelines.generation.enterprise import generate, image, seed
from pipelines.generation.history import seed_database
from pipelines.ocr import engine as ocr_engine


def burst(n: int, competition: bool = False) -> dict[str, Any]:
    with TemporaryDirectory() as folder:
        root = Path(folder)
        shutil.copytree(Settings().data_dir / "tessdata", root / "tessdata")
        ledger = database(root / "expenses.sqlite")
        try:
            with ledger.connect() as conn:
                command.upgrade(Config("alembic.ini", attributes={"connection": conn}), "head")
            seed_database(ledger)
            cases = seed(ledger, DAY)[:n]
            if competition:
                tx, auth, docs = generate(DAY - timedelta(days=1))
                other = docs[0]
                other["claim_minor"] += 100
                other["evidence"]["total_minor"] += 100
                other["evidence"]["subtotal_minor"] += 100
                other["evidence"]["items"][0]["amount_minor"] += 100
                tx[0]["amount_minor"] += 100
                cases = [cases[0], other]
                with ledger.begin() as conn:
                    conn.execute(db.authorizations.insert(), auth[0])
                    conn.execute(db.transactions.insert(), tx[0])
                    b = db.budgets.c
                    conn.execute(
                        db.budgets.update()
                        .where(
                            b.department_id == "Sales",
                            b.period == DAY.replace(day=1),
                            b.category == "transport",
                        )
                        .values(cap_minor=4000)
                    )
            keys = {r["employee_id"]: secrets.token_hex(24) for r in cases}
            batch = [
                (
                    dict(
                        claim_id=f"burst-{i}",
                        category=r["category"],
                        expense_date=r["evidence"]["transaction_date"],
                        currency="USD",
                        amount_minor=r["claim_minor"],
                        image_base64=base64.b64encode(image(r)).decode(),
                        mode="ocr",
                    ),
                    {"Authorization": "Bearer " + keys[r["employee_id"]]},
                )
                for i, r in enumerate(cases)
            ]
            gate = Barrier(n)
            with TestClient(
                create_app(Settings(data_dir=root), ledger, keys, today=lambda: DAY)
            ) as api:

                def send(i: int) -> tuple[float, str]:
                    body, headers = batch[i % len(batch)]
                    gate.wait(timeout=30)
                    start = perf_counter()
                    response = api.post("/claims", json=body, headers=headers)
                    response.raise_for_status()
                    return perf_counter() - start, response.json()["status"]

                start = perf_counter()
                with ThreadPoolExecutor(n) as pool:
                    results = list(pool.map(send, range(n)))
                elapsed = perf_counter() - start
            with ledger.connect() as conn:
                states = dict(
                    conn.execute(
                        sa.select(db.claims.c.id, db.claims.c.status).where(
                            db.claims.c.id.like("burst-%")
                        )
                    )
                    .tuples()
                    .all()
                )
                linked = set(conn.scalars(sa.select(db.matches.c.claim_id)))
                holds = conn.scalar(
                    sa.select(sa.func.count())
                    .select_from(db.reservations)
                    .where(db.reservations.c.released_at.is_(None))
                )
                failures = sum(
                    status != states[batch[i % len(batch)][0]["claim_id"]]
                    for i, (_, status) in enumerate(results)
                )
                if (
                    len(states) != len(batch)
                    or failures
                    or holds
                    or linked != {k for k, v in states.items() if v == "approved"}
                    or (competition and len(linked) != 1)
                ):
                    raise RuntimeError("Ledger invariant failed")
            times = sorted(t for t, _ in results)
            return dict(
                clients=n,
                unique_ids=len(batch),
                retries=n - len(batch),
                competition=competition,
                approved=len(linked),
                open_holds=holds,
                requests_per_second=round(n / elapsed, 2),
                **{
                    f"p{q}_ms": round(times[math.ceil(q * n / 100) - 1] * 1000)
                    for q in (50, 95, 99)
                },
            )
        finally:
            ledger.dispose()


if __name__ == "__main__":
    with ocr_engine(Settings().data_dir / "tessdata") as api:
        runtime = type(api).__name__
    report = dict(
        ocr=runtime, bursts=[burst(n) for n in (1, 10, 25, 50)], budget_race=burst(2, True)
    )
    Path("evaluations/workload.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf8"
    )
    print(report)
