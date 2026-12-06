# M-08 retrieval selection review

**2 December 2026.** The patch corrects identifier misbinding in conversational ranking. Both local engines retained the prior lab and publication-window recoveries. The cached-vector comparison did not establish a net improvement for any alternate selector, so production selection stays in place. M-08 and M-09 remain open. [Incremental patch](M-08-selection.patch) · [Ranks, gate keys and hashes](VERIFICATION.json) · [Binding closure matrix](../../M-08-M-09-CLOSURE-01/ACCEPTANCE-MATRIX.md)

## Identifier binding and utility boundary

The prior recovery appended `QT-419` to the ranking query when the earlier subject was `the QT-419 cartridge holder`. The substring matcher also misbound a longer compound with a curly possessive, `cartridge's holder`, `holder of the cartridge`, a clause with `cartridge` as an object, and a copular question about the holder. All six reproduced through the embedding entry point. The corrected path requires the referenced noun to end the complete ID-bearing subject in the supported origin and location question forms, with at most one preceding modifier. Direct identifier possessives remain unbound. A positive control binds the ID when the demonstrative refers to the **holder** itself. Broader question forms fall back to the existing utility path. That path can carry a validated phrase from the adjacent user turn and rejects an introduced identifier. [Regression tests](../../../../backend/tests/test_m08r2a_r1.py)

The utility test executes the actual request path with role-like quotes and a backslash in the latest user turn. It checks the static system message and exact JSON user payload, accepts an attested expansion, and rejects a completion with forged markup and a phrase supplied only by the assistant. The original question bytes and server-owned document predicates survive the tests. Both engines still pack `lab2` and `lab3` first for `follow-01` and `follow-02`. The saved `cite-03` vector still packs `signal2` sixth, with the same two fixture citations. [Recovery traces](VERIFICATION.json)

## Admission, rank, packing and source coverage

The existing eight development cases ran on the verified Jina cache on offline cosine and Atlas Local. Dense, diversity and the two guarded arms share the bounded eligible pool and packing limits. BM25 and reciprocal-rank fusion use the existing ablations within that dense-eligible pool. A separate original replay covered all 54 frozen cases and recorded matching ranks on both engines. The experiment uses fixture output to expose packed context. Semantic answer and abstention grades remain separate. [Cached-vector replay](VERIFICATION.json) · [Original ablation definitions](../../M-08V/execution/REPORT.md)

| Case | Admission and candidate rank | Packed result and relevant source coverage |
| --- | --- | --- |
| `paraphrase` | Supplier arrives first in the scoped supplement at .719760, seventh in the common dense pool. Zero literal comparison terms block production admission. | Production, dense, topical guard, BM25 and fusion pack one gold source. Diversity and the intent guard pack the supplier sixth, reaching 2/2. |
| `lexical-distractor` | The filing index matches all three topic terms and ranks second at .772802. It counts as a second topical source, so production skips the supplement. The supplier clears the floor at .684483 in the common pool, at rank 8. BM25 also places it eighth and ranks the index first. | All arms omit the supplier and retain the index. BM25 alone also omits the workshop fact, reducing gold coverage to 0/2. Fusion retains the workshop fact at packed rank 4. |
| `named-sources` | Both requested filenames reach the authorized pool, `hill` at .458245 and `river` at .448916. Both fail the existing score gate. BM25 returns no text match for the filename-only request. | Every arm packs zero passages. The label expects bird counts even though the query supplies no comparison subject. |
| `short-comparison` | One topical term skips the production supplement. Both gold passages rank first and second on the saved vector. | Every cached arm retains both. The existing scripted crowd control still demonstrates omission when the secondary passage sits behind the initial window. |

| Selector, eight cached development cases | Packed recall | Packed precision | MRR | Cross-document coverage |
| --- | ---: | ---: | ---: | ---: |
| Production topical admission | .7143 | .3333 | .8571 | .500 |
| Common-pool dense | .7143 | .3333 | .8571 | .500 |
| One-slot score diversity | .7857 | .3611 | .8571 | .625 |
| Explicit cross-source intent and topical dense leader | .7857 | .3611 | .8571 | .625 |
| Same guard, with topical overlap also required for the alternate | .7143 | .3333 | .8571 | .500 |
| BM25 within the dense-eligible pool | .6429 | .3056 | .7143 | .375 |
| Reciprocal-rank fusion within that pool | .7143 | .3333 | .7500 | .500 |

The positive diversity delta comes from one case. With the same cached query and primary passages, substituting the unrelated filing note at .506733 for the supplier makes both one-slot diversity and the intent guard pack the note. The topical guard blocks the note and misses the real paraphrase. The crowded same-document control exposes a separate cost: unrestricted diversity replaces the second valid humidity rule with an inspection notice, cutting passage coverage from 2/2 to 1/2 while relevant document coverage stays 1/1. Both guards preserve the rule. With both factual pages removed from the kiln comparison, every arm packs logs and the filing note despite zero supporting passages. The missing-ID control packs nothing, and each of the six cached frozen unanswerable cases retains nonempty context. These checks establish what reached the model and leave genuine abstention quality unresolved. [Per-case controls and owner probes](VERIFICATION.json)

## Frozen engines

| Metric, same on both engines | HEAD `03bea10` | Prior recovery | Final |
| --- | ---: | ---: | ---: |
| V2 diagnostics | 11 | 53 | 53 |
| V1 diagnostics | 127 | 176 | 176 |
| Recall@6 and @12 | .9896 | .9583 | .9583 |
| MRR | .9688 | .9375 | .9375 |
| nDCG@6 and @12 | .9449 | .9293 | .9293 |
| Strict routing accuracy | .6667 | .5000 | .5000 |
| Multi-document source coverage | 1.00 | 1.00 | 1.00 |

Each engine and protocol ran 54 cases and 10 isolation probes per arm with zero violations. The final deterministic hashes and exact diagnostic keys equal the prior recovery per engine and protocol. V2 still misses clean evidence-abstention recall (.50 versus .95) and citation precision (.8475 versus .92). The 13 focused modules passed **384 tests** with zero skips. All 26 protected artifact hashes, the gate inventory, the generation and runner hashes, and the independent review packet hashes matched. Hosted calls were zero. The two-path patch applies to the prior recovery and reverses against the current workspace. [Exact verification](VERIFICATION.json)

## Outstanding owner decisions

| Decision | Evidence for review |
| --- | --- |
| Rule on `follow-03` | The authored route is `Signal Runbook.pdf`. The latest user turn names that file alone. Decide whether “the latter” refers to a second topic across turns or calls for clarification without an established pair. Current behavior clarifies before search. |
| Rule on `follow-05` | Decide whether the explicit switch to `Tern Station Operations.pdf` remains a hard file restriction for the platform's drill. Current KB-wide retrieval retains both labelled passages at ranks 2 and 4. |
| Rule on `compare-01` | Decide whether the two explicitly named PDFs constrain the comparison. Frozen routing expects KB-wide search. The current route includes both files and retains both required passages. |
| Rule on `follow-04` secondary evidence | `budget2` remains rank 1 and cited. Decide whether `station3` is necessary support and what user-attested or evidence-backed carryover would justify using the assistant-supplied skiff name for ranking. |
| Set the comparison and hybrid delivery scope | Decide whether filename-only comparisons should seek a document overview or ask for a subject when evidence does not clear the gate. Separately disposition roadmap hybrid delivery against the demonstrated paraphrase, filing index and same-document trade-offs. Keep the original frozen outcomes available for both decisions. |
| Close the binding M-08 evidence and gate requirements | Assign the independent authoring and review roles, freeze the unseen suite, and identify the approved target configuration and provenance for two complete runs. Resolve the red retrieval comparisons under the existing gate authority. Managed Atlas publication races and scale, exact per-model context-budget fit, and the matrix's migration and full candidate integration checks remain unverified here. |

M-09 generation evidence and independent semantic review remain separate. The new patch is ready for independent review of the demonstrated retrieval fix. [Review and promotion requirements](../../M-08-M-09-CLOSURE-01/ACCEPTANCE-MATRIX.md) · [M-09 closure record](../../M-09R2-B/closure/REPORT.md)
