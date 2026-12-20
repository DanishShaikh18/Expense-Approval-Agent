# How a claim becomes a ledger entry

[Run the demo](../README.md) · [Measured results](../evaluations/phase9.md) · [Demo walkthrough](demo.md)

## System boundaries

```mermaid
flowchart LR
  UI["React + TypeScript<br/>6 views"] -->|"Same origin + bearer key"| API["FastAPI<br/>identity and scope"]
  API --> G["LangGraph<br/>one thread per claim"]
  G <--> CP[("workflow.sqlite<br/>private checkpoints")]
  G --> OCR["Tesseract + OpenCV<br/>header and line parser"]
  G --> LC["LangChain ChatOllama<br/>optional text or vision"]
  OCR -->|"Selective mode · damaged ID only"| LC
  LC -. "Unverified suggestion" .-> UI
  LC --> L["Local Ollama"]
  G --> F["Financial service<br/>recheck under write lock"]
  P["Versioned policy JSON"] --> F
  F <--> DB[("expenses.sqlite<br/>ledger, evidence and audit")]
  API --> Q["Policy search<br/>BM25 or BGE cosine"]
  P --> Q
  Q -. optional clause selection .-> LC
  API -->|"Manager evidence snapshot"| A["ADK in-memory agent<br/>Read-only investigation tools"]
  Q -->|"Scoped retrieval and source citations"| A
  API --> R["Recorded evaluations"]
```

The [API](../backend/api.py) derives the employee from a local secret. Employees see their own claims. Managers can inspect other claims but cannot decide their own. Manager permissions are revalidated per request. New grants require a restart. Local keys and files live under the same operating-system account, so this demonstrates authorization logic without isolating users on a shared workstation.

The [extraction chain](../backend/ai/extraction.py) receives OCR text or pixels without the requested amount, category, employee note or answer key. Live modes also parse printed line amounts from OCR. A disagreement on the total clears the model amount. Replay matches an image hash against previously recorded OCR headers. It skips inference and does not recreate line items.

## State transitions

```mermaid
flowchart TD
  S["Validate identity, image, budget bucket<br/>and idempotency key"] --> E["Extract independent evidence"]
  E --> M["Look up transaction and authorization for live OCR"]
  M --> P["Policy preflight"]
  M --> R["Duplicate and anomaly preflight"]
  M --> B["Balance preflight"]
  P --> J["Join"]
  R --> J
  B --> J
  J --> T["BEGIN IMMEDIATE<br/>reconcile, recheck, persist evidence"]
  T -->|"Complete trusted facts and no flags"| H["Reserve once · processing"]
  H --> F["Release hold and settle atomically"]
  T -->|"Missing facts, findings or correction"| I{"Durable interrupt"}
  I -->|"Clarification message"| I
  I -->|"Correct evidence + facts<br/>increment revision"| P
  I -->|"Same correction"| R
  I -->|"Same correction"| B
  I -->|"Finance records exception for current revision"| I
  I -->|"Independent decision + reason"| D["Validate revision, roles, findings, grant and budget"]
  D -->|"Blocked"| I
  D -->|"Allowed"| F
  F --> X["Approved or rejected<br/>append audit event"]
```

The three correction arrows describe one fan-out. A clarification appends a message while the graph stays paused. A correction cannot change the submitted claim or submission date. Employee requests supply no trusted policy checks. Live OCR can obtain trusted facts from the [synthetic enterprise feed](../evaluations/automation.md). Assessment repeats the lookup under the ledger write lock. Approval rechecks the record fingerprint and inserts a unique claim-to-transaction link atomically. The other modes still require independent verification.

## Crash and retry sequence

```mermaid
sequenceDiagram
  participant U as Client
  participant G as Graph
  participant C as Checkpoints
  participant L as Ledger
  U->>G: Claim ID, image, request
  G->>C: Save thread and digest
  G->>L: Commit assessment and audit
  Note over G,L: Failure can occur after commit but before checkpoint
  G->>C: Read pending thread on restart
  G->>L: Retry with same claim and revision
  L-->>G: Return recorded assessment if digest matches
  G->>C: Persist interrupt or settlement
  G->>L: Update run and check summaries
  U->>G: Explicit review with expected revision
  G->>L: Recheck and commit once
```

The two SQLite files have no shared transaction. The [workflow](../backend/workflow.py) can repeat a node. The [ledger](../backend/finance.py) compares payload digests, uses unique keys and commits related financial changes together. Reusing a claim ID with different content fails. Settlement rechecks funds even after a reviewer approves. Recovery returns abandoned processing holds older than 24 hours to review and repairs missing read models. Missing or damaged checkpoints fall back to read-only committed records. Execution still requires a reconciled checkpoint. See the [recovery procedure and measured workloads](release.md).

## Tradeoffs worth inspecting

- **Concurrency.** Independent preflight branches overlap. Graph mutations use a process-local lock, so long extraction can delay unrelated submissions. SQLite serializes writes. Use one worker. A multi-worker version needs database-enforced ownership, job leases and coordinated checkpoint recovery.
- **Search.** The active policy has 31 clauses. Exact cosine over normalized 384-dimensional vectors keeps ranking inspectable. Search supports explanations. Financial evaluation reads every applicable rule regardless of retrieval rank.
- **Trace privacy.** The inspector shows node timings, attempts, revisions and codes. Images, checkpoints and review details are sensitive. The audit history is application-managed and lacks tamper-proof storage. Synthetic data only.
- **Risk signals.** Similarity and median-based spending checks suggest investigation. They cannot establish intent. The signature scan grows with receipt history. Use the [matching report](../evaluations/phase6.md) to review thresholds and blind spots.
- **Assistant scope.** The [ADK custom agent](../backend/investigator.py) runs one focused inquiry or assembles an investigation brief. It selects related-claim comparisons when signals contain links and uses date-scoped policy citations. The manager role is rechecked for each investigation. Sessions are ephemeral and budget simulations cannot reserve money. See [evaluation and limitations](../evaluations/intelligence.md).
