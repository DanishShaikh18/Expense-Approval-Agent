# Five-minute demo

Complete the [README setup](../README.md). Use synthetic data. Keep the employee and manager keys private and outside the screen share. Open two browser tabs and sign in separately as EMP002 and EMP001. The app holds the key in memory. Use its refresh button to re-query claims. Reloading the page requires signing in again.

| Time | Show | Explain |
|---|---|---|
| 0:00–0:40 | Manager overview and AI evaluation | The ledger starts with 2,581 generated expenses. Benchmarks are saved runs. Workflow outcomes come from the current ledger. |
| 0:40–1:30 | Employee submits [R019-clean.png](../data/fixtures/ocr/R019-clean.png) using live OCR, airfare, USD 350, 8 April 2026 and a fictional client visit | The employee asks for USD 350. The printed receipt total is USD 333.49. The USD 16.51 difference must survive extraction. |
| 1:30–2:30 | Manager refreshes, opens Review queue and selects the new ID | Compare the image, requested amount, extracted rows and findings. Historical dates may also flag late submission. Ask the ADK assistant which policy applies. Show the source link. |
| 2:30–3:20 | Workflow inspector and clarification | Point to the parallel checks, assessment and human interrupt. Request a corrected claim. Show the employee's reply. A message alone cannot remove a blocker. |
| 3:20–4:10 | Reject with a reason and reopen history | Explain why editing the receipt to match the employee request would be wrong. The original request remains immutable. |
| 4:10–5:00 | AI evaluation and benchmark report | Contrast exact headers with visible-total accuracy. Explain the difference between the API and simulated trusted checks. |

For a repeatable approval path, run the following from the repository root after setup. The temporary ledger avoids duplicate flags from earlier demos.

```powershell
& .\.tools\py313\Scripts\python.exe -m evaluations.workflow
```

Explain that this **replays** a saved header, reopens the app, verifies fictional facts as a manager, reruns checks and approves once. The browser tests cover the interactive path. To show recovery evidence without modifying the live ledger, run:

```powershell
& .\.tools\py313\Scripts\python.exe -m pytest tests/test_workflow.py -q -k "restart or interrupted_commit or crash_after_manual_commit"
```

If Ollama is unavailable, the live OCR demo still works. If OCR assets are missing, select Replay and disclose the recorded input. Do not describe the replay as live inference.
