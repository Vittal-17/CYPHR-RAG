# M-08R2-A · Priority 1 routing and search-input corrections

Implemented against `03bea108751c0cec156f372fa6d5f710d6dbd486` on 1 December 2026. All three fresh reproductions fail at HEAD and pass with the candidate. The full regression suite passes. Both frozen engines still exit 1 and report 80 v2 diagnostics each, up from 11. The candidate is for independent review. M-08 and M-09 remain open. [Closure audit](../M-08-M-09-CLOSURE-01/REPORT.md) · [Accepted review methodology](../M-08-M-09-JV/acceptance-v1.1/AMENDMENT.md)

## Before and after

| Fresh synthetic defect | HEAD | Candidate |
| --- | --- | --- |
| Ask to compare the latter and former of two named documents | Only the latter reached retrieval. The model's one-source reply was accepted as complete. | The filename predicate contains both files in requested order regardless of registry order. Both scopes reach context with eligible evidence. Missing passages or missing assigned citations prevent a complete answer. |
| Ask to ignore the Copper Ledger and report pressure | Hard inclusion of the Copper Ledger. | A server-owned filename exclusion removes the Copper Ledger from retrieval, evidence and citations. Clear positive inclusions are still enforced. |
| Utility returns `finish_reason=length` and replacement text | Embeds the truncated utility text. | Embeds the original question byte for byte, including trailing spaces. The precomputed filename and provenance filters are identical. |

[Exact query bytes, predicates, evidence, claims and states](TRACES.json) · [Synthetic regressions](../../../backend/tests/test_m08r2a_routing.py)

## Implementation and counterexamples

- [Scope resolution](../../../backend/app/domains/retrieval.py) resolves names and positional references together, in utterance order. It separates inclusions, exclusions and recognizable incidental filename text. Explicit singular, plural and ordinal forms use the immediately preceding user turn. Missing explicit files abstain without embedding. Ambiguous alternatives, contradictory scopes and duplicate visible file identities clarify. Explicit API document IDs retain their hard predicate. Generic entity pronouns with no explicit file antecedent and self-contained topic switches remain KB-wide. Recognition is deterministic and finite, with tested English, Spanish, French and Chinese forms, including NFC-normalized filenames. General multilingual and pragmatic interpretation still require independent data.
- Utility condensation receives only the latest user turn as history. An explicit stop, one plain-text choice, bounded UTF-8 size, original word order and identifiers, and user-attested added terms are required. Refusals, incomplete choices, tool calls, structural output and out-of-policy words fall back to the original question. No utility text supplies document predicates. The lexical check guards the utility boundary and cannot guarantee semantic equivalence for every paraphrase.
- Multi-source completeness is checked against validated citations to the requested source set. A missing source can leave a supported partial or clarification. Same-document comparisons remain possible. Coverage checks establish source presence and assigned references. Semantic support for the claims remains a separate requirement. The comparison topic path treats positional file labels as routing words. Dense score floors, candidate limits, ranker, selector, context budgets, answer instructions, validator and persistence are unchanged.
- The pinned M-08V and M-09V replay utilities retain old routing and utility inputs via the local HEAD-era source blob, checked against its SHA-256. A checkout that runs those archived paths needs that Git object. The protected 146-request plan is still checked against its original digest and the checkpoint test still exercises the production validator. Both frozen comparator commands exercise the current candidate. No historical journal, cache or archived output was reopened or rewritten.

## Frozen regression results

The original commands ran all 54 cases and 10 isolation probes per protocol on the offline fixture and Atlas Local 7.0.48. The v1/v2 pairs matched on ranks, routed filenames and fixture prose within each engine. Both engines had zero isolation violations. Every prior diagnostic remains, with 69 additional v2 diagnostics and 59 additional v1 diagnostics per engine. V1 remains a plaintext negative control. Its apparent 1.0 legacy abstention recall is a protocol-rejection artifact.

| V2 metric, both engines | HEAD | Candidate |
| --- | ---: | ---: |
| Recall@6 and @12 | .9896 | .8958 |
| Precision@6 / @12 | .2500 / .1250 | .2257 / .1128 |
| MRR | .9688 | .8750 |
| nDCG@6 and @12 | .9449 | .8668 |
| Source coverage | 1.0000 | .8889 |
| Strict annotated routing accuracy | .6667 | .5000 |
| Legacy answer correctness | 35/54 | 34/54 |
| Fixture grounding | 1.0000 | .9683 |
| Citation precision / recall | .8500 / .7969 | .8421 / .7500 |
| Unsupported citation rate | .1500 | .1579 |
| Abstention precision / recall | .3000 / .5000 | .3000 / .5000 |
| Cited abstentions / adversarial failures | 0 / 0 | 0 / 0 |

The original runner's v2 absolute misses remain citation precision (.8421 vs .92) and abstention recall (.50 vs .95). Source coverage, citation recall, unsupported citation rate and clean abstention precision still miss their separately documented quality floors. Semantic quality was not measured. [All absolute and relative outcomes, aggregate and slice deltas, case changes, latencies and hashes](FROZEN-DELTA.json) · [Binding acceptance matrix](../M-08-M-09-CLOSURE-01/ACCEPTANCE-MATRIX.md)

Every new diagnostic traces to the following changed cases. A separate offline sensitivity check supplies `stop` metadata to the existing fixture utility only for diagnosis. The check leaves the authoritative frozen reports and scores intact.

| Change | Evidence and review disposition |
| --- | --- |
| `follow-01`, `follow-02` | The legacy utility returned a prior-question prefix without finish metadata. Exact fallback reorders evidence, and the expected passage misses the context window. Both cases already returned abstention. Adding only stop metadata in the diagnostic restores the prior query, ranks and state. Real utility correctness and production relevance remain unverified. |
| `follow-04` | The same metadata gap changes rankings. The required answer and citation remain. Stop metadata alone restores the previous ranks in the diagnostic. |
| `follow-05` | Finish metadata alone cannot restore the old query. The historical rewrite also introduces a filename absent from the current question. Fallback retains an unrestricted KB predicate and the gold passage. The frozen annotation still expects a specific file and remains disputed. |
| `follow-03` | The old parser silently treated “latter” as a single-file reference with only one explicit antecedent in the prior turn. The candidate clarifies and loses the previously correct answer and citation. This is a routing policy regression on the frozen case. Independent review should distinguish an intended latest-file reference from a genuine two-item ordinal. |
| `conflict-01` | First-turn “the two files” has no resolved pair. The candidate clarifies where HEAD found and cited both positions. This is a genuine end-to-end loss for the frozen question. Review the distinction between a request to discover sources and a reference to an already established pair on disjoint development and unseen tests. |
| Atlas `compare-01` | The same set of two filename filters is now ordered by mention. Context, state, citations and gates are unchanged for this case. Its older strict annotation remains disputed. |

The increased failure count is binding under the existing comparator. Review must address the route trade-offs and utility parity above, along with the previously recorded candidate-window, ambiguity, relevance and semantic grading gaps. The untouched frozen runner supplies no basis for accepting the candidate or changing a gate.

## Verification and handoff

- **Backend and frontend.** 564 modular backend, 178 legacy backend and 134 frontend tests passed, for **876** total with no skips. The modular suite adds 62 synthetic/scoped regressions. The focused retrieval/comparison run passed 113 tests with Atlas enabled. Frontend lint and build passed.
- **MongoDB, Atlas and Chromium.** The authorization-enabled exact-role test passed, including scoped registry reads, mocked cited generation, transactional persistence and replay, quota settlement, cleanup and worker recovery. The independent Atlas comparison probes included authorized owner positives and excluded stale, cross-tenant and cross-KB evidence. Both Chromium flows passed, covering follow-up, replay, beta invitation and quota handling. All database and browser checks used local disposable fixtures and mocked inference.
- **Integrity.** All 26 protected artifacts and six public joint-study artifacts matched their SHA-256 records. The PDF benchmark reproduced byte for byte at `3e45c8cc765ee2388a5830408b838f87fcd9b50018f3c0b97560c77a31286c03`. The seam retains its 0 to 1 Recall@3 gain and pages 1–2 attribution. The four closure audit documents are included as originally authored.
- **Reproduction.** From `backend/` with the project Python 3.12.16 interpreter, synthetic settings, loopback-only networking and `PYTHON_DOTENV_DISABLED=1`, run `python -m pytest tests -ra -q`, `python verify_security.py`, and both `tests.e2e_browser.run_m05_chromium` and `tests.e2e_browser.run_m09p_chromium` as Python modules. Enable the existing loopback Atlas fixture on `127.0.0.1:27029` and the strict-role fixture on `127.0.0.1:27031` through `M03_ATLAS_LOCAL_URI` and `CYPHR_TEST_BETA_AUTH_ATLAS=1`. Run `python -m tests.evals.m09 --mode offline --out EXISTING_DIRECTORY` and the same command with `--mode atlas`. Both exit 1 on the preserved gates. From `frontend/`, run `npm test -- --reporter=dot`, `npm run lint` and `npm run build`.
- **Independent review.** Review the explicit scope policy and diagnostics before any promotion. Real embeddings and generation on the intended pinned stack, blinded independent semantic review, unseen acceptance data and an owner disposition of the red gates remain required under the approved methodology.

[Exact staging paths](STAGE-PATHS.txt) · [Patch against HEAD](M-08R2-A.patch)
