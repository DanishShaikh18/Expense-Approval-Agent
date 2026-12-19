import base64
import hashlib
from datetime import date
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from backend import finance
from backend.api import create_app
from backend.core.config import Settings
from backend.database import schema as db
from backend.domain.contracts import Claim
from backend.domain.policy import REQUIRED, RISKS, Facts
from backend.workflow import Workflow

DATA = Path("data/fixtures/ocr/R019-clean.png").read_bytes()
DAY = date(2026, 4, 8)
KEYS = {"A": "a" * 40, "B": "b" * 40, "M": "m" * 40}
BODY: dict[str, Any] = dict(
    claim_id="trip",
    amount_minor=33349,
    currency="USD",
    expense_date=DAY.isoformat(),
    category="airfare",
    note="private-note",
    image_base64=base64.b64encode(DATA).decode(),
    mode="replay",
)
FACTS = Facts(submitted=DAY, checks={k: k in REQUIRED for k in REQUIRED | RISKS})
DECIDE = dict(revision=0, action="approve", justification="Original verified")


def token(user: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + KEYS[user]}


@pytest.fixture
def ledger(engine: sa.Engine) -> sa.Engine:
    with engine.begin() as c:
        c.execute(db.departments.insert(), dict(id="D", name="Demo"))
        c.execute(
            db.employees.insert(),
            [dict(id=k, department_id="D", role="manager" if k == "M" else "staff") for k in KEYS],
        )
        c.execute(db.categories.insert(), dict(id="airfare", name="Flight"))
        c.execute(
            db.budgets.insert(),
            dict(
                department_id="D",
                period=DAY.replace(day=1),
                category="airfare",
                currency="USD",
                cap_minor=100000,
            ),
        )
    return engine


def client(tmp_path: Path, ledger: sa.Engine) -> TestClient:
    return TestClient(create_app(Settings(data_dir=tmp_path), ledger, KEYS))


def test_restart(tmp_path: Path, ledger: sa.Engine) -> None:
    with client(tmp_path, ledger) as api:
        r = api.post("/claims", headers=token("A"), json=BODY)
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "review"
        assert api.post("/claims", headers=token("A"), json=BODY).json() == r.json()
        assert api.get("/claims/trip/receipt", headers=token("A")).content == DATA
    with client(tmp_path, ledger) as api:
        api.headers.update(token("M"))
        assert len(api.get("/claims?status=review").json()) == 1
        assert api.post("/claims/trip/review", json=DECIDE).status_code == 409
        evidence = api.get("/claims/trip").json()["evidence"]
        update = dict(
            evidence=evidence,
            facts=FACTS.model_dump(mode="json"),
            revision=0,
            justification="Verified itinerary and attached receipt",
        )
        result = api.post("/claims/trip/corrections", json=update)
        assert result.status_code == 200, result.text
        assert result.json()["status"] == "review" and not result.json()["signals"]
        assert api.post("/claims/trip/review", json=DECIDE).status_code == 409
    with client(tmp_path, ledger) as api:
        api.headers.update(token("M"))
        for _ in range(2):
            decision = api.post("/claims/trip/review", json=DECIDE | {"revision": 1})
            assert decision.json()["status"] == "approved", decision.text
        assert api.get("/claims/trip/budget").json()["remaining_minor"] == 66651
        history = api.get("/claims/trip/history").json()
        assert [r["event_type"] for r in history] == ["assessed", "revision-1", "approved"]
        trace = api.get("/claims/trip/trace")
        assert "private-note" not in trace.text and BODY["image_base64"] not in trace.text
        nodes = [n["node"] for n in trace.json()["nodes"]]
        assert nodes.count("assess") == 2
        assert {"policy", "risk", "budget", "finalize"} <= set(nodes)


def test_roles(tmp_path: Path, ledger: sa.Engine) -> None:
    with client(tmp_path, ledger) as api:
        assert api.get("/claims").status_code == 401
        assert api.post("/claims", headers=token("A"), json=BODY).status_code == 200
        assert api.get("/claims/trip", headers=token("B")).status_code == 404
        assert api.get("/claims", headers=token("B")).json() == []
        assert api.post("/claims/trip/review", headers=token("A"), json=DECIDE).status_code == 403
        assert api.get("/claims/trip/trace", headers=token("A")).status_code == 403
        assert (
            api.post("/claims", headers=token("A"), json=BODY | {"amount_minor": 1}).status_code
            == 409
        )
        invalid = api.post("/claims", headers=token("A"), json=BODY | {"employee_id": "B"})
        assert invalid.status_code == 422 and "private-note" not in invalid.text
        r = api.post("/claims/trip/review", headers=token("M"), json=DECIDE | {"action": "reject"})
        assert r.json()["status"] == "rejected"


def claim() -> Claim:
    return Claim(
        claim_id="auto",
        employee_id="A",
        receipt_sha256=hashlib.sha256(DATA).hexdigest(),
        category="airfare",
        expense_date=DAY,
        currency="USD",
        amount_minor=33349,
    )


@pytest.mark.parametrize("stage", ["submit", "settle"])
def test_interrupted_commit(tmp_path: Path, ledger: sa.Engine, stage: str) -> None:
    cfg = Settings(data_dir=tmp_path)
    flow = Workflow(ledger, cfg, frozenset({"M"}))
    original = getattr(finance, stage)

    def crash(*args: Any, **kwargs: Any) -> None:
        original(*args, **kwargs)
        raise RuntimeError("simulated interruption")

    try:
        with patch.object(finance, stage, crash), pytest.raises(RuntimeError, match="simulated"):
            flow.start(claim(), DATA, "replay", FACTS)
    finally:
        flow.close()
    flow = Workflow(ledger, cfg, frozenset({"M"}))
    try:
        assert flow.recover() == ["auto"]
        assert not flow.recover()
        assert flow.state("auto")["status"] == "approved"
        with ledger.connect() as c:
            assert c.scalar(sa.select(sa.func.count()).select_from(db.audit)) == 2
            assert finance.balance(c, "D", claim()).remaining_minor == 66651
    finally:
        flow.close()


def test_bad_inputs_and_missing_ocr(tmp_path: Path, ledger: sa.Engine) -> None:
    with client(tmp_path, ledger) as api:
        api.headers.update(token("A"))
        assert api.post("/claims", json=BODY | {"image_base64": "!"}).status_code == 422
        assert api.post("/claims", json=BODY | {"mode": "text"}).status_code == 409
        assert api.post("/claims", json=BODY | {"category": "misc"}).status_code == 409
        assert api.post("/claims", json=BODY | {"amount_minor": 0}).status_code == 422
        bad = base64.b64encode(DATA + b"changed").decode()
        assert api.post("/claims", json=BODY | {"image_base64": bad}).status_code == 409
        result = api.post("/claims", json=BODY | {"mode": "ocr"})
        assert result.json()["status"] == "review"
        assert result.json()["evidence"]["quality_flags"] == ["EXTRACTION_FAILED"]
        assert api.post("/recover").status_code == 403
        answer = api.post(
            "/policies/search",
            json=dict(day=DAY.isoformat(), question="Flight ticket", method="keyword"),
        )
        assert "us-v1.json#AIRFARE-01" in answer.json()["answer"]


def test_revision_retries_and_self_review(tmp_path: Path, ledger: sa.Engine) -> None:
    with client(tmp_path, ledger) as api:
        api.headers.update(token("M"))
        assert api.post("/claims", json=BODY | {"claim_id": "mine"}).status_code == 200
        assert api.post("/claims/mine/review", json=DECIDE).status_code == 403
        api.post("/claims", headers=token("A"), json=BODY)
        evidence = api.get("/claims/trip").json()["evidence"]
        correction = dict(
            justification="Manual inspection",
            revision=0,
            facts=FACTS.model_dump(mode="json"),
            evidence=evidence,
        )
        for _ in range(2):
            response = api.post("/claims/trip/corrections", json=correction)
            assert response.json()["revision"] == 1, response.text
        assert api.post("/claims/trip/review", json=DECIDE | {"revision": 1}).status_code == 409
        with ledger.connect() as c:
            assert c.scalar(sa.select(sa.func.count()).select_from(db.extractions)) == 3


def test_automatic_recovery_of_expired_hold(tmp_path: Path, ledger: sa.Engine) -> None:
    from datetime import datetime

    cfg = Settings(data_dir=tmp_path)
    flow = Workflow(ledger, cfg, frozenset({"M"}))
    try:
        with (
            patch.object(finance, "settle", side_effect=RuntimeError("lost worker")),
            pytest.raises(RuntimeError, match="lost worker"),
        ):
            flow.start(claim(), DATA, "replay", FACTS)
    finally:
        flow.close()
    with ledger.begin() as c:
        c.execute(db.reservations.update().values(created_at=datetime(2020, 1, 1)))
    with client(tmp_path, ledger) as api:
        api.headers.update(token("M"))
        assert api.get("/claims/auto").json()["status"] == "review"
        assert api.get("/claims/auto/budget").json()["remaining_minor"] == 100000
        assert api.post("/recover").json()["resumed"] == []
        assert api.post("/claims/auto/review", json=DECIDE).json()["status"] == "approved"


def test_concurrent_requests(tmp_path: Path, ledger: sa.Engine) -> None:
    from concurrent.futures import ThreadPoolExecutor

    with client(tmp_path, ledger) as api:

        def submit(_: int) -> int:
            return api.post("/claims", headers=token("A"), json=BODY).status_code

        with ThreadPoolExecutor(4) as pool:
            assert list(pool.map(submit, range(4))) == [200] * 4
        with ledger.connect() as c:
            for table in (db.audit, db.runs, db.receipts):
                assert c.scalar(sa.select(sa.func.count()).select_from(table)) == 1
            assert c.scalar(sa.select(sa.func.count()).select_from(db.checks)) == 3


def test_rebuild_missing_projection(tmp_path: Path, ledger: sa.Engine) -> None:
    with client(tmp_path, ledger) as api:
        with patch.object(
            Workflow,
            "sync_run",
            side_effect=sa.exc.OperationalError(
                "private-note", {}, RuntimeError("disk unavailable")
            ),
        ):
            failed = api.post("/claims", headers=token("A"), json=BODY)
            assert failed.status_code == 503 and "private-note" not in failed.text
    with client(tmp_path, ledger) as api:
        assert len(api.get("/claims", headers=token("A")).json()) == 1


def test_local_ocr_path(tmp_path: Path, ledger: sa.Engine) -> None:
    import shutil

    weights = Path("data/tessdata/eng.traineddata")
    if not weights.exists():
        pytest.skip("Install OCR weights")
    (tmp_path / "tessdata").mkdir()
    shutil.copy(weights, tmp_path / "tessdata")
    with client(tmp_path, ledger) as api:
        result = api.post("/claims", headers=token("A"), json=BODY | {"mode": "ocr"})
        assert result.json()["evidence"]["total_minor"] == 33349
        assert result.json()["evidence"]["items"]
        assert result.json()["status"] == "review"


def test_crash_after_manual_commit(tmp_path: Path, ledger: sa.Engine) -> None:
    commit = finance.settle

    def crash(*args: Any, **kwargs: Any) -> None:
        commit(*args, **kwargs)
        raise RuntimeError("worker interrupted")

    with client(tmp_path, ledger) as api:
        api.post("/claims", headers=token("A"), json=BODY).raise_for_status()
        with (
            patch.object(finance, "settle", crash),
            pytest.raises(RuntimeError, match="worker interrupted"),
        ):
            api.post("/claims/trip/review", headers=token("M"), json=DECIDE | {"action": "reject"})
    with client(tmp_path, ledger) as api:
        api.headers.update(token("M"))
        assert api.get("/claims/trip").json()["status"] == "rejected"
        assert api.post("/claims/trip/review", json=DECIDE).status_code == 409
        assert len(api.get("/claims/trip/history").json()) == 2
        with ledger.connect() as conn:
            assert conn.scalar(sa.select(sa.func.count()).select_from(db.reviews)) == 1


def test_manual_correction_must_preserve_claim(tmp_path: Path, ledger: sa.Engine) -> None:
    with client(tmp_path, ledger) as api:
        api.post("/claims", headers=token("A"), json=BODY).raise_for_status()
        api.headers.update(token("M"))
        original = api.get("/claims/trip").json()
        update = dict(
            revision=0,
            justification="Corrected extraction",
            facts=FACTS.model_dump(mode="json"),
            evidence=original["evidence"] | {"total_minor": 1},
        )
        bad = update | {"facts": update["facts"] | {"submitted": "2026-04-09"}}
        assert api.post("/claims/trip/corrections", json=bad).status_code == 409
        revised = api.post("/claims/trip/corrections", json=update).raise_for_status().json()
        assert "AMOUNT_MISMATCH" in [s["code"] for s in revised["signals"]]
        assert revised["claim"] == original["claim"]
        assert api.post("/claims/trip/review", json=DECIDE | {"revision": 1}).status_code == 409
        assert api.get("/claims/trip/budget").json()["reserved_minor"] == 0
        with ledger.connect() as conn:
            totals = conn.scalars(sa.select(db.extractions.c.evidence)).all()
            assert sorted(e["total_minor"] for e in totals) == [1, 33349]


def test_dashboard(tmp_path: Path, ledger: sa.Engine) -> None:
    with client(tmp_path, ledger) as api:
        api.headers.update(token("A"))
        assert api.get("/session").json()["manager"] is False
        assert api.post("/claims", json=BODY).is_success
        assert api.get("/overview").json()["rows"][0]["amount"] == 33349
        assert api.get("/claims/trip/progress").json()["stage"] == "review"
        assert not api.get("/claims").json()[0]["reviewed"]
        assert not api.get("/overview").json()["budgets"]
        assert len(api.get("/evaluations").json()["models"]) == 3
        path = "/claims/trip/"
        msg = dict(revision=0, justification="Why this flight?")
        assert api.post(path + "clarifications", json=msg).status_code == 403
        assert api.get(path + "context").status_code == 403
        assert api.post(path + "investigate", json={"topic": "flags"}).status_code == 403
        api.headers.update(token("B"))
        assert not api.get("/overview").json()["rows"]
        assert api.get("/claims/trip/progress").status_code == 404
        assert api.post(path + "clarifications", json=msg).status_code == 404
        api.headers.update(token("M"))
        assert api.get("/overview").json()["budgets"][0]["cap"] == 100000
        assert "itinerary" in api.get(path + "context").json()["checks"]
        for _ in range(2):
            assert len(api.post(path + "clarifications", json=msg).json()["discussion"]) == 1
        api.headers.update(token("A"))
        msg["justification"] = "Client visit"
        assert len(api.post(path + "clarifications", json=msg).json()["discussion"]) == 2
        api.headers.update(token("M"))
        before = api.get(path + "history").json()
        assert api.post(path + "investigate", json={"topic": "approve"}).status_code == 422
        assert (
            api.post(path + "investigate", json={"topic": "budget", "action": "reject"}).status_code
            == 422
        )
        if api.get("/session").json()["assistant"]:
            for topic in ("flags", "similar", "policy", "budget"):
                data = api.post(path + "investigate", json={"topic": topic, "extra_minor": 100})
                assert data.is_success and data.json()["answer"]
                assert data.json()["claim_id"] == "trip" and "private-note" not in data.text
                if topic == "policy":
                    assert "ALL-01" in data.text
                if topic == "budget":
                    assert "999.00" in data.text
        assert api.get(path + "history").json() == before
