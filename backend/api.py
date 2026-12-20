"""Single-worker local API. Supply identities through server-managed bearer tokens."""

import asyncio
import base64
import hashlib
import json
import os
import secrets
import sqlite3
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import date
from importlib.util import find_spec
from pathlib import Path
from typing import Annotated, Literal

import httpx
import sqlalchemy as sa
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from ollama import ResponseError
from PIL import Image
from pydantic import Field

from backend.ai.policy_search import answer, claim_search
from backend.core.config import Settings
from backend.dashboard import overview, reports
from backend.database import schema as db
from backend.database.engine import database
from backend.domain.contracts import (
    Claim,
    Contract,
    Currency,
    Evidence,
    Identifier,
    Minor,
    ReviewDecision,
)
from backend.domain.policy import REQUIRED, RISKS, Facts, select
from backend.finance import authorize_exception, balance, latest
from backend.guard import RequestGuard
from backend.review import ExceptionRequest, controls, is_manager
from backend.workflow import Json, State, Workflow, replay_evidence, unpack
from pipelines.policies import Encoder


class Submission(Contract):
    claim_id: Identifier
    category: Identifier
    amount_minor: Minor = Field(gt=0)
    currency: Currency
    expense_date: date
    note: str = Field(default="", max_length=2000)
    image_base64: str = Field(min_length=1, max_length=13_333_336)
    mode: Literal["ocr", "replay", "text", "vision", "selective"] = "ocr"


class Action(Contract):
    revision: int = Field(strict=True, ge=0)
    justification: str = Field(min_length=1, max_length=2000)


class Decision(Action):
    action: Literal["approve", "reject"]


class CorrectedEvidence(Evidence):
    transaction_date: date | None = None


class Correction(Action):
    evidence: CorrectedEvidence
    facts: Facts


class Question(Contract):
    day: date
    question: str = Field(min_length=1, max_length=512)
    method: Literal["keyword", "semantic"] = "semantic"
    llm: bool = False


class Inquiry(Contract):
    topic: Literal["flags", "similar", "policy", "budget", "brief"]
    question: str = Field(default="", max_length=512)
    extra_minor: Minor = 0


def create_app(
    settings: Settings | None = None,
    engine: sa.Engine | None = None,
    keys: dict[str, str] | None = None,
    *,
    today: Callable[[], date] | None = None,
) -> FastAPI:
    cfg = settings or Settings()
    ledger = engine if engine is not None else database(cfg.data_dir / "expenses.sqlite")
    tokens: dict[str, str] = {}
    managers: frozenset[str] = frozenset()
    flow: Workflow
    encoder: Encoder | None = None

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        nonlocal flow, managers
        tokens.update(
            keys
            if keys is not None
            else json.loads((cfg.data_dir / "api-keys.json").read_text(encoding="utf8"))
        )
        if (
            not tokens
            or len(set(tokens.values())) != len(tokens)
            or any(
                len(t) < 32 or not t.isascii() or not t.isprintable() or " " in t
                for t in tokens.values()
            )
        ):
            raise ValueError("Invalid local credential configuration")
        with ledger.connect() as conn:
            users = dict(
                conn.execute(sa.select(db.employees.c.id, db.employees.c.role)).tuples().all()
            )
            if not tokens.keys() <= users.keys():
                raise ValueError("Unknown employee in credential configuration")
            managers = frozenset(k for k in tokens if users[k] == "manager")
        flow = Workflow(ledger, cfg, managers)
        app.state.workflow = flow
        try:
            flow.recover()
            yield
        finally:
            flow.close()
            if engine is None:
                ledger.dispose()

    app = FastAPI(title="Expense Intelligence", lifespan=lifespan)
    app.add_middleware(RequestGuard)
    security = HTTPBearer(auto_error=False)

    def identity(auth: Annotated[HTTPAuthorizationCredentials | None, Depends(security)]) -> str:
        if auth and auth.credentials.isascii():
            for user, token in tokens.items():
                if secrets.compare_digest(auth.credentials, token):
                    if keys is None:
                        try:
                            current = json.loads(
                                (cfg.data_dir / "api-keys.json").read_text(encoding="utf8")
                            )
                        except (OSError, ValueError):
                            current = {}
                        if not isinstance(current, dict) or current.get(user) != token:
                            break
                    with ledger.connect() as conn:
                        if not conn.scalar(
                            sa.select(db.employees.c.id).where(db.employees.c.id == user)
                        ):
                            break
                        if user in managers and not is_manager(conn, user):
                            raise HTTPException(
                                403, "Role changed. Restart the service to reload access."
                            )
                    return user
        raise HTTPException(401, "Authentication required", headers={"WWW-Authenticate": "Bearer"})

    def manager(user: Annotated[str, Depends(identity)]) -> str:
        if user not in managers:
            raise HTTPException(403, "Reviewer access required")
        return user

    User = Annotated[str, Depends(identity)]
    Manager = Annotated[str, Depends(manager)]

    @app.exception_handler(httpx.HTTPError)
    @app.exception_handler(ResponseError)
    @app.exception_handler(OSError)
    async def dependency_failure(request: Request, exc: Exception) -> JSONResponse:
        return JSONResponse(
            {"detail": "Local dependency unavailable", "code": "DEPENDENCY_UNAVAILABLE"},
            status_code=503,
        )

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            {"detail": "Invalid request fields", "code": "INVALID_FIELDS"}, status_code=422
        )

    @app.exception_handler(ValueError)
    async def conflict(request: Request, exc: ValueError) -> JSONResponse:
        return JSONResponse(
            {"detail": "Invalid input, missing configuration or stale request", "code": "CONFLICT"},
            status_code=409,
        )

    @app.exception_handler(sa.exc.SQLAlchemyError)
    @app.exception_handler(sqlite3.Error)
    async def unavailable(request: Request, exc: Exception) -> JSONResponse:
        return JSONResponse(
            {"detail": "Storage unavailable. Retry the same request.", "code": "STORAGE_ERROR"},
            status_code=503,
        )

    def access(cid: str, user: str) -> State:
        try:
            state = flow.state(cid)
        except KeyError:
            raise HTTPException(404, "Unknown claim") from None
        if user not in managers and Claim.model_validate_json(state["claim"]).employee_id != user:
            raise HTTPException(404, "Unknown claim")
        if not state.get("status"):
            raise HTTPException(503, "Workflow pending recovery")
        return state

    def view(s: State, user: str) -> Json:
        c, e, f = unpack(s)
        with ledger.connect() as conn:
            messages = conn.execute(
                sa.select(db.audit.c.actor, db.audit.c.details, db.audit.c.created_at)
                .where(db.audit.c.claim_id == c.claim_id, db.audit.c.event_type == "clarification")
                .order_by(sa.literal_column("rowid"))
            )
            discussion = [dict(r._mapping) for r in messages]
        return dict(
            discussion=discussion,
            claim=c,
            status=s["status"],
            revision=s["revision"],
            mode=s["mode"],
            evidence=e,
            route=s.get("route"),
            suggestions=s.get("suggestions", {}) if user in managers and not s["revision"] else {},
            facts=f if user in managers else None,
            enterprise=s["result"].get("enterprise") if user in managers else None,
            blocked=s["blocked"],
            read_only=s.get("read_only", False),
            signals=s["result"]["signals"]
            if user in managers
            else [
                {"code": r["code"], "resolution": r.get("resolution")}
                for r in s["result"]["signals"]
            ],
        )

    @app.get("/health")
    def health() -> Json:
        return {
            "status": "degraded" if flow.degraded or flow.isolated else "ready",
            "isolated": len(flow.isolated),
        }

    @app.get("/session")
    def session(user: User) -> Json:
        with ledger.connect() as conn:
            categories = conn.scalars(
                sa.select(db.categories.c.id).order_by(db.categories.c.id)
            ).all()
        return dict(
            user=user,
            manager=user in managers,
            live=cfg.mode == "live",
            assistant=find_spec("google") is not None and find_spec("google.adk") is not None,
            categories=categories,
        )

    @app.get("/overview")
    def summary(user: User) -> Json:
        return overview(ledger, None if user in managers else user)

    @app.get("/evaluations")
    def evaluations(user: User) -> Json:
        return reports()

    @app.post("/claims")
    def submit(body: Submission, user: User) -> Json:
        if body.mode in ("text", "vision") and cfg.mode != "live":
            raise HTTPException(409, "Live models disabled")
        try:
            data = base64.b64decode(body.image_base64, validate=True)
        except ValueError as exc:
            raise HTTPException(422, "Malformed receipt encoding") from exc
        try:
            claim = Claim.model_validate(
                body.model_dump(exclude={"image_base64", "mode"})
                | {"employee_id": user, "receipt_sha256": hashlib.sha256(data).hexdigest()}
            )
            submitted = today() if today else date.today()
            if body.mode == "replay":
                submitted = replay_evidence(claim.receipt_sha256).transaction_date or submitted
            state = flow.start(claim, data, body.mode, Facts(submitted=submitted, checks={}))
        except (OSError, Image.DecompressionBombError) as exc:
            raise HTTPException(422, "Invalid image") from exc
        return view(state, user)

    @app.get("/claims")
    def listing(
        user: User,
        status: Literal["review", "processing", "approved", "rejected"] | None = None,
        offset: int = 0,
    ) -> list[Json]:
        c = db.claims.c
        reviewed = sa.exists().where(db.reviews.c.claim_id == c.id)
        query = (
            sa.select(
                c.id,
                c.employee_id,
                c.status,
                c.amount_minor,
                c.currency,
                c.category,
                c.expense_date,
                reviewed.label("reviewed"),
                db.runs.c.finished_at,
            )
            .outerjoin(db.runs, db.runs.c.claim_id == c.id)
            .where(sa.exists().where(db.signatures.c.receipt_id == c.id))
        )
        if user not in managers:
            query = query.where(c.employee_id == user)
        if status:
            query = query.where(c.status == status)
        with ledger.connect() as conn:
            return [
                dict(
                    {k: v for k, v in r.items() if k != "details"},
                    risks=(r["details"] or {}).get("risks", []),
                )
                if user in managers
                else {k: v for k, v in r.items() if k != "details"}
                for r in conn.execute(
                    query.add_columns(db.runs.c.details)
                    .order_by(db.runs.c.created_at.desc(), c.id)
                    .offset(max(0, offset))
                    .limit(100)
                ).mappings()
            ]

    @app.get("/claims/{cid}")
    def inspect(cid: Identifier, user: User) -> Json:
        return view(access(cid, user), user)

    @app.get("/claims/{cid}/progress")
    def progress(cid: Identifier, user: User) -> Json:
        if flow.degraded or cid in flow.isolated:
            access(cid, user)
            return {"stage": "reconciliation_required"}
        snapshot = flow.graph.get_state(flow.config(cid))
        values = snapshot.values
        if (
            not values.get("claim")
            or Claim.model_validate_json(values["claim"]).employee_id != user
        ):
            raise HTTPException(404, "Unknown claim")
        return {"stage": snapshot.next[0] if snapshot.next else "complete"}

    @app.post("/claims/{cid}/clarifications")
    def clarify(cid: Identifier, body: Action, user: User) -> Json:
        with flow.lock:
            s = access(cid, user)
            if s.get("read_only"):
                raise HTTPException(409, "Checkpoint reconciliation required")
            owner = unpack(s)[0].employee_id == user
            if s["status"] != "review" or body.revision != s["revision"]:
                raise HTTPException(409, "Review changed. Refresh the claim.")
            discussion = view(s, user)["discussion"]
            if owner and not any(
                m["actor"] != user and m["details"]["revision"] == body.revision for m in discussion
            ):
                raise HTTPException(403, "No open clarification request")
            uid = hashlib.sha256(json.dumps([cid, user, body.model_dump()]).encode()).hexdigest()
            with ledger.begin() as conn:
                if not conn.scalar(sa.select(db.audit.c.id).where(db.audit.c.id == uid)):
                    conn.execute(
                        db.audit.insert().values(
                            id=uid,
                            actor=user,
                            claim_id=cid,
                            event_type="clarification",
                            details=body.model_dump(),
                        )
                    )
            return view(s, user)

    @app.get("/claims/{cid}/receipt")
    def receipt(cid: Identifier, user: User) -> Response:
        data = access(cid, user)["image"]
        return Response(
            data,
            media_type="image/png" if data.startswith(b"\x89PNG") else "image/jpeg",
            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
        )

    @app.get("/claims/{cid}/trace")
    def trace(cid: Identifier, user: Manager) -> Json:
        s = access(cid, user)
        return dict(
            run=cid,
            source=next((n["source"] for n in s["traces"] if "source" in n), s["mode"]),
            nodes=s["traces"],
            status=s["status"],
            revision=s["revision"],
            mode=s["mode"],
            pending_review=s["status"] == "review",
            preflight={
                "policy": s["policy_checks"],
                "risks": s["risks"],
                "available_minor": s["available"],
            },
        )

    @app.get("/claims/{cid}/history")
    def history(cid: Identifier, user: Manager) -> list[Json]:
        access(cid, user)
        a = db.audit
        with ledger.connect() as conn:
            return [
                dict(r)
                for r in conn.execute(
                    sa.select(a).where(a.c.claim_id == cid).order_by(sa.literal_column("rowid"))
                ).mappings()
            ]

    @app.get("/claims/{cid}/context")
    def context(cid: Identifier, user: Manager) -> Json:
        state = access(cid, user)
        claim, _, _ = unpack(state)
        policy = select(flow.policies, claim.expense_date)
        rules = [r for r in policy.rules if r.category in ("all", claim.category)] if policy else []
        with ledger.connect() as conn:
            details = latest(conn, cid)
            if not details or details["revision"] != state["revision"]:
                raise HTTPException(409, "Review changed. Refresh the claim.")
            gate = controls(conn, cid, details, user)
            if gate["grant"] and gate["grant"]["actor"] not in managers:
                gate["reasons"].append("Finance reviewer disabled. Reassess this claim")
            if state.get("read_only"):
                gate["reasons"].append("Checkpoint reconciliation required")
            if state.get("read_only") or state["status"] != "review":
                gate["can_authorize"] = False
            reviews = (
                conn.execute(
                    sa.select(db.reviews)
                    .where(db.reviews.c.claim_id == cid)
                    .order_by(db.reviews.c.created_at)
                )
                .mappings()
                .all()
            )
        return dict(
            controls=gate,
            reviews=[dict(r) for r in reviews],
            rules=[dict(citation=policy.cite(r), text=r.body(), title=r.title) for r in rules]
            if policy
            else [],
            checks=sorted({r.fact for r in rules if r.fact in REQUIRED | RISKS}),
        )

    @app.get("/claims/{cid}/budget")
    def budget(cid: Identifier, user: Manager) -> Json:
        claim, _, _ = unpack(access(cid, user))
        with ledger.connect() as conn:
            dept = conn.execute(
                sa.select(db.claims.c.department_id).where(db.claims.c.id == cid)
            ).scalar_one()
            snap = balance(conn, dept, claim)
            return dict(**snap.model_dump(), remaining_minor=snap.remaining_minor)

    def scoped_rules(
        claim: Claim, codes: list[str], question: str
    ) -> tuple[str, list[dict[str, str]]]:
        nonlocal encoder
        policy = select(flow.policies, claim.expense_date)
        folder = cfg.data_dir / "bge"
        if (folder / "model.onnx").is_file() and (folder / "tokenizer.json").is_file():
            try:
                if encoder is None:
                    encoder = Encoder(folder)
                return claim_search(policy, claim.category, codes, question, folder, encoder)
            except Exception:
                # ONNX providers raise multiple unrelated native exception types.
                # Retry the same date/category scope with deterministic FTS only.
                encoder = None
        return claim_search(policy, claim.category, codes, question, folder, None)

    @app.post("/claims/{cid}/investigate")
    async def investigate_claim(cid: Identifier, body: Inquiry, user: Manager) -> Json:
        s = access(cid, user)
        try:
            from backend.investigator import investigate
        except ImportError as exc:
            raise HTTPException(503, "Install the assistant extra") from exc
        with ledger.connect() as conn:
            if not is_manager(conn, user):
                raise HTTPException(403, "Reviewer access required")
        if body.question and body.topic != "policy":
            raise HTTPException(422, "Questions must use the policy tool")
        source = {"budget": "budget", "policy": "context", "brief": "context"}.get(
            body.topic, "signals"
        )
        evidence: Json = {}
        signals = s["result"]["signals"]
        if body.topic in ("brief", "flags", "similar"):
            evidence["signals"] = signals
        if body.topic in ("brief", "similar"):
            current_claim = unpack(s)[0]
            related = sorted({cid for signal in signals for cid in signal.get("related", [])})[:10]
            claims = db.claims.c
            with ledger.connect() as conn:
                linked = conn.execute(
                    sa.select(
                        claims.id,
                        claims.category,
                        claims.amount_minor,
                        claims.currency,
                        claims.status,
                        claims.expense_date,
                    )
                    .where(claims.id.in_(related))
                    .order_by(claims.id)
                ).mappings()
                evidence.update(
                    requested=current_claim.amount_minor,
                    currency=current_claim.currency,
                    linked=[
                        dict(row) | {"expense_date": row["expense_date"].isoformat()}
                        for row in linked
                    ],
                )
        if body.topic in ("brief", "budget"):
            evidence.update(budget(cid, user), extra_minor=body.extra_minor)
        if body.topic in ("brief", "policy"):
            c, e, _ = unpack(s)
            method, rules = await asyncio.to_thread(
                scoped_rules, c, [signal["code"] for signal in signals], body.question
            )
            evidence.update(retrieval=method, rules=rules)
            if body.topic == "brief":
                gate = context(cid, user)["controls"]
                evidence.update(
                    status=s["status"],
                    requested=c.amount_minor,
                    printed=e.total_minor,
                    printed_currency=e.currency,
                    editors=gate["editors"],
                    exceptions=gate["exceptions"],
                    reasons=gate["reasons"],
                )
        report, tools = await investigate(body.topic, evidence)
        current = access(cid, user)
        if (current["revision"], current["status"]) != (s["revision"], s["status"]):
            raise HTTPException(409, "Claim changed during investigation")
        return dict(
            answer=report,
            tools=tools,
            retrieval=evidence.get("retrieval"),
            citations=[r["citation"] for r in evidence.get("rules", [])],
            source=source,
            revision=s["revision"],
            claim_id=cid,
        )

    def act(cid: str, user: str, body: Action) -> Json:
        state = access(cid, user)
        if state.get("read_only"):
            raise HTTPException(409, "Checkpoint reconciliation required")
        if unpack(state)[0].employee_id == user:
            raise HTTPException(403, "Independent review required")
        decision = ReviewDecision(
            claim_id=cid,
            reviewer_id=user,
            justification=body.justification,
            action=body.action if isinstance(body, Decision) else "request_correction",
        )
        if isinstance(body, Correction):
            result = flow.resume(decision, body.revision, body.evidence, body.facts)
        else:
            result = flow.resume(decision, body.revision)
        if result.get("blocked"):
            reasons = context(cid, user)["controls"]["reasons"]
            raise HTTPException(
                409, ". ".join(reasons) or "Approval blocked. Refresh and check available funds."
            )
        return view(result, user)

    @app.post("/claims/{cid}/exceptions")
    def exception(cid: Identifier, body: ExceptionRequest, user: Manager) -> Json:
        with flow.lock:
            state = access(cid, user)
            if (
                state.get("read_only")
                or state["status"] != "review"
                or state["revision"] != body.revision
            ):
                raise HTTPException(409, "Review changed. Refresh the claim.")
            try:
                authorize_exception(ledger, cid, user, body, authorized=managers)
            except PermissionError as exc:
                raise HTTPException(403, "Independent Finance manager required") from exc
            return context(cid, user)

    @app.post("/claims/{cid}/corrections")
    def correct(cid: Identifier, body: Correction, user: Manager) -> Json:
        return act(cid, user, body)

    @app.post("/claims/{cid}/review")
    def decide(cid: Identifier, body: Decision, user: Manager) -> Json:
        return act(cid, user, body)

    @app.post("/recover")
    def recover(user: Manager) -> Json:
        resumed = flow.recover()
        return {"resumed": resumed, "isolated": sorted(flow.isolated), "degraded": flow.degraded}

    @app.post("/policies/search")
    def search(body: Question, user: User) -> Json:
        nonlocal encoder
        folder = cfg.data_dir / "bge"
        if body.method == "semantic" and encoder is None:
            if not (folder / "model.onnx").exists():
                raise HTTPException(503, "Build the policy index first")
            encoder = Encoder(folder)
        return {
            "answer": answer(
                flow.policies,
                body.day,
                body.question,
                folder,
                encoder if body.method == "semantic" else None,
                cfg if body.llm else None,
            )
        }

    if Path("frontend/dist/index.html").is_file():
        app.mount("/app", StaticFiles(directory="frontend/dist", html=True), name="dashboard")
    return app


def provision(target: Path) -> None:
    """Preserve existing local tokens when adding the second manager and Finance."""
    keys = json.loads(target.read_text(encoding="utf8")) if target.exists() else {}
    if not isinstance(keys, dict):
        raise ValueError("Invalid credentials file")
    for emp in ("EMP001", "EMP002", "EMP003", "EMP011", "EMP031"):
        keys.setdefault(emp, secrets.token_urlsafe(32))
    temp = target.with_name("api-keys.json." + secrets.token_hex(8) + ".tmp")
    with os.fdopen(
        os.open(temp, os.O_WRONLY | os.O_EXCL | os.O_CREAT, 0o600), "w", encoding="utf8"
    ) as file:
        json.dump(keys, file)
    temp.replace(target)


if __name__ == "__main__":
    target = Settings().data_dir / "api-keys.json"
    provision(target)
    print("Local demo credentials ready in", target)
