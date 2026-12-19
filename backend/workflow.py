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

from backend import finance
from backend.ai.extraction import Extractor, reconcile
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
    attempts: int
    traces: Annotated[list[Json], operator.add]


def traced(name: str, node: Callable[[State], Json]) -> Callable[[State], Json]:
    def run(state: State) -> Json:
        started = datetime.now(UTC).isoformat()
        start = time.perf_counter()
        try:
            update = node(state)
        except Exception as exc:
            LOG.warning(json.dumps(dict(run=state["cid"], node=name, error=type(exc).__name__)))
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
        if "evidence" in update:
            metric["mode"] = state["mode"]
            metric["source"] = update["source"]
            metric["flags"] = json.loads(update["evidence"])["quality_flags"]
        if "status" in update:
            metric["status"] = update["status"]
        LOG.info(json.dumps(metric))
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
        except (OSError, RuntimeError, ValueError):
            evidence = Evidence(quality_flags=("EXTRACTION_FAILED",))
    source = mode
    if mode in ("text", "vision"):
        model_name = settings.model if mode == "text" else settings.vision_model
        source = f"{mode}:{model_name}"
    return dict(evidence=evidence.model_dump_json(), source=source, attempts=attempts)


class Workflow:
    def __init__(self, engine: sa.Engine, settings: Settings, reviewers: frozenset[str]):
        self.engine = engine
        self.settings = settings
        self.reviewers = reviewers
        self.policies = load()
        self.lock = RLock()
        self.conn = sqlite3.connect(settings.data_dir / "workflow.sqlite", check_same_thread=False)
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
                correction=correction,
                revision=s["revision"],
                authorized=self.reviewers,
            )
            return dict(result=result.model_dump(mode="json"), status=result.status, blocked=False)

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
                finance.settle(self.engine, s["cid"], outcome, d, authorized=self.reviewers)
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

    def state(self, cid: str) -> State:
        snapshot = self.graph.get_state(self.config(cid))
        if not snapshot.values:
            raise KeyError(cid)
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
            if mode not in {"text", "vision", "ocr", "replay"}:
                raise ValueError("Unsupported mode")
            if mode in {"text", "vision"} and self.settings.mode != "live":
                raise ValueError("Live extraction disabled")
            if mode == "replay":
                replay_evidence(claim.receipt_sha256)
            fingerprint(image, claim.receipt_sha256, Evidence())
            digest = hashlib.sha256((claim.model_dump_json() + mode).encode()).hexdigest()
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
            finance.recover(self.engine, timedelta(hours=24))
            ids = [
                row[0] for row in self.conn.execute("SELECT DISTINCT thread_id FROM checkpoints")
            ]
            recovered = []
            for cid in ids:
                snap = self.graph.get_state(self.config(cid))
                if snap.next and not snap.interrupts:
                    self.drive(cid, None)
                    recovered.append(cid)
                elif snap.values and "status" in snap.values:
                    self.sync_run(cid, snap)
            return recovered
