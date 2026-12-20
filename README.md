# Expense Intelligence

A local expense review system that compares what an employee claims with what a receipt shows. Submit a USD 350 claim against a USD 333.49 receipt and the reviewer sees the **USD 16.51 discrepancy**, original image, policy citations and budget before deciding.

[Architecture](docs/architecture.md) · [Benchmark report](evaluations/phase9.md) · [Demo walkthrough](docs/demo.md)

![Investigating a USD 350 claim against the printed USD 333.49 receipt](docs/discrepancy.png)

[Spending overview](docs/overview.png) · [Workflow inspector](docs/trace.png) · [AI evaluation](docs/metrics.png)

## Investigate a claim

In the dashboard choose **Selective OCR + local vision** to request a second read of a damaged receipt ID. With live mode enabled, only corroborated ID suggestions are shown to the reviewer. The original evidence stays unchanged. A missing or disputed total goes to review without a model call.

As a manager, open **Investigation**, select **Investigate this claim** and click **Ask assistant**. Inspect the amount comparison, linked claims, policy sources, budget projection and reviewer restrictions. Use **Which policy applies?** for a question scoped to the claim date and category.

The [document and investigation report](evaluations/intelligence.md) covers 16 development images, eight separate holdout images and 70 policy questions. Hybrid search reached 87.14% mean Recall@3 versus 62.86% for scoped keyword search. Both methods had the claim category available.

## What the evaluation changed

OCR is the default. On the same 32 synthetic images, a vision model recovered two receipt numbers OCR missed, but also supplied amounts on both receipts with cropped totals. The workflow preserves the employee's request separately, compares model evidence with OCR and sends unresolved conflicts to review.

| Measured on synthetic data | Result |
|---|---|
| All five receipt header fields correct | OCR **30/32** · OCR + text model 25/32 · vision 21/32 |
| Median extraction time | 225.5 ms · 2,369.5 ms · 1,927 ms respectively |
| Exact line-item matches from OCR | 73/82 reference items · 0.936 F1 |
| Recall@3 across 70 policy questions | BM25 60.71% · BGE-small **92.14%** |
| Live OCR API with synthetic enterprise records | **14/32 automatically approved** vs 0/32 without records |
| Required-review cases incorrectly approved | 0/17 in both runs |
| Earlier Phase 9 API baseline, 36 live OCR submissions | 36 paused for independent review |
| Same inputs with simulated verified business facts | 6 eligible approved · 30 requiring review paused |

The [paired API benchmark](evaluations/automation.md) cleared 14 of 15 eligible purchases. One blurred receipt needed review. Its 32 scenarios are separate from the [Phase 9 recovery study](evaluations/phase9.md) and extraction benchmark.

## How it works

```mermaid
flowchart LR
  UI["React + TypeScript"] --> API["FastAPI"]
  API --> G["LangGraph + SQLite checkpoints"]
  G --> E["OCR / local model / replay"]
  E --> M["Match OCR to posted transaction and business authorization"]
  M --> C["Parallel policy, risk and budget checks"]
  C --> L["Transactional assessment"]
  L -->|"Review required"| H["Human interrupt"]
  H -->|"Correct evidence"| C
  H -->|"Explicit decision"| F["Recheck and settle"]
  L -->|"Trusted, clear, reserved"| F
  API --> A["Read-only ADK tools"]
```

- **Evidence.** OpenCV preprocessing and Tesseract read receipts. Optional LangChain and Ollama adapters return structured headers. A replay fixture provides a repeatable demo without inference.
- **Policy and money.** Versioned Python rules apply independently of retrieval. The ledger uses integer minor units, currency-specific monthly budgets, transactional rechecks, idempotent writes and expiring reservations.
- **Review.** Reviewers inspect discrepancies, ask for clarification, correct evidence and explicitly decide. A correction reruns checks. A read-only Google ADK agent combines scoped evidence and cited policy in a reviewer brief.
- **Observability.** The six views cover overview, submission, investigation, review queue, workflow inspector and AI evaluation. The evaluation view separates recorded benchmarks from current outcomes.

See [system boundaries, graph routes and recovery sequence](docs/architecture.md) and [independent approval and Finance exceptions](docs/review-controls.md).

## Run locally

[Ubuntu setup, checkpoint recovery and workload results](docs/release.md) · [Windows and Linux CI](.github/workflows/verify.yml)

Tested on Windows with PowerShell, Python 3.13.17 with pip, Node 26.13.1, npm 11.20.0 and Chrome. Use the repository root throughout. Initial setup downloads dependencies and verified model assets. No paid API key, Google account or hosted service is required.

### 1. Install and try an isolated approval

```powershell
python -m pip install --target .tools uv==0.14.0
$uv = ".\.tools\bin\uv.exe"
$env:UV_PROJECT_ENVIRONMENT = ".tools/py313"
& $uv sync --locked --extra assistant --python (Get-Command python.exe).Source --system-certs
$py = ".\.tools\py313\Scripts\python.exe"
& $py -m evaluations.workflow
```

The smoke test uses temporary data and recorded OCR. It submits a receipt, reopens the application, verifies synthetic facts and approves once. The final output should show `approved`. The assistant extra enables Google ADK locally. Omit it for a minimal runtime without the assistant panel. Use the full install for development checks.

### 2. Create the demonstration ledger and build the UI

```powershell
& $py -m alembic upgrade head
& $py -m pipelines.generation.history --seed 42 --as-of 2026-12-01
& $py -m alembic check
& $py -m pipelines.generation.enterprise --as-of 2026-12-18
& $py -m pipelines.setup_ocr
npm.cmd --prefix pipelines/tesseract ci --ignore-scripts
& $py -m pipelines.policies
& $py -m backend.api
npm.cmd --prefix frontend ci
npm.cmd --prefix frontend run build
```

Live OCR prefers native Tesseract. If Windows blocks the Python extension, the pipeline automatically runs the local Tesseract.js WebAssembly build through Node.js. Both use the same English weights. The fallback sends PNG bytes through a local pipe, starts one process per image and times out after 30 seconds. It needs no network access after setup. Its startup cost and recognition results may differ from the native benchmark.

The seed creates 50 employees, 520 budget buckets and 2,581 historical claims. Historical rows support reporting and risk checks. Only submissions through the workflow have inspectable receipts and traces. The setup verifies English OCR weights and the BGE-small ONNX files before indexing both policy versions.

### 3. Start FastAPI

```powershell
& .\.tools\py313\Scripts\python.exe -m uvicorn backend.api:create_app --factory --host 127.0.0.1 --port 8000 --workers 1 --no-access-log
```

Open [the dashboard](http://127.0.0.1:8000/app/) or [interactive API docs](http://127.0.0.1:8000/docs). Paste only the relevant token value from the local `data/api-keys.json` file. Keys are kept in tab memory. Reloading signs you out. Use the dashboard refresh button to fetch changes.

1. **EMP002, employee.** Upload [R019-clean.png](data/fixtures/ocr/R019-clean.png), choose live OCR, airfare, USD 350 and 8 April 2026. Enter a fictional business purpose. The printed total is USD 333.49.
2. **EMP001, manager.** In another tab open Review queue. Compare the extracted amounts, findings, policy and budget. Request clarification, then reply in the employee tab. A historical date may trigger a deadline finding.
3. **Manager.** Inspect the trace and reject the mismatch with a reason. The submitted amount is immutable. For an approval demo use the isolated smoke test or browser tests, which avoid prior duplicate submissions.

Replay uses recorded headers for exact image hashes and the recorded transaction date as the synthetic submission date. Live OCR uses the current submission date. For optional text and vision inference, see [local model setup](docs/local-models.md) and set `$env:EXPENSE_MODE="live"` before starting FastAPI. The text model alias `cloud-base` is a local GGUF import specific to the benchmark machine.

### Try automatic approval

On a fresh demo ledger, use EMP002 and upload `data/enterprise/2026-12-18/R800.png` in live OCR mode. Choose transport, USD 34.64, 18 December 2026 and enter "Client site transfer". EMP001 can inspect the matched transaction and route document in Investigation. A second submission of the same purchase should go to review.

The live server uses the current date. The example requires a submission within 30 days after purchase. Run `python -m evaluations.automation` for a repeatable fixed-date demonstration in isolated ledgers. Keep demo dates within the seeded budgets and policy periods.

## Reproduce the results

### Regression checks

Use the same environment after the full setup. Chrome tests use an isolated temporary ledger and ephemeral loopback port. An existing FastAPI process is unnecessary.

```powershell
$py = ".\.tools\py313\Scripts\python.exe"
& $py -m pytest -q -W error
& $py -m mypy
& $py -m ruff check backend pipelines migrations evaluations tests
& $py -m ruff format --check backend pipelines migrations evaluations tests
npm.cmd --prefix frontend test
```

### Benchmarks

Re-score the bundled header predictions first. For live OCR and decision checks, regenerate the synthetic images. Windows fonts reproduce the original layouts. Linux can use DejaVu, which may change OCR results.

```powershell
& $py -m evaluations.replay evaluations/reports/phase9
$env:OMP_THREAD_LIMIT = "1"
& $py -m pipelines.generation.receipts
& $py -m evaluations.ocr
& $py -m evaluations.duplicates
& $py -m evaluations.retrieval
& $py -m evaluations.end_to_end --recorded
```

The last command uses bundled predictions for the header comparison only. It performs live OCR for both decision routes and checks citation fidelity. It verifies paired image hashes. Different font versions can change rendered files. For a fully live comparison, run [all three extractors](docs/local-models.md) on the newly generated images, then run `& $py -m evaluations.end_to_end` without the flag.

The new decision report goes to `data/end-to-end.json`. Retrieval and duplicate commands refresh their individual JSON files in `evaluations/reports/`. The dashboard reads the published [Phase 9 snapshots](evaluations/reports/phase9) and [decision report](evaluations/reports/end-to-end.json). Local reruns leave these snapshots unchanged.

## Scope and limits

- Use synthetic examples only. Local credentials share a machine. Receipts and checkpoints are stored locally without application-level encryption. Audit records are not tamper-proof.
- Run one API worker. The graph uses a process-local lock. Keep the ledger and checkpoint files together. Restarting recovers interrupted work and preserves pending decisions. A manager can also call `POST /recover`.
- The seeded ledger uses USD and covers December 2025 through December 2026 budget periods. Missing budget configuration blocks submission. The fictional policies end after December 2026. Receipt templates, merchants and query labels are synthetic.
- The ADK assistant uses deterministic function tools. Similarity flags are investigation leads. No real fraud rate, deployment, customer benefit or production throughput has been measured.

[Financial controls](evaluations/phase6.md) · [Policy retrieval](evaluations/phase5.md) · [Historical Gemini prototype](legacy/README.md)
