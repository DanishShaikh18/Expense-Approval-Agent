# Recovery and workload results

## If a checkpoint is unavailable

1. Check GET /health for degraded status. A manager can POST /recover to retry independent threads and identify isolated IDs. A failed thread does not stop the others. A damaged checkpoint database puts the whole workflow in read-only mode.
2. Open the claim to inspect its committed status, evidence, original image and audit trail. The API marks ledger-only snapshots read_only. Decisions, changes and grants are blocked. A matching submission retry returns the snapshot. A conflicting retry fails. Pending work with no committed ledger evidence cannot be reconstructed.
3. Stop the single worker before touching files. Preserve the original directory, including SQLite sidecars. Use a separate directory to check a trusted consistent backup of both databases against the latest ledger, audit events, holds and transaction links. Never roll back newer financial decisions or copy an old checkpoint over live data.
4. Restore only a reconciled pair, restart and check health, affected IDs and balances. Without a consistent backup, retain read-only access and reconcile manually. There is no automatic reconstruction of graph execution from financial records.

## Privacy and operating limits

Use only synthetic data and bind to loopback. The API rechecks manager roles and provisioned credentials on requests. Demoted managers immediately lose access. Restart to load new tokens or roles. Keep the local data directory private. POSIX key files are created with owner-only permissions. Windows uses the parent directory ACL. Receipts, audit events and checkpoints are sensitive and the SQLite files are unencrypted.

Responses use no-store and no-referrer. POST bodies are bounded at 13,400,000 bytes for submissions and 256,000 bytes for other routes, including chunked requests. Receipt validation separately caps decoded images at 10 MB and 16 million pixels. Use --no-access-log to avoid logging claim IDs in request paths. No distributed rate limiter, SSO or multi-worker coordination is provided.

## Workload results

Run `python -m evaluations.workload` after OCR setup. Each burst uses FastAPI TestClient, synthetic data, native OCR in the recorded run, fresh SQLite stores and one worker. Timing excludes image generation and database seeding. Percentiles use nearest rank. [Raw results](../evaluations/workload.json).

| Clients | Unique IDs | Retries | Requests/s | P50 ms | P95 ms | P99 ms |
|---:|---:|---:|---:|---:|---:|---:|
| 1 | 1 | 0 | 4.82 | 207 | 207 | 207 |
| 10 | 10 | 0 | 5.87 | 866 | 1696 | 1696 |
| 25 | 25 | 0 | 6.03 | 2180 | 3959 | 4135 |
| 50 | 32 | 18 | 8.64 | 4274 | 5507 | 5757 |

The 50-client burst settled 14 unique purchases. Retry responses matched the stored decisions. No open holds remained. In a separate race two transport purchases competed for USD 40 and only one settled. The graph serializes mutations, including OCR, so latency increases with queue length. Retries avoid repeated inference. These short mixed bursts do not estimate sustained production capacity or LLM throughput.
