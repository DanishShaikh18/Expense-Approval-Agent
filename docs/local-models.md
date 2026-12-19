# Local models and optional benchmarks

Start with the [project setup](../README.md). Run commands from the repository root.

## Compare local receipt extraction

Generate receipts and set up OCR first. For the LLM runs, start Ollama in a separate
PowerShell window. This installation needs the full executable path to locate its runner.

```powershell
$env:OLLAMA_HOST = "127.0.0.1:11583"
$env:OLLAMA_NO_CLOUD = "1"
& "$HOME\AppData\Local\Programs\Ollama\ollama.exe" serve
```

In the original terminal run the following. The recorded text model is a local
Qwen3.5 4B GGUF import named `cloud-base`. Its name is specific to this machine.
On another machine set `EXPENSE_MODEL` to an installed local text model that
supports JSON schema output. A different model changes the benchmark.

```powershell
$env:OLLAMA_HOST = "127.0.0.1:11583"
$ollama = "$HOME\AppData\Local\Programs\Ollama\ollama.exe"
& $ollama pull qwen3-vl:2b-instruct
& $py -m evaluations.compare ocr
$env:EXPENSE_MODE = "live"
& $py -m evaluations.compare text
& $ollama stop cloud-base
& $py -m evaluations.compare vision
& $ollama stop qwen3-vl:2b-instruct
$env:EXPENSE_MODE = "replay"
```

The first pull downloads about 1.9 GB. Subsequent inference works offline.
Each command writes a separate `data/receipts-v1/compare-*.json` with predictions,
errors and timing. Check that each run has all 32 records before comparing.
Use Ctrl+C in the server terminal when finished.

## Policy rules and local retrieval

After applying the database migration, run the following commands in the
quickstart environment. Initial indexing downloads the official BGE-small English
ONNX model and vocabulary. Both are checksum verified and cached locally.

```powershell
& $py -m pipelines.policies
& $py -m evaluations.retrieval
& $py -m backend.ai.policy_search --date 2026-07-01 "How much can each diner spend at lunch?"
```

Add `--keyword` for local BM25 with no embedding model. By default the CLI lists
candidate excerpts. Add `--llm` with the local server running and
`EXPENSE_MODE=live` to let ChatOllama select relevant excerpts or abstain.
The [benchmark](../evaluations/phase5.md) includes error examples.

The fictional [US policies](../data/policies) apply by expense date. Version 1 covers
January 2025 through June 2026. Version 2 covers July through December 2026.
The inclusive meal cap rose from USD 60 to USD 75 per attendee. Hotel caps
apply per night. Other caps apply per transaction. Higher amounts require review.
Foreign currencies require documented conversion. Never edit an ingested version
in place. Publish a non-overlapping, dated JSON version and rebuild the index.

The [policy engine](../backend/domain/policy.py) consumes trusted checks independently
of retrieval. Missing facts require review. Exclusions identify non-reimbursable
costs and do not automatically reject a whole mixed receipt. Approval and budget
orchestration remain separate.
