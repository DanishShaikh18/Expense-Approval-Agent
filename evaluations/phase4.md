# Comparing local receipt extraction

## Decision

Use preprocessed OCR and deterministic parsing first for these layouts. Vision is
a candidate for checking unclear receipt numbers. Route disagreements to review.
The text model offered no advantage on totals or dates. Both models supplied
amounts on cropped images. The separate reconciliation helper removes a model
amount when the OCR parser cannot corroborate it. This guard is tested separately
and is excluded from the scores. Agreement alone cannot authorize payment.

| Metric | OCR | OCR + cloud-base | Qwen3-VL Instruct |
|---|---:|---:|---:|
| Merchant | 32/32 | 32/32 | 32/32 |
| Date | 32/32 | 27/32 | 22/32 |
| Receipt number | 30/32 | 31/32 | 32/32 |
| Currency | 30/30 | 30/30 | 30/30 |
| Visible total | 30/30 | 30/30 | 30/30 |
| Correctly withheld cropped total | 2/2 | 1/2 | 0/2 |
| First call (ms) | 228 | 11,414 | 8,164 |
| Median (ms) | 217.5 | 2,353.5 | 1,826.5 |
| P95 (ms) | 272 | 2,449 | 1,973 |
| Ollama reported VRAM (GB) | — | 3.00 | 2.00 |

All 96 scored calls completed without retries. VRAM values are model residency
snapshots after the first call, not peak memory. The vision model returned GBP
23.68 on R016-crop and USD 383.55 on R059-crop despite neither total being visible.

## Method

The three pipelines receive the same 32 held-out synthetic PNGs from 16 transactions, each clean and transformed. Eight exact duplicates in the full corpus were excluded. Two images lack a printed total. Scores count exact matches on five fields. Currency means the code on the total line. Missing visible fields and failed calls count as misses. A failed call does not count as correctly abstaining. No employee amount, notes, filename or labels enter the model prompt.

1. Tesseract 5.5.4 after Phase 3 preprocessing, followed by the existing parser.
2. The same preprocessing and OCR followed by LangChain ChatOllama with a local Qwen3.5 4B Q4_K_M import called cloud-base.
3. Direct PNG input through ChatOllama to Qwen3-VL 2B Instruct.

Ollama 0.40.18 ran on Windows with an RTX 3050 laptop GPU and 6 GiB VRAM. Models ran sequentially with temperature zero, seed 42, a 4,096-token context and JSON schema output. The text limit was 160 generated tokens and vision used 256. One additional attempt is allowed for malformed output or transient transport errors. Inputs and raw predictions are separate from the optional evidence reconciliation guard.

Timing starts after opening the image and includes preprocessing or image encoding, inference, parsing and retries. It excludes interpreter startup, the initial engine setup, disk I/O and scoring. The first call can include model loading. P95 uses nearest rank. These are single passes on a shared laptop, not controlled throughput measurements.

## Failure analysis

- On R059-crop the OCR transcript ends with a subtotal of 383.55 and tax of 31.64. The text model supplied 415.19 even though the total was missing. Correct arithmetic cannot establish what was printed.
- The text model reversed month and day on both versions of R019 and R063. On R021-low_res it changed the identifier to 857-168-21. The expected value was 857168-21.
- The original qwen3-vl:2b tag used a thinking renderer. It returned no parseable JSON on the first two inputs at both 160 and 1,024 tokens. Those aborted trials are separate from the Instruct comparison. The variant change makes this an exploratory comparison. Reserve new receipts for an independent test.

## Reproduction

Use the [setup instructions](../README.md) for live runs. To re-score the saved synthetic predictions without Ollama, run `python -m evaluations.replay evaluations/reports/phase4` in the project environment. Replay verifies paired filenames, image hashes recorded in the manifest and run files, and recomputed summaries. The saved JSON files include individual predictions, timings, errors and model digests.

Templates and merchant names overlap across development and held-out splits. The comparison covers receipt headers only. It does not measure line-item extraction, policy compliance, fraud detection or performance on real receipts.
