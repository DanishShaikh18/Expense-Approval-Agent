"""Transactional entry points for trusted workflow callers using database()."""

import hashlib
import json
from dataclasses import asdict
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal

import sqlalchemy as sa

from backend.database import schema as db
from backend.domain.contracts import BudgetSnapshot, Claim, Contract, Evidence, ReviewDecision
from backend.domain.financial import Signal, Signature, compare, fingerprint, outlier, reconcile
from backend.domain.policy import Facts, Policy, evaluate, select
from backend.enterprise import Match, resolve
from backend.review import ExceptionRequest, controls, is_manager

C, R, H, S = db.claims, db.receipts, db.reservations, db.signatures


class Assessment(Contract):
    claim_id: str
    status: Literal["processing", "review", "rejected", "approved"]
    signals: tuple[Signal, ...]
    before: BudgetSnapshot
    enterprise: Match | None = None


def balance(conn: sa.Connection, department: str, claim: Claim) -> BudgetSnapshot:
    bucket = (department, claim.category, claim.expense_date.replace(day=1), claim.currency)

    def filters(table: sa.Table) -> list[Any]:
        return [table.c[key] == val for key, val in zip(db.dimensions, bucket, strict=True)]

    cap = conn.scalar(sa.select(db.budgets.c.cap_minor).where(*filters(db.budgets)))
    if cap is None:
        raise ValueError("Missing budget for department, category, month or currency")
    rows = conn.execute(
        sa.select(C.c.status, C.c.amount_minor, H.c.claim_id, H.c.released_at)
        .outerjoin(H, H.c.claim_id == C.c.id)
        .where(*filters(C))
    )
    approved = reserved = 0
    for status, amount, hold, released in rows:
        if status == "approved":
            approved += amount
        elif hold and released is None:
            reserved += amount
    return BudgetSnapshot(
        currency=claim.currency, cap_minor=cap, approved_minor=approved, reserved_minor=reserved
    )


def risks(
    conn: sa.Connection, claim: Claim, department: str, sig: Signature, ceiling: int | None
) -> list[Signal]:
    signals = []
    day = claim.expense_date
    history = conn.execute(
        sa.select(C.c.employee_id, C.c.amount_minor).where(
            C.c.department_id == department,
            C.c.category == claim.category,
            C.c.currency == claim.currency,
            C.c.status == "approved",
            C.c.expense_date >= day - timedelta(days=90),
            C.c.expense_date < day,
        )
    ).all()
    anomaly = outlier(
        claim.amount_minor,
        [a for emp, a in history if emp == claim.employee_id],
        [a for _, a in history],
    )
    if anomaly:
        signals.append(anomaly)
    recent = tuple(
        conn.scalars(
            sa.select(C.c.id)
            .where(
                C.c.employee_id == claim.employee_id,
                C.c.id != claim.claim_id,
                C.c.category == claim.category,
                C.c.currency == claim.currency,
                C.c.status != "rejected",
                C.c.expense_date.between(day - timedelta(days=6), day),
            )
            .order_by(C.c.id)
        )
    )
    if len(recent) >= 5:
        signals.append(
            Signal(code="HIGH_FREQUENCY", reason="Six or more claims in seven days", related=recent)
        )
    split = []
    combined = claim.amount_minor
    candidates = conn.execute(
        sa.select(
            C.c.id,
            C.c.employee_id,
            C.c.category,
            C.c.amount_minor,
            C.c.currency.label("claim_currency"),
            C.c.expense_date,
            R.c.sha256,
            S.c.dhash,
            S.c.merchant,
            S.c.number,
            S.c.day,
            S.c.total_minor,
            S.c.currency,
        )
        .select_from(C.join(R, R.c.claim_id == C.c.id).outerjoin(S, S.c.receipt_id == R.c.id))
        .where(C.c.status != "rejected", C.c.id != claim.claim_id)
        .order_by(C.c.id)
    )
    for row in candidates:
        if row.sha256 == claim.receipt_sha256:
            signals.append(
                Signal(code="DUPLICATE_CONFIRMED", reason="Identical SHA-256", related=(row.id,))
            )
            continue
        if not row.dhash:
            continue
        prior = Signature(
            row.dhash, row.merchant, row.number, row.day, row.total_minor, row.currency
        )
        match = compare(sig, prior)
        if match:
            signals.append(Signal(code="DUPLICATE_SUSPECTED", reason=match, related=(row.id,)))
        if (
            ceiling
            and sig.merchant
            and sig.merchant == row.merchant
            and row.employee_id == claim.employee_id
            and row.category == claim.category
            and row.claim_currency == claim.currency
            and row.expense_date == day
            and row.amount_minor <= ceiling
            and claim.amount_minor <= ceiling
        ):
            combined += row.amount_minor
            split.append(row.id)
    if ceiling and split and combined > ceiling:
        signals.append(
            Signal(
                code="POSSIBLE_SPLIT",
                reason=f"Same-day combined {combined} > {ceiling}",
                related=tuple(split),
            )
        )
    return signals


def event(
    conn: sa.Connection, cid: str, kind: str, details: dict[str, Any], actor: str = "system"
) -> None:
    conn.execute(
        db.audit.insert(),
        dict(id=f"{kind}:{cid}", claim_id=cid, event_type=kind, actor=actor, details=details),
    )


def payload_claim(claim: Claim) -> dict[str, Any]:
    return claim.model_dump(exclude={"receipt_sha256", "claim_id"})


def latest(conn: sa.Connection, cid: str) -> dict[str, Any] | None:
    events = conn.scalars(
        sa.select(db.audit.c.details).where(
            db.audit.c.claim_id == cid,
            sa.or_(db.audit.c.event_type == "assessed", db.audit.c.event_type.like("revision-%")),
        )
    )
    return max((d for d in events if d), key=lambda d: d.get("revision", 0), default=None)


def submit(
    engine: sa.Engine,
    claim: Claim,
    evidence: Evidence,
    image: bytes,
    facts: Facts,
    policies: tuple[Policy, ...],
    source: str,
    *,
    use_enterprise: bool = False,
    correction: ReviewDecision | None = None,
    revision: int = 0,
    authorized: frozenset[str] = frozenset(),
) -> Assessment:
    sig = fingerprint(image, claim.receipt_sha256, evidence)
    cid = claim.claim_id
    if correction and (
        correction.claim_id != cid
        or correction.reviewer_id not in authorized
        or correction.reviewer_id == claim.employee_id
        or revision < 1
        or correction.action != "request_correction"
    ):
        raise ValueError("Invalid correction")
    if not correction and revision:
        raise ValueError("Unexpected revision")
    kind = f"revision-{revision}" if correction else "assessed"
    extraction_id = f"{cid}:{revision}" if correction else cid
    payload = dict(
        claim=claim.model_dump(mode="json"),
        evidence=evidence.model_dump(mode="json"),
        facts=facts.model_dump(mode="json"),
        source=source,
    )
    if correction:
        payload["correction"] = correction.model_dump()
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    policy = select(policies, claim.expense_date)
    with engine.connect().execution_options(immediate=True) as conn, conn.begin():
        if correction and not is_manager(conn, correction.reviewer_id):
            raise ValueError("Invalid correction reviewer")
        current = conn.scalar(sa.select(C.c.status).where(C.c.id == cid))
        old = conn.scalar(sa.select(db.audit.c.details).where(db.audit.c.id == kind + ":" + cid))
        if old:
            if old["digest"] != digest:
                raise ValueError("Conflicting claim ID")
            if correction:
                recorded = conn.execute(
                    sa.select(db.reviews.c.reviewer_id, db.reviews.c.justification).where(
                        db.reviews.c.id == extraction_id
                    )
                ).one()
                if tuple(recorded) != (correction.reviewer_id, correction.justification):
                    raise ValueError("Conflicting correction")
            return Assessment.model_validate(old["assessment"] | {"status": current})
        if correction:
            previous = latest(conn, cid)
            stored = conn.execute(sa.select(C).where(C.c.id == cid)).mappings().one()
            if (
                current != "review"
                or not previous
                or previous.get("revision", 0) != revision - 1
                or previous["facts"]["submitted"] != facts.submitted.isoformat()
                or any(stored[k] != v for k, v in payload_claim(claim).items())
                or conn.scalar(sa.select(R.c.sha256).where(R.c.id == cid)) != claim.receipt_sha256
            ):
                raise ValueError("Stale or conflicting revision")
        elif current:
            raise ValueError("Conflicting claim ID")
        department = conn.scalar(
            sa.select(db.employees.c.department_id).where(db.employees.c.id == claim.employee_id)
        )
        if not department:
            raise ValueError("Unknown employee")
        match = None
        if use_enterprise:
            match, verified = resolve(conn, claim, evidence, facts.submitted)
            if not correction:
                facts = verified
        snapshot = balance(conn, department, claim)
        ceiling = None
        if policy:
            rule = next((r for r in policy.rules if r.category == claim.category and r.limit), None)
            if rule and rule.limit:
                units = 1 if rule.unit == "transaction" else getattr(facts, rule.unit)
                if units:
                    ceiling = rule.limit * units
        flags = reconcile(claim, evidence)
        if match and match.status not in {"matched", "unmatched"}:
            flags.append(
                Signal(
                    code="TRANSACTION_" + match.status.upper(),
                    reason="Enterprise transaction requires resolution: " + match.status,
                )
            )
        if correction and match:
            history = conn.scalars(
                sa.select(db.audit.c.details).where(
                    db.audit.c.claim_id == cid,
                    sa.or_(
                        db.audit.c.event_type == "assessed",
                        db.audit.c.event_type.like("revision-%"),
                    ),
                )
            )
            prior_links = [record["assessment"].get("enterprise") or {} for record in history]
            if any(
                (link.get("transaction") and link["transaction"] != match.transaction)
                or (link.get("status") == "ambiguous" and match.status == "unmatched")
                for link in prior_links
            ):
                flags.append(
                    Signal(code="TRANSACTION_REMOVED", reason="Cannot discard enterprise evidence")
                )
            if match.status == "matched" and (
                any(facts.checks.get(k) != v for k, v in verified.checks.items())
                or (verified.attendees is not None and verified.attendees != facts.attendees)
                or (verified.nights is not None and verified.nights != facts.nights)
            ):
                flags.append(
                    Signal(
                        code="AUTHORIZATION_CONFLICT",
                        reason="Facts conflict with the business authorization",
                    )
                )
        flags.extend(risks(conn, claim, department, sig, ceiling))
        findings = evaluate(policies, claim, evidence, facts)
        for f in findings:
            flags.append(
                Signal(
                    code=f.code,
                    reason=f"{f.citation or 'Evidence'}: {f.reason}",
                    resolution=f.resolution,
                )
            )
        if snapshot.remaining_minor < claim.amount_minor:
            flags.append(
                Signal(code="BUDGET_EXCEEDED", reason=f"Available {snapshot.remaining_minor}")
            )
        result = Assessment(
            claim_id=cid,
            status="review" if flags or correction else "processing",
            signals=tuple(flags),
            before=snapshot,
            enterprise=match,
        )
        if correction:
            conn.execute(S.update().where(S.c.receipt_id == cid).values(**asdict(sig)))
            conn.execute(db.reviews.insert(), dict(id=extraction_id, **correction.model_dump()))
        else:
            conn.execute(
                C.insert(),
                dict(
                    id=cid,
                    department_id=department,
                    period=claim.expense_date.replace(day=1),
                    status=result.status,
                    **claim.model_dump(exclude={"receipt_sha256", "claim_id"}),
                ),
            )
            conn.execute(
                R.insert(),
                dict(
                    id=cid,
                    claim_id=cid,
                    sha256=claim.receipt_sha256,
                    location="sqlite:receipt_signatures/" + cid,
                ),
            )
            conn.execute(S.insert(), dict(receipt_id=cid, image=image, **asdict(sig)))
        conn.execute(
            db.extractions.insert(),
            dict(
                id=extraction_id, receipt_id=cid, model_version=source, evidence=payload["evidence"]
            ),
        )
        if evidence.items:
            conn.execute(
                db.items.insert(),
                [
                    dict(
                        id=f"{extraction_id}:{n}", extraction_id=extraction_id, **item.model_dump()
                    )
                    for n, item in enumerate(evidence.items)
                ],
            )
        if result.status == "processing":
            conn.execute(H.insert(), dict(claim_id=cid))
        event(
            conn,
            cid,
            kind,
            dict(
                revision=revision,
                digest=digest,
                assessment=result.model_dump(mode="json"),
                policy=policy.version if policy else None,
                facts=facts.model_dump(mode="json"),
                findings=[f.model_dump() for f in findings],
            ),
            correction.reviewer_id if correction else "system",
        )
        return result


def authorize_exception(
    engine: sa.Engine, cid: str, user: str, request: ExceptionRequest, *, authorized: frozenset[str]
) -> None:
    """One immutable Finance grant per assessment. Never reserve or settle funds here."""
    with engine.connect().execution_options(immediate=True) as conn, conn.begin():
        if user not in authorized or not is_manager(conn, user, finance=True):
            raise PermissionError("Finance manager required")
        claim = conn.execute(sa.select(C.c.status, C.c.employee_id).where(C.c.id == cid)).one()
        details = latest(conn, cid)
        if not details or request.revision != details["revision"] or claim.status != "review":
            raise ValueError("Stale exception request")
        gate = controls(conn, cid, details, user)
        if user == claim.employee_id or user in gate["editors"]:
            raise PermissionError("Independent Finance manager required")
        if gate["blockers"] or sorted(request.codes) != gate["exceptions"]:
            raise ValueError("Resolve blockers and acknowledge every current exception")
        payload = dict(
            request.model_dump(mode="json"),
            codes=sorted(request.codes),
            digest=details["digest"],
            policy=details["policy"],
        )
        if gate["grant"]:
            if gate["grant"] == dict(actor=user, **payload):
                return
            raise ValueError("Authorization already recorded")
        event(conn, cid, f"exception-{request.revision}", payload, user)


def settle(
    engine: sa.Engine,
    cid: str,
    decision: Literal["approved", "rejected"],
    review: ReviewDecision | None = None,
    *,
    authorized: frozenset[str] = frozenset(),
    revision: int = 0,
) -> Literal["review"] | None:
    """Only trusted orchestration may settle. Flagged claims require independent review."""
    if decision not in ("approved", "rejected"):
        raise ValueError("Invalid decision")
    with engine.connect().execution_options(immediate=True) as conn, conn.begin():
        row = conn.execute(sa.select(C).where(C.c.id == cid)).mappings().one()
        details = latest(conn, cid)
        if not details:
            raise ValueError("Not a workflow claim")
        if revision != details["revision"]:
            raise ValueError("Stale settlement revision")
        actor = "system"
        if review:
            actor = review.reviewer_id
            if (
                actor not in authorized
                or not is_manager(conn, actor)
                or actor == row["employee_id"]
                or review.claim_id != cid
                or review.action != ("approve" if decision == "approved" else "reject")
            ):
                raise ValueError("Invalid reviewer or decision")
        final = review.model_dump() if review else {}
        decision_record = dict(final, revision=revision, assessment_digest=details["digest"])
        if row["status"] in ("approved", "rejected"):
            prior = conn.scalar(
                sa.select(db.audit.c.details).where(db.audit.c.id == decision + ":" + cid)
            )
            if row["status"] == decision and prior in (final, decision_record):
                return None
            raise ValueError("Conflicting final decision")
        if row["status"] == "review":
            if not review:
                raise ValueError("Explicit review required")
            if decision == "approved":
                gate = controls(conn, cid, details, actor)
                if gate["reasons"]:
                    raise ValueError("; ".join(gate["reasons"]))
                if gate["grant"] and gate["grant"]["actor"] not in authorized:
                    raise ValueError("Finance reviewer disabled")
        elif row["status"] != "processing":
            raise ValueError("Unexpected status")
        else:
            released = conn.execute(
                H.update()
                .where(H.c.claim_id == cid, H.c.released_at.is_(None))
                .values(released_at=sa.func.current_timestamp())
            )
            if released.rowcount != 1:
                raise ValueError("Missing active reservation")
        if decision == "approved":
            candidate = Claim.model_validate(
                {
                    k: row[k]
                    for k in (
                        "employee_id",
                        "amount_minor",
                        "currency",
                        "expense_date",
                        "category",
                        "note",
                    )
                }
                | {
                    "claim_id": cid,
                    "receipt_sha256": conn.scalar(sa.select(R.c.sha256).where(R.c.id == cid)),
                }
            )
            if (
                balance(conn, row["department_id"], candidate).remaining_minor
                < candidate.amount_minor
            ):
                raise ValueError("Insufficient budget")
            link = details["assessment"].get("enterprise")
            if link:
                extraction = f"{cid}:{revision}" if revision else cid
                raw = conn.scalar(
                    sa.select(db.extractions.c.evidence).where(db.extractions.c.id == extraction)
                )
                evidence = Evidence.model_validate_json(json.dumps(raw))
                actual, verified = resolve(
                    conn, candidate, evidence, date.fromisoformat(details["facts"]["submitted"])
                )
                if actual.model_dump() != link or (
                    not review and verified.model_dump(mode="json") != details["facts"]
                ):
                    if row["status"] == "processing":
                        conn.execute(C.update().where(C.c.id == cid).values(status="review"))
                        event(
                            conn,
                            cid,
                            "transaction_changed",
                            dict(revision=revision, status=actual.status),
                        )
                        return "review"
                    raise ValueError("Transaction no longer eligible")
                if actual.status == "matched":
                    conn.execute(
                        db.matches.insert(), dict(transaction_id=actual.transaction, claim_id=cid)
                    )
        if review:
            conn.execute(db.reviews.insert(), dict(id=cid, **final))
        conn.execute(C.update().where(C.c.id == cid).values(status=decision))
        event(conn, cid, decision, decision_record, actor)
    return None


def recover(engine: sa.Engine, older_than: timedelta) -> list[str]:
    """Expire abandoned processing holds into review. Never silently approve or resubmit."""
    if older_than <= timedelta(0):
        raise ValueError("Positive timeout required")
    cutoff = datetime.now(UTC).replace(tzinfo=None) - older_than
    with engine.connect().execution_options(immediate=True) as conn, conn.begin():
        ids = list(
            conn.scalars(
                sa.select(H.c.claim_id)
                .join(C, C.c.id == H.c.claim_id)
                .where(
                    H.c.released_at.is_(None), H.c.created_at < cutoff, C.c.status == "processing"
                )
            )
        )
        for cid in ids:
            conn.execute(
                H.update()
                .where(H.c.claim_id == cid)
                .values(released_at=sa.func.current_timestamp())
            )
            conn.execute(C.update().where(C.c.id == cid).values(status="review"))
            event(conn, cid, "expired", dict(cutoff=cutoff.isoformat()))
        return ids
