# Financial controls and duplicate detection

## Receipt matching

The [evaluation](duplicates.py) compares each transformed image and intentional copy to all 80 original images. The matcher uses processed Tesseract transcripts from Phase 3 and the actual file bytes. Source IDs supply evaluation labels only. Exact SHA-256 identifies an identical file. Other matches require review. Reused numbers at similar merchants, fuzzy merchant matches with identical date and amount, or visually similar images with corroborating dates or amounts are candidates.

| Query split | Positive pairs detected | Negative pairs correctly excluded | Exact copies |
|---|---:|---:|---:|
| Development | 70/70 | 5,530/5,530 | 6 |
| Held out | 18/18 | 1,422/1,422 | 2 |

[Recorded counts](reports/phase9/duplicates.json) cover 7,040 pairs, not 7,040 independent expenses. The reference library necessarily contains the original for each transformed query. These examples have distinctive generated transaction numbers. Lookalike purchases from a recurring merchant, missing identifiers and adversarial edits need separate real-world evaluation. Scores measure reuse detection, not fraudulent intent. An exact copy does not establish intent either.

## Risk rules

- Compare claim, evidence and available line arithmetic in integer minor units. Preserve the requested amount. Missing or conflicting evidence blocks a hold. The policy engine supplies separate findings. Header extraction alone cannot establish itemization or prohibited purchases.
- Normalize merchant names with Unicode normalization, case folding and removal of punctuation. A similarity ratio of 0.86 is the fuzzy threshold. The visual signature is a 256-bit difference hash with a maximum distance of eight bits. The matching service scans non-rejected signature records across employees. Imported history without images contributes only to financial checks.
- For the same department, currency and category, use approved transactions over the previous 90 days, excluding the claim date. Prefer five or more employee records. Otherwise require 15 department records. With fewer records skip the amount signal and retain the remaining checks. Flag amounts above both three times the median and the median plus six median absolute deviations. The multiplicative floor handles zero dispersion.
- Flag the sixth non-rejected claim in an employee category and currency over seven calendar days. Flag individually acceptable same-day claims from the same employee and merchant that together exceed the applicable category limit. These are review heuristics. Multiple legitimate meals or purchases may trigger them. No fraud-rate or anomaly accuracy claim is supported by these tests.

## Transactions and recovery

Use the project's SQLite engine. BEGIN IMMEDIATE serializes each read-check-write sequence. Receipt decoding and hashing happen before the write lock. A claim ID identifies one request. Replaying the same payload returns its original assessment and current status. Changing the payload requires a different ID. Identical files submitted under other IDs produce explicit duplicate signals.

Only clean claims hold budget. Remaining funds equal the monthly cap less approved amounts and unreleased holds. Confirmation releases the hold and rechecks capacity before posting the approval in the same transaction. Any error rolls back the entire change including audit writes. Missing budgets and unknown employees fail before insertion. Rejection frees capacity.

An explicit recovery call releases processing holds older than a caller-selected timeout and routes them to review. It never silently retries or approves. Review decisions require a trusted reviewer allowlist and justification. Self-review is prohibited. Review can clear statistical suspicions or a budget shortage after capacity returns. Exact copies and unresolved evidence or policy findings require resolution before approval. Authentication, corrections and scheduled recovery invocation remain workflow concerns.

## Verification

Six concurrency tests passed on each of five runs against temporary file-backed SQLite databases. Eight independent engines competing for four holds spent exactly the configured capacity after settlement. Other tests cover identical idempotency keys, competing decisions, retries, simultaneous copies and stale holds. Injected audit failures verify rollback during submission and settlement.

SQLite serializes writers and matching currently scans candidate metadata. This demonstrates local correctness under contention, not multi-host throughput. Original receipt bytes are stored in the local SQLite file. Keep it private and use synthetic data for demos.
