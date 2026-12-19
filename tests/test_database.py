from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.exc import IntegrityError

from backend.database import schema as db
from pipelines.generation.history import DEFAULT_DATE, digest, generate, seed_database


def test_roundtrip(engine: sa.Engine) -> None:
    with engine.connect() as conn:
        cfg = Config("alembic.ini", attributes={"connection": conn})
        command.check(cfg)
        conn.commit()
        command.downgrade(cfg, "base")
        assert set(sa.inspect(conn).get_table_names()) == {"alembic_version"}
        conn.commit()
        command.upgrade(cfg, "head")
        assert set(db.metadata.tables) <= set(sa.inspect(conn).get_table_names())


def test_concurrent_seed(engine: sa.Engine) -> None:
    with ThreadPoolExecutor(2) as pool:
        a, b = pool.map(seed_database, [engine, engine])
    assert a == b
    with engine.connect() as conn:
        for name, count in a["counts"].items():
            assert (
                conn.scalar(sa.select(sa.func.count()).select_from(db.metadata.tables[name]))
                == count
            )
        assert conn.exec_driver_sql("PRAGMA integrity_check").scalar() == "ok"
        assert conn.exec_driver_sql("PRAGMA foreign_key_check").first() is None
    with pytest.raises(ValueError, match="Different dataset"):
        seed_database(engine, seed=55)


@pytest.mark.parametrize("seed", [0, 42, 123])
def test_financial_history(seed: int) -> None:
    as_of = date(2024, 3, 18)
    rows = generate(seed, as_of)
    assert digest(rows) == digest(generate(seed, as_of))
    assert digest(rows) != digest(generate(seed + 1, as_of))
    assert len(rows["employees"]) == 50
    assert len(rows["budgets"]) == 520
    assert len(rows["expense_claims"]) >= 2000
    spent: Counter[tuple[str, str, date]] = Counter()
    for claim, event in zip(rows["expense_claims"], rows["audit_events"], strict=True):
        assert claim["id"] == event["claim_id"]
        assert claim["status"] == event["event_type"]
        assert date(2023, 3, 1) <= claim["expense_date"] < date(2024, 3, 1)
        assert claim["period"] == claim["expense_date"].replace(day=1)
        if claim["status"] == "approved":
            spent[claim["department_id"], claim["category"], claim["period"]] += claim[
                "amount_minor"
            ]
    assert len({key[2] for key in spent}) == 12
    for budget in rows["budgets"]:
        assert (
            spent.pop((budget["department_id"], budget["category"], budget["period"]), 0)
            <= budget["cap_minor"]
        )
    assert not spent


def test_constraints(engine: sa.Engine) -> None:
    seed_database(engine)
    with engine.begin() as conn:
        first = dict(
            conn.execute(sa.select(db.claims).order_by(db.claims.c.id).limit(1)).mappings().one()
        )
        invalid: list[dict[str, object]] = [
            {"amount_minor": 0},
            {"amount_minor": -1},
            {"amount_minor": 1.5},
            {"currency": "INR"},
            {"employee_id": "unknown"},
            {"category": "mealz"},
            {"department_id": "Finance"},
            {"period": DEFAULT_DATE},
            {"status": "paid"},
            {"id": first["id"]},
        ]
        for change in invalid:
            with pytest.raises(IntegrityError):
                conn.execute(db.claims.insert(), first | {"id": "new"} | change)
        for stmt in [db.audit.update().values(actor="edited"), db.audit.delete()]:
            with pytest.raises(IntegrityError, match="append-only"):
                conn.execute(stmt)
        conn.execute(db.reservations.insert(), {"claim_id": first["id"]})
        with pytest.raises(IntegrityError):
            conn.execute(db.reservations.insert(), {"claim_id": first["id"]})


def test_seed_atomicity(engine: sa.Engine) -> None:
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TRIGGER fail BEFORE INSERT ON audit_events "
            "BEGIN SELECT RAISE(ABORT,'forced'); END"
        )
    with pytest.raises(IntegrityError, match="forced"):
        seed_database(engine)
    with engine.connect() as conn:
        for table in db.metadata.tables.values():
            assert not conn.scalar(sa.select(sa.func.count()).select_from(table))


def test_preserve_existing_data(engine: sa.Engine) -> None:
    with engine.begin() as conn:
        conn.execute(db.departments.insert(), dict(id="custom", name="Existing"))
    with pytest.raises(ValueError, match="Refusing"):
        seed_database(engine)


def test_detect_drift(engine: sa.Engine) -> None:
    seed_database(engine)
    with engine.begin() as conn:
        conn.execute(
            db.claims.update().where(db.claims.c.id == "HIST-00001").values(amount_minor=1)
        )
    with pytest.raises(ValueError, match="Modified expense_claims"):
        seed_database(engine)
