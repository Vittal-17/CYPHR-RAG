# Focused M-08 and M-09 closure remediation

**2 December 2026 · Local CachyOS · Candidate over `03bea108751c0cec156f372fa6d5f710d6dbd486`.** Both frozen engines now keep the drill follow-up inside the explicitly selected document and rank its passage first. The literal extractor still abstains. The evidence-first comparison falls from **53 to 45 v2 diagnostics** on each engine. All eight removed keys are routing or reciprocal-rank checks. The two absolute quality misses remain. M-08 and M-09 remain open. [Binding acceptance matrix](../ACCEPTANCE-MATRIX.md) · [Exact results and source hashes](VERIFICATION.json)

## Application corrections

| Reproduced behavior | Verified correction |
| --- | --- |
| A dependent question immediately after `Switch to <file>` or `Use only <file>` could search the whole KB. A mismatching API target could answer from a different file. | An adjacent short possessive detail or simple singular-pronoun question retains a single explicit file selection. The prior command may stand alone or be followed in that turn by one bounded question about the selected source. Current source names and exclusions, explicit scope expansion, exact identifiers, independent topics and interposed user turns keep their existing routing. A conflicting API target receives no answer from the other file. Unavailable or duplicate selections stop before search. A stale publication attempt supplies no context. |
| Unquoted `Use only <registered filename>` could report the known file unavailable or read a different file whose literal name included the operator. | The filename starts after the explicit `use only` command. A quoted filename beginning with `Only` remains addressable. An unregistered full name stays unavailable even when its suffix matches an eligible filename. |
| An explicitly scoped continuation still sent the older user topic to evidence-first generation, sometimes alongside eligible evidence from a different file. | For the proven continuation, generation receives the latest substantive user turn and authorized passages. Original question bytes, literal qualifications and explicit assistant-reference handling remain intact. The fixture and archived replays verify dispatch and validation behavior. |

The patch touches two runtime files and their two existing test modules. Carryover is limited to the immediately preceding user turn, at most 250 bytes, and a current question of at most 512 bytes with a short dependent phrase. The incumbent selector, score floor, publication headroom, generation instructions and validators stay in place. Auto-Review and hybrid selection remain deferred. The existing tenant, KB, embedding and publication checks govern every search. The named pair in `compare-01` remains the comparison scope. Its frozen label still expects an unrestricted route. [Incremental patch](INCREMENTAL.patch) · [Disputed transcripts](../current-candidate/DISPUTED-CASES.json) · [Selector evidence](../../M-08R2-A/retrieval-selection/REPORT.md)

The `follow-05` transcript establishes a single recent topic: the user switches from the kelp cabinet to the station operations PDF and asks about its platform, then asks about its drill. Both engines replayed the same exact question and embedding, adding the already authorized filename predicate. The drill page moved from rank 2 to 1 and the secondary station page from rank 4 to 2. In `follow-03`, the prior turn names one relay in one PDF, and “latter” has no clear ordered pair. Keep clarification for that positional wording. Existing ordered-pair controls still resolve both positions. `follow-04` retains the primary fuel page at rank 1. The secondary craft-identification page remains an independent relevance decision. [Routing decisions and stage evidence](VERIFICATION.json) · [Current-candidate record](../current-candidate/REVIEW.md)

## Abstention, omitted citations and model evidence

| Failure mechanism | Frozen result and archived comparison |
| --- | --- |
| **Missing requested evidence, false answer** | `none-01` copies docking-fee grouping for an interest-rate question. `none-02` copies the named person's approval duties for a birth-date question. `none-04` copies a relay endpoint for another controller. The exact sentences each meet the extractor's two-token overlap rule. Both historical JV repeats abstained on all three. Three of six frozen unanswerables abstain cleanly. |
| **Evidence present, false refusal** | Six answerable cases abstain. `fact-04/06` and `num-03` have only one literal content token in the relevant sentence. `follow-01/02` have zero and `follow-05` has one. The fixture extracts from the current question without interpreting the user history. Both JV repeats answered all six with their required pages. V2 records zero protocol and provider rejections. |
| **Evidence present, incomplete or nonresponsive answer** | `compare-01` and `cite-04` lose the correct statement on an overlap tie. In `cite-01` the two-sentence window is used up on the same subquestion. In `cite-02` filename words lift the irrelevant location statement above the opening date. All four omitted pages were packed. Both JV repeats cite the requested pages. `cite-04` uses a partial source title in the original citation instruction and needs semantic source compliance. |
| **Clarification and actual context gaps** | `ambiguous-03` packs both conflicting muster pages. The fixture abstains and the archived replies give both attributed points as a partial answer. The expected state and evidence for clarification need independent review. The two omitted pages outside context are `signal1` in the server-clarified `follow-03` and `station2` for the 38-knot position in `conflict-02`. Archived JV packs both conflict positions. Whether “west” and “western” identify the same gangway is a separate ruling. |

In total, **12 of 14 omitted gold pages reached context**. The omissions comprise six answerable fixture refusals, two pages from the ambiguity case, four selection errors, one server clarification and one missing conflict passage. Some historical M-07 citation credit attached to abstaining or incomplete prose. Fresh paired controls reproduced wrong-property and wrong-entity extraction with valid exact spans and a paraphrase refusal with evidence held constant. Span containment and valid references leave semantic entailment, relevance and completeness for independent review. [Per-case overlap, omissions and replay](VERIFICATION.json) · [Historical JV study](../../M-08-M-09-JV/REPORT.md)

Offline replay matched **108** recorded JV responses, states and citation snapshots under their original response contract. The sealed M-09R2-B snapshot reproduced all **32** archived trial records. Candidate replay matched **14** structured results and repeated the two previously demonstrated synthesis recoveries. These replays reuse saved responses and establish no new target-model results. [Archived evidence-first study and offline recovery](../../M-09R2-B/closure/REPORT.md)

## Verification

| Measure | Prior candidate | Focused candidate, both engines |
| --- | ---: | ---: |
| Recall@6 and @12 | .9583 | .9583 |
| MRR | .9375 | .9479 |
| nDCG@6 and @12 | .9293 | .9369 |
| Labelled multi-document coverage | 1.00 | 1.00 |
| Strict routing accuracy | .50 | .6667 |
| V2 frozen diagnostic keys | 53 | 45 |
| V1 negative-control diagnostic keys | 176 | 168 |
| V2 clean abstention recall and precision | 3/6 and 3/10 | 3/6 and 3/10 |
| V2 citation precision and recall | 50/59 and 50/64 | 50/59 and 50/64 |
| V2 non-gold citations | 9/59 | 9/59 |

Each engine and protocol covered **54 cases and 10 probes**, including authorized positive controls, with **zero isolation violations**. Both frozen commands exited 1. The 45 remaining v2 keys comprise all 31 prior dev keys and 14 held-out keys. The held-out keys include eight from the secondary passage in `follow-04` and six from citation and answer behavior. The v2 report still misses the **.95** abstention-recall and **.92** citation-precision runner floors. The frozen comparator, scoring, dataset and gate inventory were preserved. All **26 protected hashes** and **38 review and custody file digests** matched. [Exact diagnostic keys, metrics and receipts](VERIFICATION.json) · [Prior diagnostic causes](../current-candidate/V2-DIAGNOSTICS.json)

The focused suite passed **455 tests** with the same 17-module selection, including loopback Atlas and strict beta roles. The historical input-fingerprint test was run separately against the source sealed for its original study, where both archived harness tests passed. A current-checkout invocation rejects that old manifest as expected because the candidate source and prepared question history have changed. The original packets and manifest retain their bytes. Hosted calls, staging, commits, pushes and deployment were zero. [Source and patch verification](VERIFICATION.json)

## Remaining acceptance blockers

- **M-08.** Resolve the 45 red original v2 comparisons under the binding gate authority. Independently grade the unresolved positional state, full named scope, secondary fuel context and contested wording. Retain the incumbent pending an owner disposition on hybrid delivery and paired target-stack evidence on paraphrase admission, source coverage and the missing conflict position. Verify managed Atlas provenance, publication visibility, indexed excluded twins and registry races.
- **M-09.** Pin the target embedding, condensation and generation stack and tokenizer. Use the ≥100 sealed unseen questions and two complete target repeats. Independently score answerability, false refusals, unsupported assertions, required conditions, requested parts and each claim's assigned passages. The 17 calibration cases, two blinded reviewers and third adjudicator remain required, with the matrix's agreement and quality floors. Qualify partial versus clarify behavior on the disputed transcripts before any additional application change. Hosted behavior on the narrowed follow-up and across the intended model catalog remains unverified.
- **Integration and release.** Verify exact model context fit with role and envelope overhead plus output reserve. Collect final full backend, legacy, frontend, browser and container results, managed Atlas and final privacy and injection evidence, plus migration and rollback, persistence, lease and cancellation coverage. Owner sign-off follows independent review and both binding milestones remain open. [Acceptance matrix](../ACCEPTANCE-MATRIX.md) · [Independent review and custody](../current-candidate/REVIEW.md)

The review copy can be returned to the prior cumulative candidate by reversing the four-path patch. The prior rollback chain and all historical gate records remain available. Stop for independent review. [Prior integrity receipt and patch chain](../current-candidate/INTEGRITY.json)
