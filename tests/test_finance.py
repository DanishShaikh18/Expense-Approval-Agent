import hashlib
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from io import BytesIO
from threading import Barrier

import numpy as np
import pytest
import sqlalchemy as sa
from PIL import Image

from backend import finance as f
from backend.database import schema as db
from backend.domain.contracts import Claim, Evidence, LineItem, ReviewDecision
from backend.domain.financial import compare, fingerprint, outlier, reconcile
from backend.domain.policy import REQUIRED, RISKS, Facts, load

DAY = date(2026, 12, 12)
POLICIES = load()
FACTS = Facts(submitted=DAY, checks={k: k in REQUIRED for k in REQUIRED | RISKS}, attendees=1)
AUTH = frozenset({"manager"})


@pytest.fixture
def ledger(engine: sa.Engine) -> sa.Engine:
    with engine.begin() as conn:
        conn.execute(db.departments.insert(), dict(id="D", name="Dept"))
        conn.execute(db.categories.insert(), dict(id="meals", name="Meals"))
        conn.execute(
            db.employees.insert(),
            [
                dict(id=x, department_id="D", role="manager" if x == "manager" else "staff")
                for x in ("A", "B", "manager")
            ],
        )
        conn.execute(
            db.budgets.insert(),
            dict(
                department_id="D",
                category="meals",
                currency="USD",
                period=DAY.replace(day=1),
                cap_minor=10000,
            ),
        )
    return engine


def inputs(i: int = 1, amount: int = 6000, employee: str = "A") -> tuple[Claim, Evidence, bytes]:
    buf = BytesIO()
    Image.fromarray(np.random.default_rng(i).integers(0, 256, (64, 64), dtype=np.uint8)).save(
        buf, "PNG"
    )
    data = buf.getvalue()
    claim = Claim(
        claim_id=f"C{i}",
        employee_id=employee,
        category="meals",
        currency="USD",
        expense_date=DAY,
        amount_minor=amount,
        receipt_sha256=hashlib.sha256(data).hexdigest(),
    )
    evidence = Evidence(
        merchant=f"Shop {i}",
        transaction_date=DAY,
        receipt_number=str(i),
        total_minor=amount,
        subtotal_minor=amount,
        tax_minor=0,
        tip_minor=0,
        currency="USD",
    )
    return claim, evidence, data


def submit(engine: sa.Engine, i: int = 1, amount: int = 6000) -> f.Assessment:
    return f.submit(engine, *inputs(i, amount), FACTS, POLICIES, "test")


def available(engine: sa.Engine) -> int:
    with engine.connect() as conn:
        return f.balance(conn, "D", inputs()[0]).remaining_minor


def review(cid: str) -> ReviewDecision:
    return ReviewDecision(
        claim_id=cid, reviewer_id="manager", action="approve", justification="Verified originals"
    )


def test_atomic_approval(ledger: sa.Engine) -> None:
    assert submit(ledger).status == "processing"
    assert available(ledger) == 4000
    assert submit(ledger, 2, 4000).status == "processing"
    assert available(ledger) == 0
    f.settle(ledger, "C1", "approved")
    f.settle(ledger, "C1", "approved")
    assert submit(ledger).status == "approved"
    assert available(ledger) == 0
    with pytest.raises(ValueError, match="Conflicting"):
        f.settle(ledger, "C1", "rejected")
    with pytest.raises(ValueError, match="Conflicting"):
        submit(ledger, 1, 1)
    f.settle(ledger, "C2", "rejected")
    assert available(ledger) == 4000


@pytest.mark.parametrize("same", [True, False])
def test_concurrent_reservations(ledger: sa.Engine, same: bool) -> None:
    gate = Barrier(8)

    def contender(i: int) -> f.Assessment:
        gate.wait(timeout=10)
        return submit(ledger, 1 if same else i)

    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(contender, range(1, 9)))
    assert len({r.claim_id for r in results if r.status == "processing"}) == 1
    assert available(ledger) == 4000
    with ledger.connect() as conn:
        assert conn.scalar(sa.select(sa.func.count()).select_from(db.reservations)) == 1
        assert conn.scalar(sa.select(sa.func.count()).select_from(db.audit)) == (1 if same else 8)


def test_concurrent_settlement(ledger: sa.Engine) -> None:
    submit(ledger)

    def finish(approve: bool) -> bool:
        try:
            f.settle(ledger, "C1", "approved" if approve else "rejected")
            return True
        except ValueError:
            return False

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(finish, [True, False]))
    assert sum(results) == 1
    assert available(ledger) == (4000 if results[0] else 10000)


def test_review_and_budget_recheck(ledger: sa.Engine) -> None:
    submit(ledger)
    assert submit(ledger, 2).status == "review"
    with pytest.raises(ValueError, match="Explicit review"):
        f.settle(ledger, "C2", "approved")
    with pytest.raises(ValueError, match="Invalid reviewer"):
        f.settle(ledger, "C2", "approved", review("C2"))
    with pytest.raises(ValueError, match="Insufficient"):
        f.settle(ledger, "C2", "approved", review("C2"), authorized=AUTH)
    f.settle(ledger, "C1", "rejected")
    f.settle(ledger, "C2", "approved", review("C2"), authorized=AUTH)
    assert available(ledger) == 4000


def test_recovery(ledger: sa.Engine) -> None:
    submit(ledger)
    age = timedelta(hours=24)
    assert not f.recover(ledger, age)
    with ledger.begin() as conn:
        conn.execute(db.reservations.update().values(created_at=datetime(2020, 1, 1)))
    assert f.recover(ledger, age) == ["C1"]
    assert not f.recover(ledger, age)
    assert available(ledger) == 10000
    assert submit(ledger).status == "review"
    with pytest.raises(ValueError):
        f.settle(ledger, "C1", "approved")


@pytest.mark.parametrize("stage", ["approved", "assessed"])
def test_rollback(ledger: sa.Engine, stage: str) -> None:
    if stage == "approved":
        submit(ledger)
    with ledger.begin() as conn:
        conn.exec_driver_sql(f"""CREATE TRIGGER fault BEFORE INSERT ON audit_events
            WHEN NEW.event_type='{stage}' BEGIN SELECT RAISE(ABORT,'fault'); END""")
    with pytest.raises(sa.exc.IntegrityError):
        if stage == "approved":
            f.settle(ledger, "C1", "approved")
        else:
            submit(ledger)
    assert available(ledger) == (4000 if stage == "approved" else 10000)
    with ledger.begin() as conn:
        conn.exec_driver_sql("DROP TRIGGER fault")
    assert submit(ledger).status == "processing"


def test_duplicates(ledger: sa.Engine) -> None:
    submit(ledger)
    claim, e, data = inputs(employee="B")
    claim = claim.model_copy(update={"claim_id": "second", "note": "Different reason"})
    result = f.submit(ledger, claim, e, data, FACTS, POLICIES, "test")
    assert result.signals[0].code == "DUPLICATE_CONFIRMED"
    assert result.signals[0].related == ("C1",)
    with pytest.raises(ValueError, match="Resolve"):
        f.settle(ledger, "second", "approved", review("second"), authorized=AUTH)
    with pytest.raises(ValueError, match="mismatch"):
        f.submit(ledger, claim, e, data + b"tamper", FACTS, POLICIES, "test")


def test_rejected_and_split(ledger: sa.Engine) -> None:
    submit(ledger, 1, 4000)
    f.settle(ledger, "C1", "rejected")
    claim, e, data = inputs(1, 4000)
    assert (
        f.submit(
            ledger, claim.model_copy(update={"claim_id": "retry"}), e, data, FACTS, POLICIES, "test"
        ).status
        == "processing"
    )
    claim, e, data = inputs(2, 4200)
    result = f.submit(
        ledger, claim, e.model_copy(update={"merchant": "SHOP-1"}), data, FACTS, POLICIES, "test"
    )
    assert result.signals[0].code == "POSSIBLE_SPLIT"
    assert result.signals[0].related == ("retry",)


def test_fuzzy_and_visual() -> None:
    claim, e, data = inputs()
    sig = fingerprint(data, claim.receipt_sha256, e)
    from dataclasses import replace

    different = replace(sig, dhash="0" * 64, merchant="shop1", day=None)
    assert "number" in str(compare(sig, different))
    assert "Similar image" in str(compare(sig, replace(sig, merchant="another")))
    a = replace(sig, merchant="juniperkitchen")
    b = replace(sig, number="2", merchant="juniperkithen", dhash="0" * 64)
    assert "Similar merchant" in str(compare(a, b))
    assert not compare(a, replace(b, day=date(2025, 1, 1)))


def test_mismatches(ledger: sa.Engine) -> None:
    claim, e, data = inputs()
    bad = e.model_copy(
        update=dict(
            currency="EUR",
            transaction_date=DAY - timedelta(days=1),
            total_minor=1,
            items=(LineItem(description="meal", amount_minor=2),),
        )
    )
    assert {r.code for r in reconcile(claim, bad)} == {
        "AMOUNT_MISMATCH",
        "DATE_MISMATCH",
        "CURRENCY_MISMATCH",
        "ITEM_SUM_MISMATCH",
        "TOTAL_MISMATCH",
    }
    result = f.submit(ledger, claim, Evidence(), data, FACTS, POLICIES, "test")
    assert result.status == "review" and available(ledger) == 10000


@pytest.mark.parametrize(
    "key,value",
    [
        ("employee_id", "unknown"),
        ("category", "mealz"),
        ("currency", "EUR"),
        ("expense_date", date(2026, 11, 30)),
    ],
)
def test_missing_config(ledger: sa.Engine, key: str, value: object) -> None:
    claim, e, data = inputs()
    with pytest.raises(ValueError):
        f.submit(ledger, claim.model_copy(update={key: value}), e, data, FACTS, POLICIES, "test")
    assert available(ledger) == 10000


def test_history(ledger: sa.Engine) -> None:
    assert outlier(6000, [], [1000] * 14) is None
    assert outlier(6000, [], [1000] * 15)
    assert not outlier(3000, [1000] * 5, [])
    with ledger.begin() as conn:
        for i in range(5):
            conn.execute(
                db.claims.insert(),
                dict(
                    id=str(i),
                    employee_id="A",
                    department_id="D",
                    period=DAY.replace(day=1),
                    expense_date=DAY - timedelta(days=i + 1),
                    status="approved",
                    note="",
                    category="meals",
                    currency="USD",
                    amount_minor=500,
                ),
            )
    assert {s.code for s in submit(ledger).signals} == {"ANOMALOUS_SPENDING", "HIGH_FREQUENCY"}


def test_simultaneous_same_image(ledger: sa.Engine) -> None:
    barrier = Barrier(2)

    def upload(employee: str) -> f.Assessment:
        claim, e, data = inputs(1, 3000, employee)
        barrier.wait(timeout=10)
        return f.submit(
            ledger,
            claim.model_copy(update={"claim_id": employee}),
            e,
            data,
            FACTS,
            POLICIES,
            "test",
        )

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(upload, ["A", "B"]))
    assert sorted(r.status for r in results) == ["processing", "review"]
    assert [s.code for r in results for s in r.signals] == ["DUPLICATE_CONFIRMED"]
    assert available(ledger) == 7000


def test_fresh_hold_and_concurrent_recovery(ledger: sa.Engine) -> None:
    submit(ledger)
    submit(ledger, 2, 2000)
    with ledger.begin() as conn:
        conn.execute(
            db.reservations.update()
            .where(db.reservations.c.claim_id == "C1")
            .values(created_at=datetime(2020, 1, 1))
        )
    with ThreadPoolExecutor(3) as pool:
        ids = list(pool.map(lambda _: f.recover(ledger, timedelta(hours=1)), range(3)))
    assert sorted(ids) == [[], [], ["C1"]]
    assert available(ledger) == 8000
    assert submit(ledger, 2, 2000).status == "processing"
    with pytest.raises(ValueError):
        f.recover(ledger, timedelta(0))


def test_hold_rechecks_reduced_cap(ledger: sa.Engine) -> None:
    submit(ledger)
    with ledger.begin() as conn:
        conn.execute(db.budgets.update().values(cap_minor=5000))
    with pytest.raises(ValueError, match="Insufficient"):
        f.settle(ledger, "C1", "approved")
    assert available(ledger) == -1000
    f.settle(ledger, "C1", "rejected")
    assert available(ledger) == 5000


def test_window_excludes_unrelated_history(ledger: sa.Engine) -> None:
    with ledger.begin() as conn:
        conn.execute(
            db.budgets.insert(),
            dict(
                department_id="D",
                category="meals",
                period=date(2026, 9, 1),
                currency="USD",
                cap_minor=10000,
            ),
        )
        for i in range(18):
            d = DAY - timedelta(days=91) if i < 6 else DAY + timedelta(days=1) if i < 12 else DAY
            conn.execute(
                db.claims.insert(),
                dict(
                    id=str(i),
                    employee_id="A",
                    department_id="D",
                    period=d.replace(day=1),
                    expense_date=d,
                    status="approved" if i < 12 else "rejected",
                    note="",
                    category="meals",
                    currency="USD",
                    amount_minor=50,
                ),
            )
    assert not submit(ledger).signals


def test_distinct_similar_purchases_need_review_only(ledger: sa.Engine) -> None:
    submit(ledger, 1, 2000)
    claim, e, data = inputs(2, 2000, "B")
    result = f.submit(
        ledger, claim, e.model_copy(update={"merchant": "Shop 1"}), data, FACTS, POLICIES, "test"
    )
    assert [s.code for s in result.signals] == ["DUPLICATE_SUSPECTED"]
    assert available(ledger) == 8000
    with pytest.raises(ValueError, match="reviewer"):
        f.settle(
            ledger,
            "C2",
            "approved",
            review("C2").model_copy(update={"reviewer_id": "B"}),
            authorized=frozenset({"B"}),
        )
    f.settle(ledger, "C2", "approved", review("C2"), authorized=AUTH)
    f.settle(ledger, "C2", "approved", review("C2"), authorized=AUTH)
    assert available(ledger) == 6000


def test_items_and_policy_blocks(ledger: sa.Engine) -> None:
    claim, e, data = inputs()
    e = e.model_copy(update={"items": (LineItem(description="Lunch", amount_minor=6000),)})
    result = f.submit(ledger, claim, e, data, FACTS, (), "test")
    assert result.signals[0].code == "MISSING_POLICY"
    assert available(ledger) == 10000
    with ledger.connect() as conn:
        assert conn.scalar(sa.select(db.items.c.amount_minor)) == 6000
        assert conn.scalar(sa.select(db.signatures.c.image)) == data
    reject = review("C1").model_copy(update={"action": "reject"})
    f.settle(ledger, "C1", "rejected", reject, authorized=AUTH)
    assert available(ledger) == 10000


def test_blank_image_rejected(ledger: sa.Engine) -> None:
    buf = BytesIO()
    Image.new("L", (100, 100), 255).save(buf, "PNG")
    data = buf.getvalue()
    claim, e, _ = inputs()
    claim = claim.model_copy(update={"receipt_sha256": hashlib.sha256(data).hexdigest()})
    with pytest.raises(ValueError, match="Blank"):
        f.submit(ledger, claim, e, data, FACTS, POLICIES, "test")
    assert available(ledger) == 10000


def test_exact_capacity_across_independent_connections(ledger: sa.Engine) -> None:
    from pathlib import Path

    from backend.database.engine import database

    gate = Barrier(8)
    assert ledger.url.database
    file = Path(ledger.url.database)

    def compete(i: int) -> f.Assessment:
        other = database(file)
        try:
            gate.wait(timeout=10)
            return f.submit(other, *inputs(i, 2500, "A" if i % 2 else "B"), FACTS, POLICIES, "test")
        finally:
            other.dispose()

    with ThreadPoolExecutor(8) as pool:
        outcomes = list(pool.map(compete, range(8)))
    winners = [r for r in outcomes if r.status == "processing"]
    assert len(winners) == 4
    assert available(ledger) == 0
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda r: f.settle(ledger, r.claim_id, "approved"), winners))
    with ledger.connect() as conn:
        state = f.balance(conn, "D", inputs()[0])
        assert state.approved_minor == 10000 and state.reserved_minor == 0
        assert conn.exec_driver_sql("PRAGMA foreign_key_check").first() is None
        assert conn.exec_driver_sql("PRAGMA integrity_check").scalar() == "ok"
