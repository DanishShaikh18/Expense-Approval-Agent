from datetime import date
from pathlib import Path

import pytest
from pydantic import ValidationError

from backend.core.config import Settings
from backend.domain.contracts import (
    BudgetSnapshot,
    Claim,
    Evidence,
    ReviewDecision,
    SubmissionContext,
)


@pytest.fixture
def claim() -> Claim:
    return Claim(
        claim_id="C1",
        employee_id="E1",
        category="meals",
        amount_minor=6000,
        currency="USD",
        expense_date=date(2026, 10, 9),
        receipt_sha256="a" * 64,
        note="Team lunch",
    )


def test_model_free_smoke(claim: Claim) -> None:
    parsed = Claim.model_validate_json(claim.model_dump_json())
    context = SubmissionContext(employees={"E1"}, categories={"meals"})
    context.validate_claim(parsed)
    evidence = Evidence.model_validate_json(
        '{"merchant":"Cafe","transaction_date":"2026-10-09","currency":"USD","total_minor":6000}'
    )
    assert evidence.supports_claim(parsed)
    assert parsed == claim


@pytest.mark.parametrize("bad", [True, -1, 0, 1.5, "6000", 2**63])
def test_invalid_amount(claim: Claim, bad: object) -> None:
    with pytest.raises(ValidationError):
        Claim.model_validate(claim.model_dump() | {"amount_minor": bad})


@pytest.mark.parametrize(
    "field,value",
    [
        ("currency", "JPY"),
        ("expense_date", "yesterday"),
        ("receipt_sha256", "invalid"),
        ("claim_id", "../"),
        ("approved", True),
    ],
)
def test_invalid_claim(claim: Claim, field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        Claim.model_validate(claim.model_dump() | {field: value})


@pytest.mark.parametrize("field,value", [("employee_id", "E2"), ("category", "mealz")])
def test_unknown_reference(claim: Claim, field: str, value: str) -> None:
    context = SubmissionContext(employees={"E1"}, categories={"meals"})
    with pytest.raises(ValueError, match="Unknown"):
        context.validate_claim(Claim.model_validate(claim.model_dump() | {field: value}))


@pytest.mark.parametrize(
    "change",
    [
        {"total_minor": None},
        {"total_minor": 4500},
        {"currency": "EUR"},
        {"merchant": None},
        {"transaction_date": None},
        {"quality_flags": ["blur"]},
        {"unreadable_fields": ["total"]},
    ],
)
def test_unsupported_evidence(claim: Claim, change: dict[str, object]) -> None:
    evidence = Evidence.model_validate(
        {
            "merchant": "Cafe",
            "total_minor": 6000,
            "currency": "USD",
            "transaction_date": claim.expense_date,
            **change,
        }
    )
    assert not evidence.supports_claim(claim)
    assert claim.amount_minor == 6000


def test_reserved_claim_counted_once(claim: Claim) -> None:
    snapshot = BudgetSnapshot(
        currency="USD", cap_minor=10000, approved_minor=0, reserved_minor=claim.amount_minor
    )
    assert snapshot.remaining_minor == 4000


def test_duplicate_key_independent_of_note_and_id(claim: Claim) -> None:
    second = Claim.model_validate(claim.model_dump() | {"claim_id": "C2", "note": "Client visit"})
    assert second.receipt_sha256 == claim.receipt_sha256


@pytest.mark.parametrize("missing", ["action", "reviewer_id", "justification"])
def test_no_implicit_review(missing: str) -> None:
    values = dict(claim_id="C1", reviewer_id="R1", action="approve", justification="Verified")
    del values[missing]
    with pytest.raises(ValidationError):
        ReviewDecision.model_validate(values)


def test_local_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("EXPENSE_MODE", "live")
    monkeypatch.setenv("EXPENSE_OLLAMA_URL", "http://127.0.0.1:11583")
    assert Settings().mode == "live"
    monkeypatch.setenv("EXPENSE_OLLAMA_URL", "https://example.com")
    with pytest.raises(ValidationError, match="loopback"):
        Settings()
