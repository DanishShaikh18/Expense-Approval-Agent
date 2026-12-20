# Policy retrieval benchmark

**Use BGE for employee questions and keep BM25 available for literal lookups.** Apply all relevant financial rules directly, even if search fails. An empty list of rule findings does not authorize payment.

## Results

Each method ranked the same 31 sections of the fictional US reimbursement policy v2 for the same [70 questions](policy_queries.tsv). See [per-query rankings and measurements](reports/phase9/retrieval.json).

| Metric | SQLite FTS5 BM25 | BGE-small-en-v1.5 |
|---|---:|---:|
| Recall@1 | 55.71% | 81.43% |
| Recall@3 | 60.71% | 92.14% |
| Mean reciprocal rank | 0.6310 | 0.9107 |
| Median lookup | 0.085 ms | 13.8595 ms |
| Literal Recall@3 (31 questions) | 100% | 100% |
| Paraphrase Recall@3 (31 questions) | 19.35% | 83.87% |
| Multiple rules Recall@3 (8 questions) | 68.75% | 93.75% |

Recall is the fraction of labeled clauses found in the first K, averaged across questions. A two-clause question contributes at most 0.5 to Recall@1. MRR uses the first relevant rank across the returned list, or zero for no relevant hit. Latency includes query processing and ranking, excluding model startup, indexing and answer generation. Timings are single CPU runs on this laptop.

BM25 uses Porter stemming, English stopword removal and OR matching. BGE uses the model's English retrieval prefix, uncased WordPiece, normalized CLS vectors and exact cosine search over a 31 by 384 matrix. Both index the same heading and rendered clause. A policy fingerprint and model revision identify the index. Windows blocked FAISS and the compiled tokenizer, so the implementation uses NumPy and a small English WordPiece implementation. This tokenizer has no general multilingual parity guarantee.

## Errors and limits

BGE missed the family-expense rule for a spouse joining a trip. It missed the gratuity rule for leaving a waiter a quarter of the bill. It found the personal-email restriction but missed the IT approval requirement on a two-clause question. A retrieved passage may be irrelevant even when it looks related.

Questions and labels were authored for this synthetic policy. There is no independent employee query log, blinded relevance review or broad out-of-domain evaluation. These scores measure retrieval only. They do not establish answer accuracy, policy compliance, or reliability on a larger corpus.

## Citation checks

Live local ChatOllama tests using cloud-base selected MEALS-01 for the same lunch question on June 30 and July 1, 2026. The returned citations changed from us-v1.json#MEALS-01 (USD 60) to us-v2.json#MEALS-01 (USD 75). A weather question returned no clause. These three smoke tests are separate from the retrieval benchmark. The model can select only retrieved IDs. The application renders the clause text and citation from the source.
