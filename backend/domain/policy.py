"""USD policy for the fictional US employee program. Dates are [start, end)."""

from datetime import date
from pathlib import Path
from typing import Literal, Self

from pydantic import Field, StrictBool, model_validator

from backend.domain.contracts import Claim, Contract, Evidence

SOURCE = Path(__file__).resolve().parents[2] / "data" / "policies"
CATEGORIES = {
    "meals",
    "hotel",
    "transport",
    "airfare",
    "events",
    "supplies",
    "software",
    "training",
}
REQUIRED = {
    "business_purpose",
    "itemized",
    "guest_list",
    "route",
    "folio",
    "itinerary",
    "it_approved",
    "training_approved",
    "agenda",
}
RISKS = {
    "personal",
    "already_paid",
    "exception",
    "split",
    "alcohol",
    "commute",
    "extras",
    "upgrade",
    "asset",
    "private_account",
    "leisure",
}
SPECIAL = {"deadline", "currency", "tip"}
SCOPES = {
    "meals": {"alcohol", "tip", "guest_list"},
    "hotel": {"folio", "extras"},
    "airfare": {"upgrade", "itinerary"},
    "transport": {"route", "commute"},
    "supplies": {"asset"},
    "software": {"it_approved", "private_account"},
    "training": {"training_approved"},
    "events": {"agenda", "leisure"},
}


class Rule(Contract):
    id: str = Field(pattern=r"^[A-Z]+-[0-9]{2}$")
    category: str
    title: str
    text: str
    fact: str | None = None
    threshold: int | None = Field(default=None, strict=True, gt=0)
    limit: int | None = Field(default=None, strict=True, gt=0)
    unit: Literal["transaction", "attendees", "nights"] = "transaction"
    action: Literal["review", "exclude"] = "review"

    def body(self) -> str:
        if self.limit is None:
            return self.text.replace("{threshold}", str(self.threshold))
        return self.text.replace("{limit}", f"USD {self.limit // 100}.{self.limit % 100:02}")


class Policy(Contract):
    version: str = Field(pattern=r"^us-v[1-9][0-9]*$")
    start: date
    end: date
    rules: tuple[Rule, ...]

    @model_validator(mode="after")
    def complete(self) -> Self:
        facts = [r.fact for r in self.rules if r.fact]
        limits = [r.category for r in self.rules if r.limit]
        if (
            self.start >= self.end
            or len({r.id for r in self.rules}) != len(self.rules)
            or set(facts) != REQUIRED | RISKS | SPECIAL
            or len(set(facts)) != len(facts)
            or set(limits) != CATEGORIES
            or len(limits) != len(CATEGORIES)
        ):
            raise ValueError("Incomplete or duplicate policy rules")
        for r in self.rules:
            scope = next((c for c, keys in SCOPES.items() if r.fact in keys), "all")
            unit = {"meals": "attendees", "hotel": "nights"}.get(r.category, "transaction")
            if (
                not r.id.startswith(r.category.upper() + "-")
                or (r.fact is not None and r.category != scope)
                or (r.limit is not None and r.unit != unit)
                or (r.action == "exclude" and r.fact not in RISKS)
                or bool(r.limit) == bool(r.fact)
                or r.category not in CATEGORIES | {"all"}
                or bool(r.limit) != ("{limit}" in r.text)
                or not r.text
                or (r.fact in {"tip", "deadline"}) != (r.threshold is not None)
                or bool(r.threshold) != ("{threshold}" in r.text)
            ):
                raise ValueError("Invalid rule")
        return self

    def cite(self, r: Rule) -> str:
        return f"{self.version}.json#{r.id}"


def load(folder: Path = SOURCE) -> tuple[Policy, ...]:
    policies: list[Policy] = []
    for path in sorted(folder.glob("us-v*.json")):
        policy = Policy.model_validate_json(path.read_bytes())
        if path.stem != policy.version or any(
            p.start < policy.end and policy.start < p.end for p in policies
        ):
            raise ValueError("Ambiguous policy version")
        policies.append(policy)
    return tuple(policies)


def select(policies: tuple[Policy, ...], day: date) -> Policy | None:
    matches = [p for p in policies if p.start <= day < p.end]
    return matches[0] if len(matches) == 1 else None


class Facts(Contract):
    """Trusted check outputs. Absent keys mean unknown, never false."""

    submitted: date
    checks: dict[str, StrictBool]
    attendees: int | None = Field(default=None, strict=True, ge=1)
    nights: int | None = Field(default=None, strict=True, ge=1)


class Finding(Contract):
    code: str
    action: Literal["review", "exclude"]
    citation: str | None = None
    reason: str
    resolution: Literal[
        "missing_verification", "correction_required", "excluded", "finance_exception"
    ] = "correction_required"


def resolution(
    rule: Rule, flag: bool | None, claim: Claim, facts: Facts
) -> Literal["missing_verification", "correction_required", "excluded", "finance_exception"]:
    """Only established, explicitly reviewable deviations can go to Finance."""
    if flag is None:
        return "missing_verification"
    if rule.action == "exclude":
        return "excluded"
    if (
        rule.limit
        or rule.fact in {"exception", "split", "upgrade", "tip"}
        or (rule.fact == "deadline" and facts.submitted > claim.expense_date)
    ):
        return "finance_exception"
    return "correction_required"


def violation(rule: Rule, claim: Claim, evidence: Evidence, facts: Facts) -> bool | None:
    if rule.limit:
        units = 1 if rule.unit == "transaction" else getattr(facts, rule.unit)
        if units is None or claim.currency != "USD":
            return None
        return bool(claim.amount_minor > rule.limit * units)
    key = rule.fact
    if key == "currency":
        return claim.currency != "USD"
    if key == "deadline":
        return not 0 <= (facts.submitted - claim.expense_date).days <= int(rule.threshold or 0)
    if key == "tip":
        if evidence.tip_minor is None or evidence.subtotal_minor is None:
            return None
        return evidence.tip_minor * 100 > evidence.subtotal_minor * int(rule.threshold or 0)
    if key == "guest_list" and facts.attendees == 1:
        return False
    if key is None or key not in facts.checks:
        return None
    return facts.checks[key] if key in RISKS else not facts.checks[key]


def evaluate(
    policies: tuple[Policy, ...], claim: Claim, evidence: Evidence, facts: Facts
) -> list[Finding]:
    """Empty means no policy findings. Approval remains a separate workflow decision."""
    policy = select(policies, claim.expense_date)
    if policy is None or claim.category not in CATEGORIES:
        return [Finding(code="MISSING_POLICY", action="review", reason="No applicable policy")]
    findings = []
    if not evidence.supports_claim(claim):
        findings.append(
            Finding(
                code="EVIDENCE_CONFLICT",
                action="review",
                reason="Receipt does not substantiate claim",
            )
        )
    for rule in policy.rules:
        if rule.category not in ("all", claim.category):
            continue
        flag = violation(rule, claim, evidence, facts)
        if flag is not False:
            findings.append(
                Finding(
                    code=rule.id,
                    action=rule.action if flag else "review",
                    citation=policy.cite(rule),
                    reason=rule.body() if flag else f"Verification required: {rule.title}",
                    resolution=resolution(rule, flag, claim, facts),
                )
            )
    return findings
