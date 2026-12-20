# Independent approval and Finance exceptions

Run `python -m backend.api` with the project environment active and restart the server. Provisioning adds missing local demo keys while preserving existing ones. Use separate tabs to simulate different reviewers. Anyone with access to the keys file can impersonate these actors. Production use would require independently authenticated identities.

## Walk through a handoff

1. As EMP002 submit R019-clean.png in replay mode for airfare on 8 April 2026 at USD 333.49. Use a fresh demo ledger to avoid duplicate detection.
2. As EMP001 inspect the receipt, verify the required facts and simulate a documented cabin upgrade. Save the assessment. To exercise the editor restriction, include a supported receipt correction in a test case and inspect the before and after values. The original claim amount stays fixed.
3. As EMP031 in Finance, inspect every exception, enter a case reference and justification, then authorize the current revision. The reference is recorded locally without external validation. The claim remains in review.
4. As EMP011 inspect the history and make the final decision with a reason. Approval checks funds inside the ledger transaction. Authorization alone neither reserves nor spends money.

## Decision rules

| Finding | Required action |
| --- | --- |
| Missing verification or count | Supply the missing facts and reassess. |
| Receipt conflict, unsupported currency, future expense, missing policy, confirmed duplicate or procurement requirement | Resolve the cause or reject. Finance cannot override it. |
| Excluded cost | Reject when the original amount includes the exclusion. Partial payment is unsupported. |
| Established limit breach, late filing or eligible policy deviation | Obtain Finance authorization for all current exception codes. |
| Suspected duplicate, anomalous spending, unusual frequency or possible split | Investigate and document a manager decision. |
| Budget shortfall | Approval requires sufficient funds at settlement. |

Initial answers to previously unanswered boolean checks are attestations. Changing, deleting or re-entering an answer is material. Changes to evidence, including quality flags, or to attendee and night counts are also material. The server reconstructs every revision from saved evidence and audit events. Reverting an edit or saving an unchanged revision cannot restore the editor's eligibility.

The submitter and all material editors are barred from authorizing exceptions and approving the claim. The current Finance authorizer cannot approve it either. If the only Finance manager owns or materially edits the claim, the demo has no eligible authorizer. A different eligible Finance manager would be needed.

Read `controls` from `GET /claims/{cid}/context`. Send `revision`, `codes`, `reference` and `justification` to `POST /claims/{cid}/exceptions`. The audit event binds the grant to the assessment digest, revision and complete code set. A new assessment requires fresh authorization even if the codes stay the same. Older pending findings without a resolution need reassessment. Incomplete revision history blocks approval.

If the native OCR extension cannot load, live extraction uses the local Tesseract.js runtime. Missing weights, a timeout or unavailable runtimes send the claim to review with an extraction failure. Never use the submitted amount as a substitute for unreadable evidence.
