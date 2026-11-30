# Acceptance supplement amendment v1.1

On 30 November 2026 the owner approved the **independent review methodology and unseen acceptance-fixture specification** in supplement v1.0. The original supplement remains the dated proposal. This amendment records the approval and makes the review process executable. It leaves all frozen outcomes, thresholds, gate authority, proposed CI changes, and milestone decisions in their original state. M-08 and M-09 remain open. [Original supplement](../ACCEPTANCE-SUPPLEMENT.md)

The approved specification keeps the disjoint development and unseen acceptance sets, all 13 existing category minima, at least 100 unseen questions, at least 20 balanced unanswerable questions, and at least 10 cases each for same-document and cross-document comparison/conflict slices. Independent authors and a custodian must freeze the corpus, labels, permissible interpretations and evidence manifests before evaluation. The 54 exposed joint-study cases support evidence review. A separate set is needed for unseen acceptance. [Fixture specification](../ACCEPTANCE-SUPPLEMENT.md#proposed-independent-acceptance-evidence)

## What this amendment adds

| Deliverable | Scope |
| --- | --- |
| Standalone reviewer bundle | Exact copies of the 106 blinded claim blocks and 108 blinded question outputs, review instructions and a standard-library Python JSONL tool. Reviewers can work locally with a text editor. |
| Separate delayed source bundle | The original 22 authorized source pages, released after both first passes are sealed. No label or linkage data. |
| Separate calibration bundle | 17 newly authored examples and an instructional key, covering claim entailment, citation swaps, contradictions, ambiguity, refusals, and missing or irrelevant details. Practice IDs are outside the valid review ID namespace and the exact-denominator validation. |
| Custodian tooling | Checks the original blinded packet hashes, validates exact ID coverage in all phases, seals raw ratings and sign-off text, computes agreement, preregistered third-review assignments and adjudicated counts, and can produce run/category breakdowns after eligible unblinding. |
| Assignment and custody plan | Defines roles and handoffs. The owner still needs to assign people. There are no reviewer identities, signatures or human grades in these deliverables. |

Tooling choices added here include a fixed hash-ordered 10% minimum audit per agreement axis with upward rounding, evaluation of end-to-end question correctness and state after the staged source pass, and fixed-seed case-cluster intervals for complete unblinded results. V1.0's 80% raw agreement and .67 AC1 minima apply on each of the three mandatory axes. The semantic quality thresholds and original regression gates remain binding under their existing authority. [Custodian workflow](CUSTODY.md) · [Reviewer quickstart](QUICKSTART.md)

## Verification and remaining decisions

All 26 protected hashes, the six finalized JV outputs, the finalized journal and source fingerprints, and all 146 cached-vector records were verified locally. The old supplement and 87-path export are preserved. The offline frozen comparator was rerun and again exited 1 with 127 v1 diagnostics, 11 v2 failures and zero isolation violations. The archived Atlas Local outcomes remain identical to the prior record. The 736 full tests and Atlas/Chromium runs are prior evidence. This delivery ran 14 focused workflow tests with synthetic data only, including schema and tamper rejection, missing/duplicate IDs, fixed agreement calculations, evidence-bound adjudication, unresolved counts, and calibration exclusion. [Verification manifest](VERIFICATION.json)

Owner actions remain:

1. Appoint a custodian, two qualified independent reviewers, and a third blinded reviewer/adjudicator. Confirm independence, language coverage, completed calibration, and disclosure of prior exposure. Assign offline identities and obtain actual sign-offs.
2. Give reviewers only their allowed local bundles in the documented order. Collect separately sealed ratings, resolve atom boundaries and rating disagreements, and review the reliability outcome before unblinding. Keep the historical metrics out of reviewer materials.
3. Commission independent authorship and review of the unseen acceptance fixtures. Freeze them and provide separately approved pinned target-model/embedding, tokenizer, and Atlas evidence. Run the complete paired evaluations through the production boundary and obtain independent semantic evidence.
4. After reviewing the original frozen failures and independent results, decide each disputed wording/routing rubric disposition and any future CI authority change explicitly. Candidate-window loss, ambiguity handling, unnecessary partial answers and irrelevant citations remain in scope. Hold both milestones open until all remaining requirements are met.

The [combined v1.1 patch](../M-08-M-09-ACCEPTANCE-v1.1.patch) is against `47ca1d6`. It includes the new local workflow and calibration assets and excludes private custody material, archives and patch exports.
