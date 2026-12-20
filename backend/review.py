"""Review controls derived from versioned evidence and the ledger audit trail."""

from typing import Any, Self

import sqlalchemy as sa
from pydantic import Field, model_validator

from backend.database import schema as db
from backend.domain.contracts import Contract, Identifier

Json = dict[str, Any]
# A manager may assess these risks. Available funds are always checked again.
REVIEWABLE = {
    "HIGH_FREQUENCY",
    "ANOMALOUS_SPENDING",
    "POSSIBLE_SPLIT",
    "DUPLICATE_SUSPECTED",
    "BUDGET_EXCEEDED",
}


class ExceptionRequest(Contract):
    revision: int = Field(strict=True, ge=0)
    codes: tuple[Identifier, ...] = Field(min_length=1, max_length=32)
    reference: str = Field(min_length=1, max_length=250)
    justification: str = Field(min_length=1, max_length=2000)

    @model_validator(mode="after")
    def distinct(self) -> Self:
        if len(set(self.codes)) != len(self.codes):
            raise ValueError("Duplicate exception codes")
        return self


def is_manager(conn: sa.Connection, user: str, *, finance: bool = False) -> bool:
    e = db.employees.c
    query = sa.select(e.id).where(e.id == user, e.role == "manager")
    if finance:
        query = query.where(e.department_id == "Finance")
    return conn.scalar(query) is not None


def changes(before: Json, after: Json, prior: Json, current: Json) -> list[Json]:
    """Initial checklist answers are attestations. Reversals or removals are edits."""
    result = []
    for prefix, old, new in (
        ("evidence", before, after),
        ("checks", prior["checks"], current["checks"]),
        (
            "facts",
            {k: prior.get(k) for k in ("attendees", "nights")},
            {k: current.get(k) for k in ("attendees", "nights")},
        ),
    ):
        for key in sorted(old.keys() | new.keys()):
            if old.get(key) != new.get(key):
                result.append(
                    dict(
                        field=f"{prefix}.{key}",
                        before=old.get(key),
                        after=new.get(key),
                        material=prefix != "checks" or key in old,
                    )
                )
    return result


def revision_history(conn: sa.Connection, cid: str, revision: int) -> list[Json]:
    # Reconstruct even pre-upgrade corrections from their versioned extractions and facts.
    a = db.audit.c
    events = conn.execute(
        sa.select(a.actor, a.details).where(
            a.claim_id == cid, sa.or_(a.event_type == "assessed", a.event_type.like("revision-%"))
        )
    )
    versions = {d["revision"]: (actor, d["facts"]) for actor, d in events}
    evidence = dict(
        conn.execute(
            sa.select(db.extractions.c.id, db.extractions.c.evidence).where(
                db.extractions.c.receipt_id == cid
            )
        )
        .tuples()
        .all()
    )
    if (
        set(versions) != set(range(revision + 1))
        or len(evidence) != revision + 1
        or cid not in evidence
    ):
        raise ValueError("Incomplete evidence history")
    history = []
    previous = evidence[cid]
    answered = {f"checks.{key}" for key in versions[0][1]["checks"]}
    for number in range(1, revision + 1):
        key = f"{cid}:{number}"
        if key not in evidence:
            raise ValueError("Missing revision")
        actor, facts = versions[number]
        delta = changes(previous, evidence[key], versions[number - 1][1], facts)
        for change in delta:
            if change["field"] in answered:
                change["material"] = True
        answered.update(f"checks.{key}" for key in facts["checks"])
        history.append(
            dict(
                revision=number,
                actor=actor,
                changes=delta,
                before_currency=previous.get("currency"),
                after_currency=evidence[key].get("currency"),
                material=any(v["material"] for v in delta),
            )
        )
        previous = evidence[key]
    return history


def controls(conn: sa.Connection, cid: str, details: Json, user: str) -> Json:
    revision = details["revision"]
    history = revision_history(conn, cid, revision)
    editors = sorted({row["actor"] for row in history if row["material"]})
    codes = {s["code"] for s in details["assessment"]["signals"]}
    exceptions = sorted(
        {
            f["code"]
            for f in details["findings"]
            if f.get("resolution") == "finance_exception" and f["action"] == "review"
        }
    )
    blockers = sorted(codes - REVIEWABLE - set(exceptions))
    a = db.audit.c
    record = conn.execute(
        sa.select(a.actor, a.details).where(
            a.claim_id == cid, a.event_type == f"exception-{revision}"
        )
    ).one_or_none()
    grant = None
    if record:
        actor, request = record
        if (
            request["digest"] != details["digest"]
            or request["codes"] != exceptions
            or actor in editors
            or request["revision"] != revision
        ):
            raise ValueError("Invalid exception authorization")
        grant = dict(actor=actor, **request)
    reasons = []
    if revision == 0 and conn.scalar(sa.select(a.id).where(a.id == "transaction_changed:" + cid)):
        reasons.append("Transaction changed. Reassess this claim")
    if blockers:
        reasons.append("Resolve outstanding findings before approval")
    if user in editors:
        reasons.append("A different manager must approve material edits")
    if exceptions and not grant:
        reasons.append("Finance authorization required for this revision")
    if grant and grant["actor"] == user:
        reasons.append("The Finance authorizer cannot give final approval")
    if grant and not is_manager(conn, grant["actor"], finance=True):
        reasons.append("Finance authority has changed. Reassess this claim")
    owner = conn.scalar(sa.select(db.claims.c.employee_id).where(db.claims.c.id == cid))
    if owner == user:
        reasons.append("The submitter cannot approve this claim")
    return dict(
        revision=revision,
        history=history,
        editors=editors,
        exceptions=exceptions,
        findings=details["findings"],
        blockers=blockers,
        grant=grant,
        reasons=reasons,
        can_authorize=bool(
            exceptions
            and not blockers
            and not grant
            and user != owner
            and user not in editors
            and is_manager(conn, user, finance=True)
        ),
    )
