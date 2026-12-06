# Next agent mission

## Objective

Close the open M-08 retrieval and scope gates, then M-09 citation and answer-quality gates, using the accepted incumbent checkpoint and preserved frozen evidence. Do not promote candidate behavior until every applicable binding gate and independent-review requirement has passed.

## Safe startup

1. Read HANDOVER.md, this directory, the closure report/matrix, the original v1 acceptance record, and the v1.1 amendment.
2. Record the branch, code checkpoint, and complete git status before editing. Preserve all owner work.
3. Use an isolated worktree from an explicitly selected base. The dirty lifecycle imports candidate answer code without a verified default-off flag; do not treat it as incumbent.
4. Verify protected manifests and identify source hashes before touching frozen files.
5. Use qualified Python 3.12.16 and synthetic data for offline work. Keep evaluations local and offline; no hosted calls are authorized by this handover.

## Work sequence

1. Reproduce the frozen offline comparator and write down the exact expected failures.
2. Triage the specific routing/ranking and evidence-sufficiency cases without changing expected labels or frozen scorer behavior.
3. Inspect candidate patch dependencies. All four direct patches fail against HEAD; rebuild the intended base only from a documented, reviewed dependency chain.
4. Make one narrow candidate change at a time, with a rollback path and focused regression tests.
5. Replay exact frozen cases, positive and negative isolation probes, answer-state checks, citation checks, and browser/persistence paths affected by the change.
6. Compare candidate versus incumbent using unchanged evidence and report stage-specific candidate/context/answer/citation outcomes and exact denominators.
7. Continue owner-approved unseen fixture custody and blinded independent review under v1.1. Do not view or print held slots.
8. Repeat qualified Atlas Local runs only when the authorized local fixture and environment are available. Keep offline and Atlas results separate.
9. Obtain written owner disposition for every open case and any versioned change to gate authority. Close M-08 before M-09; do not enter M-10 before both are accepted.

## Required outputs

- A reviewed patch with precise file scope and a documented rollback.
- Reproducible offline and Atlas receipts with immutable hashes and full metric denominators.
- Evidence that tenant, KB, document, publication, and READY filters remain enforced before and after ranking.
- Independent unseen semantic grades and adjudication meeting the approved agreement requirements.
- A case-by-case acceptance matrix preserving historical results and clearly separating new evidence.
- Explicit owner sign-off for M-08, followed by M-09.

Do not infer acceptance from unit tests, component controls, a better subscore, an archive verifier, or a provider alias.
