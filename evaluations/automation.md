# Live OCR and automatic approval

The employee API approved 14 of 32 synthetic submissions with enterprise records. It approved none of the same 32 without them. This measures a deliberately constructed mix of clean purchases, degraded receipts and cases that require review.

| Outcome | Receipt only | With enterprise records |
| --- | ---: | ---: |
| Automatic approvals | 0/32 | 14/32 (43.75%) |
| Sent to review | 32/32 | 18/32 |
| Eligible purchases approved | 0/15 | 14/15 (93.33%) |
| Required-review purchases approved | 0/17 | 0/17 |
| Precision among approvals | Undefined | 14/14 |

## Reproduction

After the [local setup](../README.md), run `python -m evaluations.automation` in the project environment. It writes [case-level results](automation.json). Each arm uses a separate temporary SQLite ledger, identical seeded history and a fixed server date of 18 December 2026. The benchmark uses FastAPI TestClient, bearer authentication, real PNG bytes, OpenCV, Tesseract, LangGraph and the settlement transaction. No reviewer calls, fixture lookups, model answers or policy facts are passed in the submission. The published run used the local Tesseract.js fallback.

The generator creates the transaction and approval records upstream of image rendering. They share a synthetic purchase with each corresponding image. The matcher cannot see scenario labels, source IDs or expected actions. It requires an employee, date and receipt number to identify exactly one candidate, then verifies normalized merchant, amount, currency, posting state, authorization owner and category. The receipt must independently support the claim, including itemization and arithmetic. Missing attestations stay unknown. The ledger rechecks the record fingerprint and consumes the transaction once in the same write as approval. A reversal during automatic processing releases the hold and sends the claim to review.

## Errors and limitations

- Eight clean purchases and six of seven degraded purchases cleared automatically. R824 was an eligible blurred transport receipt. OCR could not substantiate it, so the system requested review even though the transaction existed.
- The 17 negatives include pending, company-paid and reversed purchases, denied or absent approvals, ambiguity, a one-cent mismatch, a cropped total, a limit breach, personal use, missing verification, merchant/category/currency conflicts, an unmatched purchase, split spending and a duplicate. Several signals can fire on one case.
- Eligibility describes the underlying purchase. Holding an unreadable eligible receipt reduces recall and is the intended safety behavior. Zero observed false approvals in 17 negative cases provides limited evidence about rare mistakes.
- These are simulated upstream records, with explicit trusted attestations and receipt numbers available for matching. Real feeds may lack these identifiers or contain delayed postings. The layouts share the project's existing renderer. This experiment cannot estimate real-world automation, fraud rates, throughput or savings. Replay and optional model-assisted modes do not receive automatic clearance from this feed.
