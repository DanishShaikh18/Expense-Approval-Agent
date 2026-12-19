"""Boundary types for the local workflow. Amounts are integer minor units."""

from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
Minor = Annotated[int, Field(strict=True, ge=0, le=2**63 - 1)]
Currency = Literal["USD", "INR", "EUR", "GBP"]
Fingerprint = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class Claim(Contract):
    claim_id: Identifier
    employee_id: Identifier
    category: Identifier
    amount_minor: Minor = Field(gt=0)
    currency: Currency
    expense_date: date = Field(strict=True)
    note: str = Field(default="", max_length=2000)
    receipt_sha256: Fingerprint


class LineItem(Contract):
    description: str = Field(min_length=1, max_length=500)
    amount_minor: Minor | None = None


class Evidence(Contract):
    merchant: str | None = Field(default=None, min_length=1)
    transaction_date: date | None = Field(default=None, strict=True)
    receipt_number: str | None = None
    currency: str | None = Field(default=None, pattern="^[A-Z]{3}$")
    subtotal_minor: Minor | None = None
    tax_minor: Minor | None = None
    tip_minor: Minor | None = None
    total_minor: Minor | None = None
    items: tuple[LineItem, ...] = ()
    unreadable_fields: tuple[str, ...] = ()
    quality_flags: tuple[str, ...] = ()

    def supports_claim(self, claim: Claim) -> bool:
        """Necessary evidence only. Policy and financial checks are still required."""
        return bool(
            self.merchant
            and self.transaction_date == claim.expense_date
            and self.total_minor == claim.amount_minor
            and self.currency == claim.currency
            and not self.quality_flags
            and not self.unreadable_fields
        )


class ReviewDecision(Contract):
    claim_id: Identifier
    reviewer_id: Identifier
    action: Literal["approve", "reject", "request_correction"]
    justification: str = Field(min_length=1, max_length=2000)


class BudgetSnapshot(Contract):
    """One department, category, currency and period, after reservation."""

    currency: Currency
    cap_minor: Minor
    approved_minor: Minor
    reserved_minor: Minor

    @property
    def remaining_minor(self) -> int:
        return self.cap_minor - self.approved_minor - self.reserved_minor


class SubmissionContext(Contract):
    """Reference data supplied by the application, never by the submitter."""

    employees: frozenset[Identifier]
    categories: frozenset[Identifier]

    def validate_claim(self, claim: Claim) -> None:
        if claim.employee_id not in self.employees:
            raise ValueError("Unknown employee")
        if claim.category not in self.categories:
            raise ValueError("Unknown category")
