from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
import sqlalchemy as sa
from pydantic import ValidationError

from backend.ai.policy_search import Search, answer, choose
from backend.core.config import Settings
from backend.database import schema
from backend.domain.contracts import Claim, Evidence
from backend.domain.policy import REQUIRED, RISKS, Facts, Policy, Rule, evaluate, load, select
from evaluations.retrieval import score
from pipelines.policies import Encoder, fingerprint, ingest, sections, tokenize

DAY = date(2026, 7, 1)
POLICIES = load()
CHECKS = {k: k in REQUIRED for k in REQUIRED | RISKS}


def run(
    amount: int = 6000,
    day: date = DAY,
    category: str = "meals",
    delay: int = 0,
    currency: str = "USD",
    tip: int | None = 1000,
    checks: dict[str, bool] | None = None,
    attendees: int | None = 1,
    nights: int | None = 1,
) -> dict[str, str]:
    claim = Claim.model_validate(
        dict(
            claim_id="C",
            employee_id="E",
            category=category,
            amount_minor=amount,
            expense_date=day,
            currency=currency,
            receipt_sha256="a" * 64,
        )
    )
    evidence = Evidence(
        merchant="Cafe",
        transaction_date=day,
        total_minor=amount,
        currency=currency,
        subtotal_minor=5000,
        tip_minor=tip,
    )
    facts = Facts(
        submitted=day + timedelta(days=delay),
        attendees=attendees,
        nights=nights,
        checks=checks if checks is not None else CHECKS,
    )
    return {f.code: f.action for f in evaluate(POLICIES, claim, evidence, facts)}


@pytest.mark.parametrize("rule", [r for r in POLICIES[1].rules if r.limit], ids=lambda r: r.id)
def test_caps(rule: Rule) -> None:
    assert rule.limit
    assert not run(rule.limit, category=rule.category)
    assert run(rule.limit + 1, category=rule.category) == {rule.id: "review"}


@pytest.mark.parametrize(
    "rule", [r for r in POLICIES[1].rules if r.fact in CHECKS], ids=lambda r: r.id
)
def test_verified_checks_and_missing_inputs(rule: Rule) -> None:
    assert rule.fact
    category = "meals" if rule.category == "all" else rule.category
    checks = CHECKS.copy()
    checks[rule.fact] = not checks[rule.fact]
    assert run(category=category, checks=checks, attendees=2) == {rule.id: rule.action}
    del checks[rule.fact]
    assert run(category=category, checks=checks, attendees=2) == {rule.id: "review"}


def test_dates_and_units() -> None:
    assert run(6001, DAY - timedelta(days=1)) == {"MEALS-01": "review"}
    assert not run(7500, delay=30)
    assert run(delay=31) == run(delay=-1) == {"ALL-07": "review"}
    assert not run(15000, attendees=2)
    assert not run(50000, category="hotel", nights=2)
    assert run(50001, category="hotel", nights=2) == {"HOTEL-01": "review"}
    assert run(attendees=None)["MEALS-01"] == "review"
    assert run(tip=None) == run(tip=1001) == {"MEALS-04": "review"}
    assert run(currency="EUR")["ALL-06"] == "review"
    assert run(day=date(2027, 1, 1)) == run(category="unknown") == {"MISSING_POLICY": "review"}
    assert select((), DAY) is None


def test_missing_and_conflicting_information() -> None:
    assert set(run(checks={}).values()) == {"review"}
    assert run(checks=CHECKS | {"alcohol": True, "exception": True}) == {
        "MEALS-02": "exclude",
        "ALL-05": "review",
    }
    with pytest.raises(ValidationError):
        Facts.model_validate(dict(submitted=DAY, checks={"personal": "false"}))
    with pytest.raises(ValidationError):
        Policy.model_validate(POLICIES[0].model_dump() | {"rules": POLICIES[0].rules[:-1]})


def test_overlap(tmp_path: Path) -> None:
    for p in POLICIES:
        (tmp_path / f"{p.version}.json").write_text(
            p.model_copy(update={"start": date(2025, 1, 1)}).model_dump_json()
        )
    with pytest.raises(ValueError, match="Ambiguous"):
        load(tmp_path)


def test_ingestion() -> None:
    engine = sa.create_engine("sqlite://")
    schema.policies.create(engine)
    ingest(engine, POLICIES)
    ingest(engine, POLICIES)
    with pytest.raises(ValueError, match="new version"):
        ingest(engine, (POLICIES[1].model_copy(update={"end": date(2028, 1, 1)}),))
    with engine.connect() as conn:
        assert len(conn.execute(sa.select(schema.policies)).all()) == 2
    engine.dispose()


def test_citations(tmp_path: Path) -> None:
    for day, version, cap in [(DAY, "us-v2", "75.00"), (DAY - timedelta(days=1), "us-v1", "60.00")]:
        result = answer(POLICIES, day, "meal allowance", tmp_path)
        assert f"[{version}.json#MEALS-01]" in result and cap in result
    assert "Finance" in answer((), DAY, "meal", tmp_path)
    assert "No matching" in answer(POLICIES, DAY, "zzz*** OR", tmp_path)
    with patch("backend.ai.policy_search.ChatOllama") as mock:
        mock.return_value.with_structured_output.return_value.invoke.return_value = {
            "ids": ["FAKE"]
        }
        assert choose("question", sections(POLICIES[1])[:3], Settings(mode="live")) == []


def test_tokenizer_and_metrics() -> None:
    vocab = {"[CLS]": 1, "[SEP]": 2, "[UNK]": 3, "cafe": 4, "##s": 5, "!": 6}
    assert tokenize("Cafés! xyz", vocab) == [1, 4, 5, 6, 3, 2]
    assert score({"a", "b"}, ["x", "b"]) == {"recall1": 0, "recall3": 0.5, "mrr": 0.5}


def test_local_semantic(tmp_path: Path) -> None:
    folder = Path("data/bge")
    if not (folder / "model.onnx").exists():
        pytest.skip("Run python -m pipelines.policies first")
    encoder = Encoder(folder)
    with pytest.raises(FileNotFoundError):
        Search(POLICIES[1], tmp_path, encoder)
    if (folder / f"{fingerprint(POLICIES[1])}.npy").exists():
        assert "MEALS-01" in answer(POLICIES, DAY, "How much can diners spend?", folder, encoder)


@pytest.mark.parametrize(
    ("key", "expected"),
    [
        ("exception", "finance_exception"),
        ("split", "finance_exception"),
        ("upgrade", "finance_exception"),
        ("tip", "finance_exception"),
        ("business_purpose", "correction_required"),
        ("asset", "correction_required"),
        ("currency", "correction_required"),
        ("it_approved", "correction_required"),
        ("personal", "excluded"),
        ("alcohol", "excluded"),
        ("already_paid", "excluded"),
        ("private_account", "excluded"),
    ],
)
def test_only_reviewable_deviations_can_receive_exceptions(key: str, expected: str) -> None:
    from backend.domain.policy import resolution

    claim = Claim(
        claim_id="C",
        employee_id="E",
        category="airfare",
        amount_minor=100,
        expense_date=DAY,
        currency="USD",
        receipt_sha256="a" * 64,
    )
    facts = Facts(submitted=DAY, checks={})
    for policy in POLICIES:
        rule = next(r for r in policy.rules if r.fact == key)
        assert resolution(rule, None, claim, facts) == "missing_verification"
        assert resolution(rule, True, claim, facts) == expected
