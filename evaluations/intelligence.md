# Document and investigation evaluation

## What changed the design

The first vision experiment supplied a receipt ID for all four documents where the ID had been deliberately removed. One prediction was the printed date and another resembled the amount. The final router requires an OCR identifier fragment before calling the model and checks the proposed ID against that fragment. It accepts differences in case and hyphenation. A reviewer still has to verify the suggestion against the original.

## Receipt challenge

[Source documents and labels](../pipelines/generation/challenge.py) are independently authored with Pillow and Windows fonts. They share neither the enterprise renderer nor the old merchant catalog. The first four families cover rail, retail, cafe and parking. Each has a complete, missing-ID, truncated and conflicting-total version. We used these 16 examples during development. The later eight kiosk and service documents use a second drawing function, with original, reduced-size, cropped and conflicting-total variants. We froze parser changes before running those eight.

| Metric | Earlier parser | Revised parser |
|---|---:|---:|
| Five fields exact on development images | 1/16 | 8/16 |
| Correct printed amount on unambiguous examples | 0/8 | 8/8 |
| Amount incorrectly supplied on absent or conflicting totals | 4/8 | 0/8 |

The five fields are merchant, receipt ID, transaction date, currency and integer total. A correct null counts when a field is intentionally absent or ambiguous. All eight development header misses were on the wide rail and retail forms, where OCR corrupted the identifier or date near a horizontal rule. Header scoring excludes suggestions. This test does not score line-item recognition.

On the [separate holdout](holdout.json) both native Tesseract and Tesseract.js matched all five fields on 8/8 images, including four expected abstentions. The layouts are synthetic and use the same language, fonts environment and currency conventions. No customer receipts or independent human labels were evaluated.

## Local model routing

| Native OCR plus Qwen3-VL 2B | First experiment | Final router |
|---|---:|---:|
| Documents sent to vision | 6/16 | 2/16 |
| Correct recovered ID suggestions | 2 | 2 |
| Invented IDs on missing-ID documents | 4/4 | 0/4 |

The [initial run](documents-initial.json) includes the original parser predictions. The [final run](documents.json) used three inference attempts for two images, including a retry. Both suggestions were correct on this small development set. We did not measure reviewer time savings. The two runs used local Ollama and native Tesseract.

In selective mode the model sees only the receipt image. It cannot supply a missing total or clear a hold. Missing dates, absent identifiers without a usable fragment, disputed amounts and uncertain evidence stay with the reviewer. Model outages, disagreement or failed corroboration leave OCR evidence intact. Suggestions appear separately to managers on the original revision. Traces include the route and attempt count without suggestion text. Complete OCR can still qualify for the enterprise workflow. A repeat of the [paired benchmark](automation.json) reproduced 14/32 approvals with enterprise data and 0/32 without, with all 17 negatives held in each arm.

## Claim-scoped retrieval and ADK

The review assistant uses the claim date and category. It combines BM25 ranks with BGE cosine scores and renders exact text and source IDs from the applicable policy. Semantic candidates must score at least 0.55 and be within 0.045 of the best global match. These are development heuristics. The lexical contribution is weighted 0.25 in reciprocal rank fusion with offset 10. Without an index, the assistant uses scoped keyword retrieval. The general policy search endpoint is separate.

| Method | Mean Recall@3 | Relevant citations / returned | Abstentions |
|---|---:|---:|---:|
| Scoped keyword | 62.86% | 50/114 (43.86%) | 10/70 |
| Scoped hybrid | 87.14% | 67/87 (77.01%) | 1/70 |

[Query-level results](claim-retrieval.json) use 70 existing labeled questions on us-v2. We derive the synthetic claim category from the reference rules and use airfare for global questions. This gives both methods category information. Recall averages the fraction of each question's reference rules returned. Every citation and quote was checked against its source. Twenty hybrid results were real clauses outside the reference set. Source fidelity does not establish answer relevance. These results cannot be compared directly to the earlier unrestricted retrieval experiment.

**Investigate this claim** runs an ephemeral, deterministic ADK workflow. It compares receipt and request, explains signals, optionally compares up to ten linked claims, cites policy, projects budget impact and identifies reviewer restrictions. Active policy findings are included directly in the brief, separate from free-question retrieval scores. The API returns tool names and citations. No tool can change a claim or reserve funds. The workflow does not need a generative model for policy answers.

## Reproduce locally

Use the [project setup](../README.md) with the assistant extra. For live vision follow [local model setup](../docs/local-models.md) and enable live mode. Without it the router reports disabled inference. The development benchmark prints JSON to standard output. The other commands regenerate their report files.

```powershell
& $py -m evaluations.documents
& $py -m evaluations.holdout
& $py -m evaluations.claim_retrieval
```
