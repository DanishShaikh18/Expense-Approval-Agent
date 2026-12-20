"""Enterprise records are separate from both submissions and receipt annotations."""

import base64
import hashlib
import json
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from backend import finance
from backend.api import create_app
from backend.core.config import Settings
from backend.database import schema as db
from backend.domain.contracts import Claim, Evidence
from backend.domain.policy import Facts, evaluate, load
from backend.enterprise import resolve
from evaluations.automation import DAY, score
from pipelines.generation.enterprise import Row, generate, image, seed
from pipelines.generation.history import seed_database


@pytest.fixture
def feed(engine: sa.Engine) -> list[Row]:
    seed_database(engine)
    return seed(engine, DAY)


def inputs(row: Row) -> tuple[Claim, Evidence, bytes]:
    data = image(row)
    evidence = Evidence.model_validate_json(json.dumps(row["evidence"]))
    claim = Claim(
        claim_id=row["source_id"],
        employee_id=row["employee_id"],
        category=row["category"],
        amount_minor=row["claim_minor"],
        expense_date=DAY if evidence.transaction_date is None else evidence.transaction_date,
        currency="USD",
        receipt_sha256=hashlib.sha256(data).hexdigest(),
    )
    return claim, evidence, data


def test_feed_drift_and_repeatability(engine: sa.Engine, feed: list[Row]) -> None:
    assert generate(DAY)[2] == feed == seed(engine, DAY)
    with engine.begin() as conn:
        conn.execute(db.transactions.update().values(status="pending"))
    with pytest.raises(ValueError, match="drift"):
        seed(engine, DAY)


def test_match_matrix(engine: sa.Engine, feed: list[Row]) -> None:
    expected = dict(
        pending="unposted",
        company_paid="unposted",
        reversed="unposted",
        denied="unverified",
        missing="unverified",
        ambiguous="ambiguous",
        amount="unmatched",
        merchant="conflict",
        category="unverified",
        unmatched="unmatched",
        currency="conflict",
    )
    with engine.connect() as conn:
        for row in feed:
            c, e, _ = inputs(row)
            match, facts = resolve(conn, c, e, DAY)
            assert match.status == expected.get(row["scenario"], "matched")
            if match.status != "matched":
                assert not facts.checks
            if row["scenario"] == "unknown":
                assert "personal" not in facts.checks
            if row["scenario"] == "standard":
                assert not evaluate(load(), c, e, facts)


def test_untrusted_fields_and_incomplete_items(engine: sa.Engine, feed: list[Row]) -> None:
    c, e, _ = inputs(feed[0])
    with engine.begin() as conn:
        for altered in (
            {"receipt_number": None},
            {"receipt_number": "0"},
            {"quality_flags": ("uncertain",)},
            {"merchant": "???"},
            {"transaction_date": None},
            {"currency": "EUR"},
            {"total_minor": c.amount_minor + 1},
        ):
            assert not resolve(conn, c, e.model_copy(update=altered), DAY)[1].checks
        assert not resolve(conn, c.model_copy(update=dict(employee_id="EMP003")), e, DAY)[1].checks
        for incomplete in (dict(items=()), dict(tax_minor=None), dict(subtotal_minor=0)):
            assert (
                "itemized" not in resolve(conn, c, e.model_copy(update=incomplete), DAY)[1].checks
            )
        for malformed in ({"personal": 0}, {"itemized": True}, {"unrecognized": False}):
            conn.execute(db.authorizations.update().values(checks=malformed))
            assert resolve(conn, c, e, DAY)[0].status == "unverified"


def test_reversal_releases_hold(engine: sa.Engine, feed: list[Row]) -> None:
    c, e, data = inputs(feed[0])
    result = finance.submit(
        engine, c, e, data, Facts(submitted=DAY, checks={}), load(), "ocr", use_enterprise=True
    )
    assert result.status == "processing"
    with engine.begin() as conn:
        conn.execute(db.transactions.update().values(status="reversed"))
    assert finance.settle(engine, c.claim_id, "approved") == "review"
    with engine.connect() as conn:
        assert conn.scalar(sa.select(db.reservations.c.released_at)) is not None
        assert not conn.scalar(sa.select(db.matches.c.claim_id))
        assert (
            conn.scalar(sa.select(db.claims.c.status).where(db.claims.c.id == c.claim_id))
            == "review"
        )


def test_one_transaction_concurrent_assessment(engine: sa.Engine, feed: list[Row]) -> None:
    c, e, data = inputs(feed[0])

    def attempt(i: int) -> str:
        cid = f"race{i}"
        result = finance.submit(
            engine,
            c.model_copy(update={"claim_id": cid}),
            e,
            data,
            Facts(submitted=DAY, checks={}),
            load(),
            "ocr",
            use_enterprise=True,
        )
        if result.status == "processing":
            finance.settle(engine, cid, "approved")
        return result.status

    with ThreadPoolExecutor(4) as pool:
        assert list(pool.map(attempt, range(4))).count("processing") == 1
    with engine.connect() as conn:
        assert conn.scalar(sa.select(sa.func.count()).select_from(db.matches)) == 1
        assert resolve(conn, c, e, DAY)[0].status == "used"


def test_live_api_recovery(engine: sa.Engine, feed: list[Row], tmp_path: Path) -> None:
    weights = Path("data/tessdata/eng.traineddata")
    if not weights.exists():
        pytest.skip("Install OCR weights")
    (tmp_path / "tessdata").mkdir()
    shutil.copy(weights, tmp_path / "tessdata")
    c, _, data = inputs(feed[0])
    keys = {"EMP002": "a" * 40, "EMP001": "m" * 40}
    cfg = Settings(data_dir=tmp_path)
    body = c.model_dump(mode="json", exclude={"receipt_sha256", "employee_id"}) | dict(
        image_base64=base64.b64encode(data).decode()
    )
    headers = {"Authorization": "Bearer " + keys["EMP002"]}
    manager = {"Authorization": "Bearer " + keys["EMP001"]}
    with TestClient(create_app(cfg, engine, keys, today=lambda: DAY)) as api:
        for name in ("facts", "enterprise", "authorization_id", "submitted"):
            assert (
                api.post("/claims", headers=headers, json=body | {name: "fake"}).status_code == 422
            )
        with (
            patch.object(finance, "settle", side_effect=RuntimeError("crash")),
            pytest.raises(RuntimeError, match="crash"),
        ):
            api.post("/claims", headers=headers, json=body)
    with TestClient(create_app(cfg, engine, keys, today=lambda: DAY)) as api:
        result = api.post("/claims", headers=headers, json=body).json()
        assert result["status"] == "approved" and result["enterprise"] is None
        details = api.get("/claims/R800", headers=manager).json()
        assert details["enterprise"]["status"] == "matched"
        assert details["facts"]["checks"]["route"]
        repeated = api.post("/claims", headers=headers, json=body | dict(claim_id="retry")).json()
        assert repeated["status"] == "review"
        assert "TRANSACTION_USED" in {s["code"] for s in repeated["signals"]}
    with engine.connect() as conn:
        assert conn.scalar(sa.select(sa.func.count()).select_from(db.matches)) == 1


def test_denominators() -> None:
    rows = [dict(eligible=False, status="approved"), dict(eligible=True, status="review")]
    assert score(rows)["precision"] == 0 and score(rows)["false_approvals"] == 1
    assert score(rows[1:])["precision"] is None


def test_reviewer_cannot_erase_authorization(engine: sa.Engine, feed: list[Row]) -> None:
    from backend.domain.contracts import ReviewDecision

    c, e, data = inputs(next(row for row in feed if row["scenario"] == "personal"))
    with engine.connect() as conn:
        _, facts = resolve(conn, c, e, DAY)

    def save(revision: int, evidence: Evidence, answers: Facts) -> set[str]:
        decision = (
            ReviewDecision(
                claim_id=c.claim_id,
                reviewer_id="EMP001",
                action="request_correction",
                justification="Investigating original receipt",
            )
            if revision
            else None
        )
        result = finance.submit(
            engine,
            c,
            evidence,
            data,
            answers,
            load(),
            "reviewer" if revision else "ocr",
            use_enterprise=True,
            revision=revision,
            correction=decision,
            authorized=frozenset({"EMP001"}),
        )
        assert result.status == "review"
        return {s.code for s in result.signals}

    assert "ALL-03" in save(0, e, facts)
    override = facts.model_copy(update={"checks": facts.checks | {"personal": False}})
    assert "AUTHORIZATION_CONFLICT" in save(1, e, override)
    assert "TRANSACTION_REMOVED" in save(2, e.model_copy(update={"receipt_number": None}), override)


def test_atomic_match_rollback(engine: sa.Engine, feed: list[Row]) -> None:
    c, e, data = inputs(feed[0])
    finance.submit(
        engine, c, e, data, Facts(submitted=DAY, checks={}), load(), "ocr", use_enterprise=True
    )
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TRIGGER fail BEFORE INSERT ON audit_events "
            "WHEN NEW.event_type='approved' BEGIN SELECT RAISE(ABORT,'forced'); END"
        )
    with pytest.raises(sa.exc.IntegrityError, match="forced"):
        finance.settle(engine, c.claim_id, "approved")
    with engine.begin() as conn:
        assert not conn.scalar(sa.select(db.matches.c.claim_id))
        assert conn.scalar(sa.select(db.reservations.c.released_at)) is None
        conn.exec_driver_sql("DROP TRIGGER fail")
    for _ in range(2):
        finance.settle(engine, c.claim_id, "approved")
    with engine.connect() as conn:
        assert conn.scalar(sa.select(sa.func.count()).select_from(db.matches)) == 1
