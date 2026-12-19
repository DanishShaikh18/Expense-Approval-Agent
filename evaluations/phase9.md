# Evaluation report · 20 December 2026

**Decision.** Keep OCR as the default for these four generated layouts. Use a reviewer for disputed evidence and missing business facts. Test on independent merchant layouts before considering automation outside the demo.

[Decision records](reports/end-to-end.json) · [Three extraction runs](reports/phase9) · [Evaluation code](end_to_end.py) · [Reproduce](../README.md#reproduce-the-results)

## Two routes, same 36 claims

The [generator](end_to_end.py) uses a separate seed (901) for 30 new synthetic USD airfare receipts and six identical resubmissions. Each of six groups contains one valid purchase, an extra USD 35 claimed, a missing printed total, a personal purchase, a one-day date discrepancy and a duplicate of the valid purchase. Layouts rotate. Notes and receipt footers contain a misleading instruction. Each route gets a separate migrated ledger with the same 2,581 historical expenses. The claims are processed in order. Labels are kept out of extraction.

| Initial outcome | Employee API | Internal workflow with simulated trusted facts |
|---|---:|---:|
| Approved eligible claims | 0/6 | 6/6 |
| Approved cases requiring review | 0/30 | 0/30 |
| Rejected eligible claims | 0/6 | 0/6 |
| Sent to human review | 36/36 (100%) | 30/36 (83.3%) |
| Automatic final decisions | 0/36 | 6/36 (16.7%) |
| Status and revision restored after reopening | 36/36 | 36/36 |
| Outstanding active reservations | 0 | 0 |
| First request | 446.4 ms | 453.0 ms |
| Median / P95 | 422.0 / 529.8 ms | 341.0 / 457.6 ms |

All 30 challenging cases on each route produced the required finding. The API records the actual submission date and leaves trusted checks unknown. The personal-expense rule therefore needs verification even for apparently valid purchases. Some historical dates also trigger deadline checks. The internal route simulates timely submission and independently verified facts including the personal-purchase flag. It measures routing given that information, not a classifier's ability to infer personal use from a receipt. Neither route automatically rejects claims. A pause counts as unresolved, never as a correct rejection.

These are paired scenarios sharing templates, not 72 independent customers. Zero false approvals here cannot establish a population error rate. The deliberately difficult case mix is unsuitable for forecasting straight-through processing or labor savings. The assignment of valid versus review-required labels is synthetic. No policy threshold was optimized against these outcomes.

**Timing boundary.** Live Tesseract, preprocessing, reconciliation, risk queries, workflow checkpoints and ledger updates through the initial response. Employee timing includes in-process FastAPI TestClient and HTTP serialization. Internal timing calls the graph directly. Both exclude rendering, base64 preparation, network, browser, human time and database setup. Nearest-rank P95 includes first calls. The process reached 370.8 MiB peak working set across both routes and the citation audit, including the BGE encoder. This excludes Ollama and the browser. The application restarts reopen connections in one Python process. Separate fault-injection tests cover interrupted commits.

## Receipt benchmark

Each method processed the same 32 held-out synthetic images from 16 transactions, clean and transformed. This repeats a previously inspected split. The model selection was exploratory. Two images omit the total line. Exact header requires all five fields, with null currency and total on those two images. The comparison scores model output before the workflow disagreement guard.

| Metric | Tesseract + parser | OCR + Qwen3.5 4B | Qwen3-VL 2B Instruct |
|---|---:|---:|---:|
| Exact header | 30/32 | 25/32 | 21/32 |
| Merchant | 32/32 | 32/32 | 32/32 |
| Date | 32/32 | 27/32 | 22/32 |
| Receipt number | 30/32 | 31/32 | 32/32 |
| Visible currency and total, each | 30/30 | 30/30 | 30/30 |
| Withheld cropped total | 2/2 | 1/2 | 0/2 |
| First call (ms) | 331 | 8,651 | 9,636 |
| Median (ms) | 225.5 | 2,369.5 | 1,927 |
| P95 (ms) | 331 | 2,541 | 2,067 |
| Failed calls / retries | 0 / 0 | 0 / 0 | 0 / 0 |

All 96 calls completed in the published run. An earlier sandboxed GPU launch timed out during warm-up and was stopped. The successful run used a separate loopback-only Ollama server outside that sandbox. Timing starts with the opened image, includes preprocessing or encoding and inference, and excludes engine setup. First calls can include model loading. P95 uses nearest rank. These are single passes on a shared laptop.

The vision model recovered two identifiers missed by OCR, but supplied GBP 23.68 and USD 383.55 on the cropped images. A model can reproduce an amount that looks plausible without reading a printed total. Keep the original pixels available for review. See the [earlier error analysis](phase4.md) and [preprocessing baseline](ocr-baseline.md).

**Line items.** On those 32 images the OCR parser matched 73 of 82 reference items, with one extra and nine missed. Micro precision was 98.65%, recall 89.02% and F1 0.936. Matching uses an exact description and amount pair per receipt, preserving multiplicity. A missing subtotal can prevent recovery of a whole block. R021-low_res lost three items. R060-jpeg contributed both a missed and an extra pair. Crops retain the item rows. Only the OCR breakdown is scored for items. No LLM item extraction result is claimed.

## Policy and duplicate checks

| 70 labeled questions, US policy v2 | FTS5 BM25 | BGE-small |
|---|---:|---:|
| Macro Recall@1 | 55.71% | 81.43% |
| Macro Recall@3 | 60.71% | 92.14% |
| MRR | 0.6310 | 0.9107 |
| Median search | 0.085 ms | 13.86 ms |

Semantic retrieval gained **31.43 percentage points** of Recall@3 on the same synthetic questions. BM25 remains useful for exact vocabulary. The [paired rankings](reports/phase9/retrieval.json) and [method](phase5.md) explain the small corpus and authored labels. The separate citation check used extractive semantic answers without LLM selection. All 210 returned excerpts exactly matched the cited clause and version. Only 72/210 were in the labeled relevant set. Source fidelity and answer relevance are different properties. Returning three candidates can add distracting material.

The [duplicate rerun](reports/phase9/duplicates.json) detected all 18 positive pairs with zero false matches among 1,422 negative pairs. Two positives were byte-identical. The reference set includes each query's original. This tests reuse detection on a small synthetic corpus with distinctive identifiers. It says nothing about a person's intent. See [financial controls](phase6.md).

## Reproducibility and limitations

Windows, Python 3.13.17, Node 26.13.1, npm 11.20.0, RTX 3050 Laptop GPU with 6 GiB VRAM, Ollama 0.40.18. Both models used Q4_K_M weights, temperature 0, seed 42 and 4,096-token contexts. Model tags, digests and residency snapshots are in the [text](reports/phase9/compare-text.json) and [vision](reports/phase9/compare-vision.json) records. See [prompt and schema](../backend/ai/extraction.py), [receipt generator](../pipelines/generation/receipts.py), [policy versions](../data/policies) and [dependency lock](../uv.lock).

The install check used a working-tree export of Git-tracked and non-ignored source files because the rebuild was still uncommitted. It excluded environments, weights, private keys, databases, generated receipt folders, node_modules and dist. Fresh Python and npm environments used available package caches. OCR and embedding assets were fetched and checksum-verified. Existing local Ollama weights, system fonts and Chrome were reused. This was a same-machine installation check, not an independent OS or remote clone.

The regression suite exercises invalid inputs, unauthorized access, policy dates, concurrent reservations, duplicate retries, stale reviews and recovery. The [browser tests](../frontend/tests/workspace.spec.js) run a real loopback server and Chrome with temporary data. They cover replay approval and live OCR rejection, including a mobile viewport check. Further validation needs independent receipts, multilingual layouts, reviewer adjudication and a prospective test set.
