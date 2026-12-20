"""SQLAlchemy Core models. Reservation amounts and budget keys live on the claim."""

from datetime import datetime

import sqlalchemy as sa

metadata = sa.MetaData(
    naming_convention={"ix": "ix_%(column_0_label)s", "ck": "ck_%(table_name)s_%(constraint_name)s"}
)
C = sa.Column
S = sa.Text
FK = sa.ForeignKey
check = sa.CheckConstraint


def key() -> sa.Column[str]:
    return C("id", S, primary_key=True)


def ref(name: str, parent: str) -> sa.Column[str]:
    return C(name, S, FK(parent + ".id"), nullable=False, index=True)


def required(name: str) -> sa.Column[str]:
    return C(name, S, check(f"length(trim({name})) > 0", name=name), nullable=False)


def money(name: str) -> sa.Column[int]:
    return C(
        name, sa.Integer, check(f"typeof({name})='integer' AND {name}>0", name=name), nullable=False
    )


def timestamp() -> sa.Column[datetime]:
    return C("created_at", sa.DateTime, nullable=False, server_default=sa.func.current_timestamp())


def table(name: str, *columns: sa.schema.SchemaItem) -> sa.Table:
    # Promote column checks so Alembic includes them in the table migration.
    constraints = []
    for column in columns:
        if isinstance(column, sa.Column):
            for constraint in list(column.constraints):
                if isinstance(constraint, sa.CheckConstraint):
                    column.constraints.remove(constraint)
                    constraints.append(constraint)
    return sa.Table(name, metadata, *columns, *constraints)


departments = table("departments", key(), required("name"), sa.UniqueConstraint("name"))
categories = table("expense_categories", key(), required("name"))
employees = table(
    "employees",
    key(),
    ref("department_id", "departments"),
    required("role"),
    sa.UniqueConstraint("id", "department_id"),
)
dimensions = ["department_id", "category", "period", "currency"]
budgets = table(
    "budgets",
    ref("department_id", "departments"),
    ref("category", "expense_categories"),
    C("period", sa.Date, nullable=False),
    required("currency"),
    money("cap_minor"),
    sa.PrimaryKeyConstraint(*dimensions),
    check("date(period,'start of month') IS period", name="month"),
    check("currency IN ('USD','INR','EUR','GBP')", name="currency_code"),
)
claims = table(
    "expense_claims",
    key(),
    required("employee_id"),
    required("department_id"),
    required("category"),
    C("period", sa.Date, nullable=False),
    required("currency"),
    money("amount_minor"),
    C("expense_date", sa.Date, nullable=False),
    C("note", S, nullable=False),
    required("status"),
    sa.ForeignKeyConstraint(
        ["employee_id", "department_id"], ["employees.id", "employees.department_id"]
    ),
    sa.ForeignKeyConstraint(dimensions, ["budgets." + d for d in dimensions]),
    check(
        "date(expense_date,'+0 days') IS expense_date AND "
        "date(expense_date,'start of month') IS period",
        name="valid_date",
    ),
    check("status IN ('submitted','processing','review','approved','rejected')", name="state"),
    sa.Index("ix_employee_history", "employee_id", "expense_date"),
    sa.Index("ix_budget_spend", *dimensions, "status"),
)
reservations = table(
    "budget_reservations",
    ref("claim_id", "expense_claims"),
    sa.PrimaryKeyConstraint("claim_id"),
    timestamp(),
    C("released_at", sa.DateTime),
    check("released_at IS NULL OR released_at>=created_at", name="release"),
)
receipts = table(
    "receipts",
    key(),
    ref("claim_id", "expense_claims"),
    required("sha256"),
    required("location"),
    sa.Index("ix_fingerprint", "sha256"),
    check("length(sha256)=64 AND sha256 NOT GLOB '*[^a-f0-9]*'", name="digest"),
)
extractions = table(
    "receipt_extractions",
    key(),
    ref("receipt_id", "receipts"),
    required("model_version"),
    C("evidence", sa.JSON(none_as_null=True), nullable=False),
    timestamp(),
)
items = table(
    "receipt_items",
    key(),
    ref("extraction_id", "receipt_extractions"),
    required("description"),
    C("amount_minor", sa.Integer),
    check(
        "amount_minor IS NULL OR (typeof(amount_minor)='integer' AND amount_minor>=0)",
        name="line_amount",
    ),
)
policies = table(
    "policy_versions", key(), C("effective_from", sa.Date, nullable=False), required("document")
)
runs = table(
    "workflow_runs",
    key(),
    ref("claim_id", "expense_claims"),
    required("status"),
    required("checkpoint_id"),
    C("details", sa.JSON),
    timestamp(),
    C("finished_at", sa.DateTime),
)
checks = table(
    "check_results",
    key(),
    ref("run_id", "workflow_runs"),
    C("policy_id", S, FK("policy_versions.id")),
    required("code"),
    required("outcome"),
    C("details", sa.JSON),
    timestamp(),
)
reviews = table(
    "review_decisions",
    key(),
    ref("claim_id", "expense_claims"),
    ref("reviewer_id", "employees"),
    required("action"),
    required("justification"),
    timestamp(),
    check("action IN ('approve','reject','request_correction')", name="decision"),
)
audit = table(
    "audit_events",
    key(),
    ref("claim_id", "expense_claims"),
    required("event_type"),
    required("actor"),
    C("details", sa.JSON),
    timestamp(),
)
datasets = table(
    "datasets",
    key(),
    required("version"),
    C("seed", sa.Integer, nullable=False),
    C("as_of", sa.Date, nullable=False),
    required("digest"),
    C("counts", sa.JSON, nullable=False),
)

signatures = table(
    "receipt_signatures",
    C("receipt_id", S, FK("receipts.id"), primary_key=True),
    C("image", sa.LargeBinary, nullable=False),
    required("dhash"),
    C("merchant", S, nullable=False),
    C("number", S, nullable=False),
    C("day", sa.Date),
    C("total_minor", sa.Integer),
    C("currency", S),
    sa.Index("ix_receipt_identifier", "merchant", "number"),
    sa.Index("ix_receipt_day", "day", "currency"),
)

authorizations = table(
    "business_authorizations",
    key(),
    ref("employee_id", "employees"),
    ref("category", "expense_categories"),
    required("purpose"),
    required("document"),
    C("approved", sa.Boolean(create_constraint=True, name="approved"), nullable=False),
    C("checks", sa.JSON, nullable=False),
    C("attendees", sa.Integer),
    C("nights", sa.Integer),
    check("attendees IS NULL OR attendees > 0", name="attendees"),
    check("nights IS NULL OR nights > 0", name="nights"),
)
transactions = table(
    "employee_transactions",
    key(),
    ref("employee_id", "employees"),
    C("authorization_id", S, FK("business_authorizations.id"), unique=True),
    required("merchant"),
    required("receipt_number"),
    required("currency"),
    money("amount_minor"),
    C("day", sa.Date, nullable=False),
    required("status"),
    check("status IN ('posted','pending','reversed','company_paid')", name="state"),
    sa.Index("ix_transaction_lookup", "employee_id", "day", "receipt_number"),
)
matches = table(
    "transaction_matches",
    C("transaction_id", S, FK("employee_transactions.id"), primary_key=True),
    C("claim_id", S, FK("expense_claims.id"), nullable=False, unique=True),
)
