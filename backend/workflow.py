"""Local durable expense workflow. Checkpoints contain private data, traces do not."""

import hashlib
import json
import logging
import operator
import sqlite3
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path
from threading import RLock
from typing import Annotated, Any, Literal, TypedDict, cast

import sqlalchemy as sa
from langchain_core.runnables import Runnable, RunnableConfig, RunnableLambda
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, StateSnapshot, interrupt
from langsmith import tracing_context
from PIL import Image

from backend import enterprise, finance
from backend.ai.extraction import Extractor, reconcile, selective
from backend.core.config import Settings
from backend.database import schema as db
from backend.domain.contracts import Claim, Evidence, ReviewDecision
from backend.domain.financial import fingerprint
from backend.domain.policy import Facts, evaluate, load
from pipelines.ocr import breakdown, parse, preprocess, read
from pipelines.ocr import engine as ocr_engine

Json = dict[str, Any]
LOG = logging.getLogger("expense.workflow")
ROOT = Path(__file__).resolve().parents[1]


class State(TypedDict, total=False):
    cid: str
    digest: str
    claim: str
    image: bytes
    facts: str
    evidence: str
    source: str
    mode: str
    revision: int
    correction: str
    decision: str
    policy_checks: list[str]
    risks: list[str]
    available: int
    result: Json
    status: str
    blocked: bool
    read_only: bool
    attempts: int
    route: str
    suggestions: dict[str, str]
    traces: Annotated[list[Json], operator.add]


def traced(name: str, node: Callable[[State], Json]) -> Callable[[State], Json]:
    def run(state: State) -> Json:
        started = datetime.now(UTC).isoformat()
        start = time.perf_counter()
        try:
            update = node(state)
        except Exception as exc:
            LOG.warning(json.dumps(dict(node=name, error=type(exc).__name__)))
            raise
        metric = dict(
            run=state["cid"],
            node=name,
            started=started,
            revision=state.get("revision", 0),
            ms=round((time.perf_counter() - start) * 1000, 2),
        )
        if "attempts" in update:
            metric["attempts"] = update["attempts"]
            metric["route"] = update["route"]
        if "evidence" in update:
            metric["mode"] = state["mode"]
            metric["source"] = update["source"]
            metric["flags"] = json.loads(update["evidence"])["quality_flags"]
        if "status" in update:
            metric["status"] = update["status"]
        LOG.info(
            json.dumps({k: v for k, v in metric.items() if k not in {"run", "source", "flags"}})
        )
        return {**update, "traces": [metric]}

    return run


def unpack(s: State) -> tuple[Claim, Evidence, Facts]:
    return (
        Claim.model_validate_json(s["claim"]),
        Evidence.model_validate_json(s["evidence"]),
        Facts.model_validate_json(s["facts"]),
    )


def replay_evidence(digest: str) -> Evidence:
    records = json.loads((ROOT / "evaluations/reports/phase4/compare-ocr.json").read_text())[
        "records"
    ]
    record = next((r for r in records if r["sha256"] == digest), None)
    if record is None:
        raise ValueError("Unknown replay image")
    return Evidence.model_validate_json(json.dumps(record["prediction"]))


def extract(s: State, settings: Settings) -> Json:
    mode = s["mode"]
    attempts = 0
    route = "extraction_failed" if mode == "selective" else mode
    suggestions: dict[str, str] = {}
    if mode == "replay":
        evidence = replay_evidence(hashlib.sha256(s["image"]).hexdigest())
    else:
        try:
            with (
                Image.open(BytesIO(s["image"])) as image,
                ocr_engine(settings.data_dir / "tessdata") as api,
            ):
                text = read(api, preprocess(image))
                evidence = Evidence.model_validate_json(json.dumps(parse(text)))
                if mode in ("text", "vision"):
                    model = Extractor(settings, "vision" if mode == "vision" else "text")
                    header, attempts, _ = model.extract(image if mode == "vision" else text)
                    evidence = reconcile(header, text)
                evidence = Evidence.model_validate(evidence.model_dump() | breakdown(text))
                if mode == "selective":
                    evidence, route, attempts, suggestions = selective(
                        settings, image, evidence, text
                    )
        except (OSError, RuntimeError, ValueError):
            evidence = Evidence(quality_flags=("EXTRACTION_FAILED",))
    source = (
        ("vision:" + settings.vision_model if attempts else "ocr") if mode == "selective" else mode
    )
    if mode in ("text", "vision"):
        model_name = settings.model if mode == "text" else settings.vision_model
        source = f"{mode}:{model_name}"
    return dict(
        evidence=evidence.model_dump_json(),
        source=source,
        attempts=attempts,
        route=route,
        suggestions=suggestions,
    )


class Workflow:
    def __init__(self, engine: sa.Engine, settings: Settings, reviewers: frozenset[str]):
        self.engine = engine
        self.settings = settings
        self.reviewers = reviewers
        self.policies = load()
        self.lock = RLock()
        self.conn = sqlite3.connect(settings.data_dir / "workflow.sqlite", check_same_thread=False)
        self.isolated: set[str] = set()
        self.degraded = False
        try:
            self.saver = SqliteSaver(self.conn)
            if self.conn.execute("PRAGMA quick_check").fetchone() != ("ok",):
                raise sqlite3.DatabaseError("Checkpoint integrity failure")
            self.saver.setup()
        except sqlite3.DatabaseError:
            self.conn.close()
            self.degraded = True
            LOG.error("Checkpoint database unavailable; ledger reads only")
            self.conn = sqlite3.connect(":memory:", check_same_thread=False)
            self.saver = SqliteSaver(self.conn)
            self.saver.setup()
        self.graph = self.build()

    def close(self) -> None:
        self.conn.close()

    def build(self) -> Any:
        checks = StateGraph(State)

        def policy(s: State) -> Json:
            return {"policy_checks": [x.code for x in evaluate(self.policies, *unpack(s))]}

        def department(conn: sa.Connection, c: Claim) -> str:
            return str(
                conn.execute(
                    sa.select(db.employees.c.department_id).where(
                        db.employees.c.id == c.employee_id
                    )
                ).scalar_one()
            )

        def budget(s: State) -> Json:
            c, _, _ = unpack(s)
            with self.engine.connect() as conn:
                return {"available": finance.balance(conn, department(conn, c), c).remaining_minor}

        def risk(s: State) -> Json:
            c, e, _ = unpack(s)
            sig = fingerprint(s["image"], c.receipt_sha256, e)
            with self.engine.connect() as conn:
                return {
                    "risks": [
                        x.code for x in finance.risks(conn, c, department(conn, c), sig, None)
                    ]
                }

        # Return only branch results, avoiding a second merge of prior trace entries.
        for name, handler in (("policy", policy), ("budget", budget), ("risk", risk)):
            checks.add_node(name, RunnableLambda(traced(name, handler)))
            checks.add_edge(START, name)
            checks.add_edge(name, END)
        parallel = cast(Runnable[State, Json], checks.compile())

        def inspect(s: State) -> Json:
            if s["mode"] in {"ocr", "selective"} and not s["revision"]:
                c, e, f = unpack(s)
                with self.engine.connect() as conn:
                    _, verified = enterprise.resolve(conn, c, e, f.submitted)
                s = cast(State, {**s, "facts": verified.model_dump_json()})
            data = parallel.invoke(cast(State, {**s, "traces": []}))
            return {k: data[k] for k in ("traces", "policy_checks", "available", "risks")}

        def assess(s: State) -> Json:
            c, e, f = unpack(s)
            correction = (
                ReviewDecision.model_validate_json(s["correction"]) if s.get("correction") else None
            )
            result = finance.submit(
                self.engine,
                c,
                e,
                s["image"],
                f,
                self.policies,
                s["source"],
                use_enterprise=s["mode"] in {"ocr", "selective"},
                correction=correction,
                revision=s["revision"],
                authorized=self.reviewers,
            )
            update: Json = dict(
                result=result.model_dump(mode="json"), status=result.status, blocked=False
            )
            if result.enterprise:
                with self.engine.connect() as conn:
                    recorded = finance.latest(conn, c.claim_id)
                if recorded is None:
                    raise ValueError("Missing enterprise assessment")
                update["facts"] = Facts.model_validate_json(
                    json.dumps(recorded["facts"])
                ).model_dump_json()
            return update

        def review(s: State) -> Json:
            request = interrupt({"claim_id": s["cid"], "revision": s["revision"]})
            decision = ReviewDecision.model_validate(request["decision"])
            trace = dict(
                started=datetime.now(UTC).isoformat(),
                run=s["cid"],
                node="review",
                revision=s["revision"],
                action=decision.action,
            )
            if decision.reviewer_id not in self.reviewers:
                raise ValueError("Reviewer disabled")
            if decision.action == "request_correction":
                return dict(
                    traces=[trace],
                    correction=decision.model_dump_json(),
                    revision=s["revision"] + 1,
                    evidence=request["evidence"],
                    facts=request["facts"],
                    source="reviewer",
                    decision="",
                    blocked=False,
                )
            return {"decision": decision.model_dump_json(), "traces": [trace]}

        def finalize(s: State) -> Json:
            d = ReviewDecision.model_validate_json(s["decision"]) if s.get("decision") else None
            outcome: Literal["approved", "rejected"] = (
                "rejected" if d and d.action == "reject" else "approved"
            )
            try:
                deferred = finance.settle(
                    self.engine,
                    s["cid"],
                    outcome,
                    d,
                    authorized=self.reviewers,
                    revision=s["revision"],
                )
                if deferred:
                    return dict(status="review", blocked=True, decision="")
            except ValueError:
                with self.engine.connect() as conn:
                    status = conn.scalar(
                        sa.select(db.claims.c.status).where(db.claims.c.id == s["cid"])
                    )
                if status != "review":
                    raise
                return dict(status="review", blocked=True, decision="")
            return dict(status=outcome, blocked=False)

        graph = StateGraph(State)
        graph.add_node(
            "extract", RunnableLambda(traced("extract", lambda s: extract(s, self.settings)))
        )
        graph.add_node("checks", RunnableLambda(inspect))
        graph.add_node("assess", RunnableLambda(traced("assess", assess)))
        graph.add_node("review", RunnableLambda(review))
        graph.add_node("finalize", RunnableLambda(traced("finalize", finalize)))
        graph.add_edge(START, "extract")
        graph.add_edge("extract", "checks")
        graph.add_edge("checks", "assess")
        graph.add_conditional_edges(
            "assess",
            lambda s: (
                "review"
                if s["status"] == "review"
                else "finalize"
                if s["status"] == "processing"
                else END
            ),
        )
        graph.add_conditional_edges(
            "review", lambda s: "finalize" if s.get("decision") else "checks"
        )
        graph.add_conditional_edges(
            "finalize", lambda s: "review" if s["status"] == "review" else END
        )
        return graph.compile(checkpointer=self.saver)

    def config(self, cid: str) -> RunnableConfig:
        return {"configurable": {"thread_id": cid}}

    def ledger_state(self, cid: str) -> State:
        """Read committed evidence without constructing a resumable graph."""
        with self.engine.connect() as conn:
            details = finance.latest(conn, cid)
            if not details:
                raise KeyError(cid)
            revision = details["revision"]
            row = conn.execute(sa.select(db.claims).where(db.claims.c.id == cid)).mappings().one()
            image, digest = conn.execute(
                sa.select(db.signatures.c.image, db.receipts.c.sha256)
                .join(db.receipts, db.receipts.c.id == db.signatures.c.receipt_id)
                .where(db.receipts.c.id == cid)
            ).one()
            if hashlib.sha256(image).hexdigest() != digest:
                raise ValueError("Receipt integrity failure")
            evidence = conn.scalar(
                sa.select(db.extractions.c.evidence).where(
                    db.extractions.c.id == (f"{cid}:{revision}" if revision else cid)
                )
            )
            run = conn.scalar(sa.select(db.runs.c.details).where(db.runs.c.id == cid)) or {}
        claim = Claim.model_validate(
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
            | dict(claim_id=cid, receipt_sha256=digest)
        )
        result = finance.Assessment.model_validate(details["assessment"])
        return State(
            cid=cid,
            claim=claim.model_dump_json(),
            image=image,
            evidence=json.dumps(evidence),
            facts=json.dumps(details["facts"]),
            revision=revision,
            mode=run.get("mode", "unknown"),
            status=row["status"],
            result=details["assessment"],
            blocked=True,
            read_only=True,
            policy_checks=[f["code"] for f in details["findings"]],
            risks=run.get("risks", []),
            traces=run.get("traces", []),
            available=result.before.remaining_minor,
        )

    def state(self, cid: str) -> State:
        if self.degraded or cid in self.isolated:
            return self.ledger_state(cid)
        snapshot = self.graph.get_state(self.config(cid))
        if not snapshot.values:
            return self.ledger_state(cid)
        return cast(State, snapshot.values)

    def drive(self, cid: str, value: Any) -> State:
        config = self.config(cid)
        with tracing_context(enabled=False):
            self.graph.invoke(value, config, durability="sync")
        return self.sync_run(cid, self.graph.get_state(config))

    def sync_run(self, cid: str, snap: StateSnapshot) -> State:
        s = cast(State, snap.values)
        checkpoint = snap.config["configurable"]["checkpoint_id"]
        values = dict(
            status=s["status"],
            checkpoint_id=checkpoint,
            details=dict(
                mode=s["mode"],
                revision=s["revision"],
                traces=s["traces"],
                policy=s["policy_checks"],
                risks=s["risks"],
                available=s["available"],
            ),
            finished_at=None if snap.next else sa.func.current_timestamp(),
        )
        with self.engine.begin() as conn:
            runs = db.runs
            exists = conn.scalar(sa.select(runs.c.checkpoint_id).where(runs.c.id == cid))
            if exists == checkpoint:
                return s
            if exists:
                conn.execute(runs.update().where(runs.c.id == cid).values(**values))
            else:
                conn.execute(runs.insert().values(id=cid, claim_id=cid, **values))
            for key in ("policy_checks", "risks", "available"):
                check_id = f"{cid}:{s['revision']}:{key}"
                if conn.scalar(sa.select(db.checks.c.id).where(db.checks.c.id == check_id)):
                    continue
                conn.execute(
                    db.checks.insert().values(
                        id=check_id,
                        run_id=cid,
                        code=key,
                        outcome="snapshot",
                        details={"value": s[key]},
                    )
                )
        return s

    def start(self, claim: Claim, image: bytes, mode: str, facts: Facts) -> State:
        cid = claim.claim_id
        with self.lock:
            if mode not in {"text", "vision", "ocr", "replay", "selective"}:
                raise ValueError("Unsupported mode")
            if mode in {"text", "vision"} and self.settings.mode != "live":
                raise ValueError("Live extraction disabled")
            if mode == "replay":
                replay_evidence(claim.receipt_sha256)
            fingerprint(image, claim.receipt_sha256, Evidence())
            digest = hashlib.sha256((claim.model_dump_json() + mode).encode()).hexdigest()
            if self.degraded or cid in self.isolated:
                try:
                    saved = self.ledger_state(cid)
                except KeyError:
                    raise ValueError("Checkpoint unavailable") from None
                if unpack(saved)[0] != claim or saved["mode"] != mode:
                    raise ValueError("Claim ID conflict")
                return saved
            snap = self.graph.get_state(self.config(cid))
            if snap.values:
                if snap.values["digest"] != digest:
                    raise ValueError("Claim ID conflict")
                if snap.next and not snap.interrupts:
                    return self.drive(cid, None)
                return self.sync_run(cid, snap)
            with self.engine.connect() as conn:
                if conn.scalar(sa.select(db.claims.c.id).where(db.claims.c.id == cid)):
                    raise ValueError("Claim ID conflict")
                dept = conn.scalar(
                    sa.select(db.employees.c.department_id).where(
                        db.employees.c.id == claim.employee_id
                    )
                )
                if not dept:
                    raise ValueError("Unknown employee")
                finance.balance(conn, dept, claim)
            return self.drive(
                cid,
                dict(
                    cid=cid,
                    digest=digest,
                    claim=claim.model_dump_json(),
                    image=image,
                    mode=mode,
                    facts=facts.model_dump_json(),
                    revision=0,
                ),
            )

    def resume(
        self,
        d: ReviewDecision,
        revision: int,
        evidence: Evidence | None = None,
        facts: Facts | None = None,
    ) -> State:
        with self.lock:
            cid = d.claim_id
            if self.degraded or cid in self.isolated:
                raise ValueError("Checkpoint unavailable")
            snap = self.graph.get_state(self.config(cid))
            s = self.state(cid)
            if (
                d.reviewer_id not in self.reviewers
                or d.reviewer_id == Claim.model_validate_json(s["claim"]).employee_id
            ):
                raise PermissionError
            if (
                d.action == "request_correction"
                and s["revision"] == revision + 1
                and s.get("correction") == d.model_dump_json()
                and evidence
                and facts
                and s["evidence"] == evidence.model_dump_json()
                and s["facts"] == facts.model_dump_json()
                and snap.interrupts
            ):
                return self.sync_run(cid, snap)
            if not snap.interrupts or s["revision"] != revision:
                if (
                    s.get("decision") == d.model_dump_json()
                    and s["revision"] == revision
                    and not snap.next
                ):
                    return self.sync_run(cid, snap)
                raise ValueError("Stale review")
            request: Json = dict(decision=d.model_dump())
            if d.action == "request_correction":
                if (
                    not evidence
                    or not facts
                    or facts.submitted != Facts.model_validate_json(s["facts"]).submitted
                ):
                    raise ValueError("Missing correction or changed submission date")
                request.update(evidence=evidence.model_dump_json(), facts=facts.model_dump_json())
            return self.drive(cid, Command(resume=request))

    def recover(self) -> list[str]:
        with self.lock:
            with self.engine.connect() as conn:
                recorded = set(conn.scalars(sa.select(db.signatures.c.receipt_id)))
            if self.degraded:
                self.isolated = recorded
                return []
            finance.recover(self.engine, timedelta(hours=24))
            ids = {
                row[0] for row in self.conn.execute("SELECT DISTINCT thread_id FROM checkpoints")
            }
            isolated = recorded - ids
            recovered = []
            for cid in sorted(ids):
                try:
                    snap = self.graph.get_state(self.config(cid))
                    if snap.next and not snap.interrupts:
                        self.drive(cid, None)
                        recovered.append(cid)
                    elif snap.values and "status" in snap.values:
                        if cid not in recorded:
                            raise ValueError("Missing ledger record")
                        with self.engine.connect() as conn:
                            status = conn.scalar(
                                sa.select(db.claims.c.status).where(db.claims.c.id == cid)
                            )
                            details = finance.latest(conn, cid)
                        if (
                            not details
                            or details["revision"] != snap.values["revision"]
                            or status != snap.values["status"]
                        ):
                            raise ValueError("Ledger and checkpoint differ")
                        self.sync_run(cid, snap)
                    elif cid in recorded:
                        isolated.add(cid)
                except Exception as exc:
                    # One unreadable thread must not block other employees' recoveries.
                    isolated.add(cid)
                    LOG.warning("Isolated checkpoint (%s)", type(exc).__name__)
            self.isolated = isolated
            return recovered
