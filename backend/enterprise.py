"""Match a receipt to trusted employee-paid transactions. Never read fixture labels."""

import hashlib
import json
from datetime import date
from typing import Literal

import sqlalchemy as sa
from pydantic import ValidationError

from backend.database import schema as db
from backend.domain.contracts import Claim, Contract, Evidence
from backend.domain.financial import normalize
from backend.domain.policy import REQUIRED, RISKS, Facts


class Match(Contract):
    status: Literal[
        "unmatched", "ambiguous", "conflict", "unposted", "used", "unverified", "matched"
    ]
    transaction: str | None = None
    authorization: str | None = None
    document: str | None = None
    fingerprint: str | None = None


def resolve(
    conn: sa.Connection, claim: Claim, evidence: Evidence, submitted: date
) -> tuple[Match, Facts]:
    empty = Facts(submitted=submitted, checks={})
    number = evidence.receipt_number
    merchant = normalize(evidence.merchant)
    if not number or not merchant or not evidence.supports_claim(claim):
        return Match(status="unmatched"), empty
    t = db.transactions.c
    rows = conn.execute(
        sa.select(db.transactions)
        .where(
            t.employee_id == claim.employee_id,
            t.day == claim.expense_date,
            t.receipt_number == number,
        )
        .limit(2)
    ).all()
    if not rows:
        return Match(status="unmatched"), empty
    if len(rows) != 1:
        return Match(status="ambiguous"), empty
    row = rows[0]
    match = Match(status="matched", transaction=row.id, authorization=row.authorization_id)
    if (normalize(row.merchant), row.currency, row.amount_minor) != (
        merchant,
        claim.currency,
        claim.amount_minor,
    ):
        return match.model_copy(update={"status": "conflict"}), empty
    if row.status != "posted":
        return match.model_copy(update={"status": "unposted"}), empty
    m = db.matches.c
    if conn.scalar(
        sa.select(m.claim_id).where(m.transaction_id == row.id, m.claim_id != claim.claim_id)
    ):
        return match.model_copy(update={"status": "used"}), empty
    a = db.authorizations.c
    auth = conn.execute(sa.select(db.authorizations).where(a.id == row.authorization_id)).first()
    if (
        not auth
        or not auth.approved
        or auth.employee_id != claim.employee_id
        or auth.category != claim.category
    ):
        return match.model_copy(update={"status": "unverified"}), empty
    if not isinstance(auth.checks, dict) or set(auth.checks) - (
        (REQUIRED | RISKS) - {"business_purpose", "itemized", "already_paid"}
    ):
        return match.model_copy(update={"status": "unverified"}), empty
    snapshot = json.dumps([dict(row._mapping), dict(auth._mapping)], default=str, sort_keys=True)
    match = match.model_copy(
        update={
            "document": auth.document,
            "fingerprint": hashlib.sha256(snapshot.encode()).hexdigest(),
        }
    )
    checks = dict(auth.checks, business_purpose=bool(auth.purpose.strip()), already_paid=False)
    # An authorization cannot establish that the uploaded receipt is itemized.
    if (
        evidence.items
        and evidence.subtotal_minor is not None
        and evidence.tax_minor is not None
        and all(i.amount_minor is not None for i in evidence.items)
        and sum(i.amount_minor or 0 for i in evidence.items) == evidence.subtotal_minor
        and evidence.subtotal_minor + evidence.tax_minor + (evidence.tip_minor or 0)
        == claim.amount_minor
    ):
        checks["itemized"] = True
    try:
        return match, Facts(
            submitted=submitted, checks=checks, attendees=auth.attendees, nights=auth.nights
        )
    except ValidationError:
        return match.model_copy(update={"status": "unverified"}), empty
