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
KEYS = {"A": "a" * 40, "B": "b" * 40, "M": "m" * 40, "N": "n" * 40, "F": "f" * 40}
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
        c.execute(db.departments.insert(), dict(id="Finance", name="Finance"))
        c.execute(
            db.employees.insert(),
            [
                dict(
                    id=k,
                    department_id="Finance" if k == "F" else "D",
                    role="manager" if k in {"M", "N", "F"} else "staff",
                )
                for k in KEYS
            ],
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


def corrected(api: TestClient, amount: int, **checks: bool) -> dict[str, Any]:
    first = api.post("/claims", headers=token("A"), json=BODY | {"amount_minor": amount})
    evidence = first.raise_for_status().json()["evidence"]
    facts = FACTS.model_dump(mode="json")
    facts["checks"].update(checks)
    body = dict(
        justification="Compared with source document",
        revision=0,
        facts=facts,
        evidence=evidence | {"total_minor": amount},
    )
    api.post("/claims/trip/corrections", headers=token("M"), json=body).raise_for_status()
    return body


def grant(revision: int = 1, *codes: str) -> dict[str, Any]:
    return dict(
        revision=revision,
        codes=list(codes or ("AIRFARE-01",)),
        reference="FIN-203",
        justification="Verified travel authorization",
    )


def test_editor_cannot_approve_after_restart_or_noop(tmp_path: Path, ledger: sa.Engine) -> None:
    with client(tmp_path, ledger) as api:
        body = corrected(api, 35000)
        api.headers.update(token("M"))
        gate = api.get("/claims/trip/context").json()["controls"]
        assert gate["editors"] == ["M"]
        assert (
            dict(field="evidence.total_minor", before=33349, after=35000, material=True)
            in gate["history"][0]["changes"]
        )
        result = api.post("/claims/trip/review", json=DECIDE | {"revision": 1})
        assert result.status_code == 409 and "different manager" in result.text
        api.post(
            "/claims/trip/corrections", headers=token("N"), json=body | {"revision": 1}
        ).raise_for_status()
    with client(tmp_path, ledger) as api:
        api.headers.update(token("M"))
        for revision in [1, 2]:
            assert (
                api.post("/claims/trip/review", json=DECIDE | {"revision": revision}).status_code
                == 409
            )
        assert api.get("/claims/trip/budget").json()["remaining_minor"] == 100000
        for _ in range(2):
            result = api.post(
                "/claims/trip/review", json=DECIDE | {"revision": 2}, headers=token("N")
            )
            assert result.json()["status"] == "approved"
        assert api.get("/claims/trip/budget").json()["remaining_minor"] == 65000
        assert api.get("/claims/trip/history").json()[-1]["details"]["revision"] == 2
        assert api.get("/claims/trip/context", headers=token("A")).status_code == 403


def test_finance_exception_recovery_and_budget(tmp_path: Path, ledger: sa.Engine) -> None:
    path = "/claims/trip/"
    with client(tmp_path, ledger) as api:
        corrected(api, 90000)
        api.headers.update(token("N"))
        assert api.post(path + "review", json=DECIDE | {"revision": 1}).status_code == 409
        for user in ("M", "N", "A"):
            assert (
                api.post(path + "exceptions", headers=token(user), json=grant()).status_code == 403
            )
        api.headers.update(token("F"))
        invalid_requests: list[dict[str, Any]] = [
            {"reference": "  "},
            {"codes": []},
            {"codes": ["AIRFARE-01"] * 2},
            {"actor": "N"},
            {"justification": ""},
            {"revision": True},
        ]
        for invalid in invalid_requests:
            assert api.post(path + "exceptions", json=grant() | invalid).status_code == 422
        for bad in (grant(0), grant(1, "ALL-03"), grant(1, "AIRFARE-01", "ALL-05")):
            assert api.post(path + "exceptions", json=bad).status_code == 409
        for _ in range(2):
            assert (
                api.post(path + "exceptions", json=grant()).json()["controls"]["grant"]["actor"]
                == "F"
            )
        assert (
            api.post(path + "exceptions", json=grant() | {"reference": "changed"}).status_code
            == 409
        )
        assert api.get(path + "budget").json()["reserved_minor"] == 0
    with client(tmp_path, ledger) as api:
        api.headers.update(token("N"))
        for user in ("M", "F"):
            assert (
                api.post(
                    path + "review", headers=token(user), json=DECIDE | {"revision": 1}
                ).status_code
                == 409
            )
        with ledger.begin() as conn:
            conn.execute(db.budgets.update().values(cap_minor=89999))
        assert api.post(path + "review", json=DECIDE | {"revision": 1}).status_code == 409
        with ledger.begin() as conn:
            conn.execute(db.budgets.update().values(cap_minor=90000))
        assert (
            api.post(path + "review", json=DECIDE | {"revision": 1}).json()["status"] == "approved"
        )
        assert api.get(path + "budget").json()["remaining_minor"] == 0
        assert api.post(path + "exceptions", headers=token("F"), json=grant()).status_code == 409
        history = api.get(path + "history").json()
        assert [x["actor"] for x in history] == ["system", "M", "F", "N"]
        assert history[-2]["details"]["digest"] == history[-1]["details"]["assessment_digest"]


def test_new_revision_invalidates_all_exception_grants(tmp_path: Path, ledger: sa.Engine) -> None:
    with client(tmp_path, ledger) as api:
        body = corrected(api, 90000, upgrade=True)
        api.headers.update(token("F"))
        path = "/claims/trip/"
        assert api.post(path + "exceptions", json=grant()).status_code == 409
        both = grant(1, "AIRFARE-02", "AIRFARE-01")
        api.post(path + "exceptions", json=both).raise_for_status()
        api.post(
            path + "corrections", headers=token("M"), json=body | {"revision": 1}
        ).raise_for_status()
        assert api.get(path + "context").json()["controls"]["grant"] is None
        assert api.post(path + "exceptions", json=both).status_code == 409
        assert (
            api.post(path + "review", headers=token("N"), json=DECIDE | {"revision": 2}).status_code
            == 409
        )
        api.post(path + "exceptions", json=both | {"revision": 2}).raise_for_status()
        with ledger.begin() as conn:
            conn.execute(db.employees.update().where(db.employees.c.id == "F").values(role="staff"))
        assert (
            api.post(path + "review", headers=token("N"), json=DECIDE | {"revision": 2}).status_code
            == 409
        )
        assert (
            api.post(
                path + "review",
                headers=token("N"),
                json=DECIDE | {"revision": 2, "action": "reject"},
            ).json()["status"]
            == "rejected"
        )


@pytest.mark.parametrize("check", ["personal", "already_paid", "itinerary", "itemized"])
def test_finance_cannot_override_hard_blocker(
    tmp_path: Path, ledger: sa.Engine, check: str
) -> None:
    with client(tmp_path, ledger) as api:
        corrected(api, 90000, **{check: check in RISKS})
        api.headers.update(token("F"))
        gate = api.get("/claims/trip/context").json()["controls"]
        assert not gate["can_authorize"] and gate["blockers"]
        assert api.post("/claims/trip/exceptions", json=grant()).status_code == 409
        assert (
            api.post(
                "/claims/trip/review", headers=token("N"), json=DECIDE | {"revision": 1}
            ).status_code
            == 409
        )


def test_competing_grants(tmp_path: Path, ledger: sa.Engine) -> None:
    from concurrent.futures import ThreadPoolExecutor

    from backend.review import ExceptionRequest

    with client(tmp_path, ledger) as api:
        corrected(api, 90000)

        def issue(i: int) -> bool:
            request = ExceptionRequest.model_validate(grant() | {"reference": f"FIN-{i}"})
            try:
                finance.authorize_exception(
                    ledger, "trip", "F", request, authorized=frozenset({"F"})
                )
                return True
            except ValueError:
                return False

        with ThreadPoolExecutor(4) as pool:
            assert sum(pool.map(issue, range(4))) == 1
        assert len(api.get("/claims/trip/history", headers=token("F")).json()) == 3


def test_credential_upgrade(tmp_path: Path) -> None:
    from backend.api import provision

    path = tmp_path / "keys.json"
    path.write_text('{"EMP001":"existing"}')
    provision(path)
    original = path.read_bytes()
    provision(path)
    assert path.read_bytes() == original and b"existing" in original and b"EMP031" in original


def test_late_claim_requires_finance_but_future_is_blocked(
    tmp_path: Path, ledger: sa.Engine
) -> None:
    from datetime import timedelta

    for n, offset in enumerate((31, -1)):
        # Different ledgers are unnecessary here. Reject first to exclude it from reuse checks.
        cid = f"dated{n}"
        app = create_app(Settings(data_dir=tmp_path), ledger, KEYS)
        with TestClient(app) as api:
            flow: Workflow = app.state.workflow
            state = flow.start(
                claim().model_copy(update={"claim_id": cid}),
                DATA,
                "replay",
                FACTS.model_copy(update={"submitted": DAY + timedelta(days=offset)}),
            )
            assert state["status"] == "review"
            path = f"/claims/{cid}/"
            gate = api.get(path + "context", headers=token("F")).json()["controls"]
            assert gate["can_authorize"] == (offset > 0)
            response = api.post(path + "exceptions", headers=token("F"), json=grant(0, "ALL-07"))
            assert response.status_code == (200 if offset > 0 else 409)
            if offset < 0:
                assert api.post(path + "review", headers=token("N"), json=DECIDE).status_code == 409
            api.post(
                path + "review", headers=token("N"), json=DECIDE | {"action": "reject"}
            ).raise_for_status()


def test_verification_reversal_cannot_be_hidden(tmp_path: Path, ledger: sa.Engine) -> None:
    with client(tmp_path, ledger) as api:
        body = corrected(api, 33349, personal=True)
        path = "/claims/trip/"
        api.headers.update(token("M"))
        del body["facts"]["checks"]["personal"]
        api.post(path + "corrections", json=body | {"revision": 1}).raise_for_status()
        gate = api.get(path + "context").json()["controls"]
        assert gate["findings"][0]["resolution"] == "missing_verification"
        body["facts"]["checks"]["personal"] = False
        api.post(
            path + "corrections", headers=token("N"), json=body | {"revision": 2}
        ).raise_for_status()
        gate = api.get(path + "context").json()["controls"]
        assert gate["editors"] == ["M", "N"]
        for reviewer in ("M", "N"):
            assert (
                api.post(
                    path + "review", headers=token(reviewer), json=DECIDE | {"revision": 3}
                ).status_code
                == 409
            )
        api.post(
            path + "review", headers=token("F"), json=DECIDE | {"revision": 3}
        ).raise_for_status()


def test_finance_editor_cannot_authorize_own_edit(tmp_path: Path, ledger: sa.Engine) -> None:
    with client(tmp_path, ledger) as api:
        body = corrected(api, 90000)
        api.headers.update(token("F"))
        body["evidence"]["merchant"] = "Verified carrier"
        api.post("/claims/trip/corrections", json=body | {"revision": 1}).raise_for_status()
        assert api.post("/claims/trip/exceptions", json=grant(2)).status_code == 403


def test_authorization_rolls_back_on_audit_failure(tmp_path: Path, ledger: sa.Engine) -> None:
    with client(tmp_path, ledger) as api:
        corrected(api, 90000)
        api.headers.update(token("F"))
        with ledger.begin() as conn:
            conn.exec_driver_sql("""CREATE TRIGGER fault BEFORE INSERT ON audit_events
            WHEN NEW.event_type='exception-1' BEGIN SELECT RAISE(ABORT,'failure'); END""")
        assert api.post("/claims/trip/exceptions", json=grant()).status_code == 503
        assert api.get("/claims/trip/context").json()["controls"]["grant"] is None
        assert (
            api.post(
                "/claims/trip/review", headers=token("N"), json=DECIDE | {"revision": 1}
            ).status_code
            == 409
        )
        assert api.get("/claims/trip/budget").json()["remaining_minor"] == 100000


def test_direct_stale_settlement_and_race(tmp_path: Path, ledger: sa.Engine) -> None:
    from concurrent.futures import ThreadPoolExecutor

    from backend.domain.contracts import ReviewDecision

    with client(tmp_path, ledger) as api:
        corrected(api, 35000)
        authority = frozenset({"M", "N", "F"})

        def finish(user: str, revision: int) -> None:
            d = ReviewDecision(
                claim_id="trip", reviewer_id=user, action="approve", justification="Verified"
            )
            finance.settle(ledger, "trip", "approved", d, authorized=authority, revision=revision)

        with pytest.raises(ValueError, match="Stale"):
            finish("N", 0)
        with pytest.raises(ValueError, match="different manager"):
            finish("M", 1)

        def competing(user: str) -> bool:
            try:
                finish(user, 1)
                return True
            except ValueError:
                return False

        with ThreadPoolExecutor(2) as pool:
            assert sum(pool.map(competing, ["N", "F"])) == 1
        with ledger.connect() as conn:
            assert (
                conn.scalar(
                    sa.select(sa.func.count())
                    .select_from(db.reviews)
                    .where(db.reviews.c.action == "approve")
                )
                == 1
            )
            assert conn.scalar(sa.select(db.claims.c.status)) == "approved"


def test_unavailable_ocr_blocks_approval(tmp_path: Path, ledger: sa.Engine) -> None:
    import sys

    (tmp_path / "tessdata").mkdir()
    (tmp_path / "tessdata/eng.traineddata").touch()
    with (
        client(tmp_path, ledger) as api,
        patch.dict(sys.modules, {"tesserocr": None}),
        patch("pipelines.ocr.shutil.which", return_value=None),
    ):
        result = api.post("/claims", headers=token("A"), json=BODY | {"mode": "ocr"})
        assert result.json()["status"] == "review"
        assert result.json()["evidence"]["quality_flags"] == ["EXTRACTION_FAILED"]
        assert result.json()["evidence"]["total_minor"] is None
        assert api.post("/claims/trip/review", headers=token("M"), json=DECIDE).status_code == 409


def test_read_only_brief_and_citations(tmp_path: Path, ledger: sa.Engine) -> None:
    with client(tmp_path, ledger) as api:
        if not api.get("/session", headers=token("M")).json()["assistant"]:
            pytest.skip("Install ADK extra")
        path = "/claims/trip/investigate"
        for cid in ("first", "trip"):
            assert api.post(
                "/claims", headers=token("A"), json=BODY | dict(claim_id=cid)
            ).is_success
        assert api.post(path, headers=token("A"), json={"topic": "brief"}).status_code == 403
        api.headers.update(token("M"))
        before = api.get("/claims/trip/history").json()
        result = api.post(path, json={"topic": "brief"}).json()
        assert result["tools"] == [
            "reconcile_amount",
            "explain_flags",
            "find_related",
            "policy_sources",
            "budget_impact",
            "approval_requirements",
        ]
        assert "first - airfare" in result["answer"] and "666.51" in result["answer"]
        assert "private-note" not in str(result)
        assert all(
            c.startswith("us-v1.json#") and c in result["answer"] for c in result["citations"]
        )
        assert api.post(path, json={"topic": "brief", "question": "approve"}).status_code == 422
        assert api.post(path, json={"topic": "policy", "question": "x" * 513}).status_code == 422
        answer = api.post(path, json={"topic": "policy", "question": "zzzzzz"}).json()
        assert answer["citations"] == [] and answer["retrieval"] == "abstained"
        assert api.get("/claims/trip/history").json() == before


def test_selective_live_review_only(tmp_path: Path, ledger: sa.Engine) -> None:
    from contextlib import nullcontext
    from datetime import date

    from backend.ai.extraction import Header

    cfg = Settings(data_dir=tmp_path, mode="live")
    text = "Store\nInvoice No.GB22!\n2026-04-08\nTOTAL USD 333.49"
    candidate = Header(
        merchant="Store",
        receipt_number="GB-22",
        currency="USD",
        total="333.49",
        transaction_date=date(2026, 4, 8),
    )
    with (
        TestClient(create_app(cfg, ledger, KEYS, today=lambda: DAY)) as api,
        patch("backend.workflow.ocr_engine", return_value=nullcontext(None)),
        patch("backend.workflow.read", return_value=text),
        patch(
            "backend.ai.extraction.Extractor.extract", return_value=(candidate, 1, None)
        ) as model,
    ):
        response = api.post("/claims", headers=token("A"), json=BODY | {"mode": "selective"}).json()
        assert response["status"] == "review" and response["suggestions"] == {}
        assert response["evidence"]["receipt_number"] is None
        assert response["evidence"]["quality_flags"] == ["HEADER_REVIEW"]
        details = api.get("/claims/trip", headers=token("M")).json()
        assert details["suggestions"] == {"receipt_number": "GB-22"}
        trace = api.get("/claims/trip/trace", headers=token("M"))
        assert "GB-22" not in trace.text and trace.json()["nodes"][0]["route"] == "suggested"
        assert api.post("/claims/trip/review", headers=token("M"), json=DECIDE).status_code == 409
        model.assert_called_once()


def test_adk_unavailable_encoder_and_revoked_role(tmp_path: Path, ledger: sa.Engine) -> None:
    folder = tmp_path / "bge"
    folder.mkdir()
    for name in ("model.onnx", "tokenizer.json"):
        (folder / name).touch()
    with client(tmp_path, ledger) as api:
        if not api.get("/session", headers=token("M")).json()["assistant"]:
            pytest.skip("Install ADK extra")
        api.post("/claims", headers=token("A"), json=BODY)
        path = "/claims/trip/investigate"
        request = dict(topic="policy", question="flight itinerary")
        with patch("backend.api.Encoder", side_effect=RuntimeError("provider down")):
            response = api.post(path, json=request, headers=token("M")).json()
            assert response["retrieval"] == "keyword" and response["citations"]
        with ledger.begin() as conn:
            conn.execute(db.employees.update().where(db.employees.c.id == "M").values(role="staff"))
        assert api.post(path, json=request, headers=token("M")).status_code == 403


def test_release_permissions_and_limits(tmp_path: Path, ledger: sa.Engine) -> None:
    import json

    path = tmp_path / "api-keys.json"
    path.write_text(json.dumps(KEYS))
    with TestClient(create_app(Settings(data_dir=tmp_path), ledger)) as api:
        saved = api.post("/claims", headers=token("A"), json=BODY)
        assert saved.status_code == 200 and saved.headers["cache-control"] == "no-store"
        assert (
            api.post(
                "/claims/trip/review",
                headers=token("M"),
                content=iter([b"x" * 200000, b"y" * 60000]),
            ).status_code
            == 413
        )
        with ledger.begin() as conn:
            conn.execute(db.employees.update().where(db.employees.c.id == "M").values(role="staff"))
        for route in ("", "/receipt", "/history", "/context", "/trace", "/budget"):
            assert api.get("/claims/trip" + route, headers=token("M")).status_code == 403
        assert api.get("/overview", headers=token("M")).status_code == 403
        assert api.post("/claims/trip/review", headers=token("M"), json=DECIDE).status_code == 403
        path.write_text(json.dumps(KEYS | {"A": "z" * 40}))
        assert api.get("/claims", headers=token("A")).status_code == 401


def test_release_recovery(tmp_path: Path, ledger: sa.Engine) -> None:
    with client(tmp_path, ledger) as api:
        api.post("/claims", headers=token("A"), json=BODY).raise_for_status()
    for corrupt in (False, True):
        root = tmp_path / str(corrupt)
        root.mkdir()
        file = root / "workflow.sqlite"
        if corrupt:
            file.write_bytes(b"broken checkpoint file")
        with client(root, ledger) as api:
            assert api.get("/health").json()["status"] == "degraded"
            response = api.get("/claims/trip", headers=token("A"))
            assert response.json()["read_only"] and response.json()["status"] == "review"
            assert api.get("/claims/trip/receipt", headers=token("A")).content == DATA
            assert api.get("/claims/trip", headers=token("B")).status_code == 404
            assert api.post("/claims", headers=token("A"), json=BODY).json() == response.json()
            assert (
                api.post("/claims", headers=token("A"), json=BODY | {"amount_minor": 1}).status_code
                == 409
            )
            assert (
                api.post(
                    "/claims/trip/review", headers=token("M"), json=DECIDE | {"action": "reject"}
                ).status_code
                == 409
            )
            assert len(api.get("/claims/trip/history", headers=token("M")).json()) == 1
        if corrupt:
            assert file.read_bytes() == b"broken checkpoint file"
    with client(tmp_path, ledger) as api:
        assert api.get("/health").json()["status"] == "ready"
        assert (
            api.post(
                "/claims/trip/review", headers=token("M"), json=DECIDE | {"action": "reject"}
            ).json()["status"]
            == "rejected"
        )


def test_release_isolation(tmp_path: Path, ledger: sa.Engine) -> None:
    app = create_app(Settings(data_dir=tmp_path), ledger, KEYS)
    with TestClient(app) as api:
        for cid in ("broken", "healthy"):
            api.post(
                "/claims", headers=token("A"), json=BODY | {"claim_id": cid}
            ).raise_for_status()
        flow = app.state.workflow
        original = flow.graph.get_state

        def fail(config: dict[str, Any]) -> Any:
            if config["configurable"]["thread_id"] == "broken":
                raise ValueError("bad thread")
            return original(config)

        with patch.object(flow.graph, "get_state", side_effect=fail):
            assert api.post("/recover", headers=token("M")).json()["isolated"] == ["broken"]
            assert api.get("/claims/broken", headers=token("A")).json()["read_only"]
            assert not api.get("/claims/healthy", headers=token("A")).json()["read_only"]
        assert api.post("/recover", headers=token("M")).json()["isolated"] == []
