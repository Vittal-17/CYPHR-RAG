# Comparison retrieval and response-state review

**M-08 and M-09 acceptance remain open.** The bounded dense supplement recovered both independently constructed comparison sources on the offline harness and Atlas Local. The frozen wind-limit case reached the supplemental candidate stage and still failed context promotion. Each original fixture comparator retained its 11 v2 failures. The finalized M-09V runs and their results are preserved.

## Retrieval diagnosis

Before implementation, a workshop calibration fixture put six higher-ranked passages from one manual ahead of a conflicting supplier bulletin. The service returned all six and omitted the bulletin. A fixture completion could label its single-source claim complete. A second regression showed that a singular follow-up after two explicitly named files could elicit an answer about one of them. All three new checks failed on the original implementation before correction.

After implementation, the workshop case retrieved the bulletin with one additional dense search and attributed the two limits to separate documents. The test held the embedding and primary rank fixed. It exercised a one-source partial response when the bulletin was below the score gate. Other synthetic examples covered named rope-retirement policies, competing equipment instructions, two options in one document, an explicit exact ID, an oversized passage, an unrelated topic switch, and alternative meanings of a finish time. The examples were constructed separately from the frozen corpus for this change. Independent human authorship and blinded acceptance examples remain pending.

The frozen case was inspected after the implementation and development tests were fixed. The runtime received the question and synthetic evidence, without case metadata or relevance labels.

| Stage for the archived `conflict-02` | Offline and Atlas Local observation |
| --- | --- |
| Original candidates | `station2` was outside the six-row return window. The returned IDs were `policy2`, `station4`, `notes2`, `signal3`, `lab3`, and `lab2`. |
| Diagnostic wider dense window | `station2` ranked seventh in both engines. Its cosine-derived score was .537901 in both, above the unchanged neutral floor. The row passed scope and provenance checks. |
| Original context | All six returned rows fit in 1,269 bytes. The omitted row cost 229 bytes, well within the 12,000-byte cap after replacing a filler row. The first omission occurred in candidate retrieval. |
| Current supplemental context | The second search returned `station2`. Its wording shares one topic word, “gangway”, with the current request. It describes the orientation and the windy condition using different terms. The two-word promotion rule declined it. The scripted answer still cited only `policy2`. |

The bounded pass improves source coverage where different sources share the topic wording. Its conservative promotion rule has a demonstrated paraphrase limitation. Same-document comparisons can still answer from their initial scoped evidence. Supplemental diversity can miss a second passage in the same document, and a small candidate window can still omit a source. Exact identifier, score, context and visibility rules remain in force. [Stage records and scorecards](scorecards.json)

## Implementation and response states

- Comparison cues in the current request can activate one supplemental dense search. It reuses the same query vector, caps the extra Atlas return at 24 rows with 120 search candidates, and considers at most two additional source representatives. When possible, it excludes already-covered sources within the original scope. The existing bounded per-filename search for named comparisons remains in place. Non-comparison queries keep their normal retrieval path.
- Each pass uses the existing scoped index filter, authoritative match, READY and published-attempt checks, and embedding provenance. The score floor is unchanged. Context packing deduplicates evidence, preserves exact-ID and explicit filename requirements, and keeps the six- or twelve-passage cap and encoded context budget. When a known named comparison source has no eligible evidence, the service can pass the available scoped passages to generation while preserving the exact-ID guard.
- A singular reference to multiple documents from the preceding explicit user turn returns a citation-free clarification. Current explicit filenames and identifiers take precedence. Ordinary topic switches retain unrestricted KB search. Semantic ambiguity in a standalone question still depends on interpreting the request and evidence.
- Static answer instructions now distinguish an ambiguous request, conflicting positions, and a missing requested part. They ask for separate attribution and require support for contextual and causal explanations. The response validator remains unchanged. After validation, a complete answer with missing explicitly requested source coverage becomes partial, keeping its validated claims and source snapshots. A model-declared partial remains partial. Source counts are a structural check. They do not establish the completeness or support of individual facts.
- No index, schema, citation format, conversation write, replay, or frontend behavior changes were needed. The historical hosted control uses its original retrieval and instruction version. The application uses the new policy and records its instruction hash in the local fixture evaluation provenance.

## Archived answer review

The two hosted runs remain at 52 of 54 legacy-correct answers each. They were generated before this change, with the synthetic embedding. A spot check of the recorded claims found three distinct issues.

| Case | Archived behavior and review |
| --- | --- |
| `conflict-02` | Both runs correctly reported the available position as partial. The second source was absent from the prompt. Complete attribution still requires retrieving and including the other passage. |
| `ambiguous-01` | Both selected one interpretation without asking the user to distinguish it. Standalone ambiguity remains a semantic-model test. The new deterministic clarification is limited to ambiguous references to explicit prior documents. |
| `hop-02` | One run declared partial even though it supplied both the call sign and the requested day under the legacy rubric. The current instructions address this behavior. The original records provide no evidence of how the same model would respond to the new instructions. |
| `ambiguous-03` | Both replies gave two cited muster locations and said the choice depends on the specific station or area. Their assigned passages name the locations and provide no selection rule. Both used the partial state. Independent review should assess the unsupported qualifier and whether clarification or simply reporting the disagreement is appropriate. |

The exact-sentence diagnostic flagged a synthetic valid-reference explanation test even though the application accepted the authorized ID. This pair demonstrates the separation between reference validity and entailment. Full blind semantic review of the 99 archived claims is pending. [Archived claim records](../R1/claim-review.jsonl)

## Original comparator results

The unchanged comparator ran both fixture protocols against both original M-07 baselines. All four arms covered 54 cases and ten scope probes with zero isolation violations. Their case records, configuration, category and overall metrics, and deterministic result hashes matched the previous frozen run. Both commands exited 1. The v1 plaintext control retained all 127 failures in each engine. In v2, Recall@6 and @12 were .9896, Precision@6 and @12 were .2500 and .1250, and MRR/nDCG@6 were .9688/.9449. Local fixture application p50/p95 were 4.314/5.824 ms offline and 7.823/10.524 ms on Atlas Local. These timings include concurrent local checks.

| Measure | Current v2 | Existing target |
| --- | ---: | ---: |
| Recall@6 | .9896 | ≥ .85 |
| MRR | .9688 | ≥ .70 |
| Citation precision | .8500 | ≥ .92 |
| Citation recall | .7969 | ≥ .85 |
| Unsupported citation rate | .1500 | ≤ .05 |
| Clean abstention precision | .3000 | ≥ .90 |
| Clean abstention recall | .5000 | ≥ .95 |
| Cited abstention rate | 0 | 0 |
| Legacy scripted correctness | 35/54 | See category gates |
| Tier 2 atomic faithfulness | Unmeasured | ≥ .95 |
| Tier 2 semantic correctness | Unmeasured | ≥ .88 |

The same 11 v2 frozen failures remain per engine.

| Split and group | Measure | Frozen | Current |
| --- | --- | ---: | ---: |
| Dev, all | Citation recall | .8667 | .8000 |
| Dev, ambiguous | Citation recall | .6667 | .3333 |
| Dev, follow-up | Citation recall | 1.0000 | .5000 |
| Held-out, all | Routing accuracy | 1.0000 | .7500 |
| Held-out, all | Citation recall | .9118 | .7941 |
| Held-out, factual | Citation recall | 1.0000 | .3333 |
| Held-out, follow-up | Routing accuracy | 1.0000 | .5000 |
| Held-out, follow-up | Citation recall | .6667 | .3333 |
| Held-out, citation-page | Citation precision | .6000 | .5000 |
| Held-out, citation-page | Citation recall | .7500 | .5000 |
| Held-out, citation-page | Unsupported citation rate | .4000 | .5000 |

The disputed route expectations for `compare-01` and `follow-05` are scored unchanged. The companion proposal describes which behaviors can be assessed deterministically and which judgments still require independent model evaluation. [Proposed acceptance decision and validation plan](ACCEPTANCE-PROPOSAL.md)

## Verification and export

- 161 targeted tests passed using offline fixtures and loopback Atlas Local. Full regressions passed 374 modular backend, 178 legacy backend, and 116 frontend tests, for 668 total. The 14 additions retain all 654 baseline tests. Existing prompt tests now assert the exact versioned production instructions against the same isolated data contract.
- Local Chromium on Atlas Local verified PDF upload, cross-page attribution, clean score abstention, partial and clarify persistence, and reload. The local MongoDB browser run verified historical citation display, keyed replay, rename, reload and deletion.
- The PDF benchmark reproduced its prior scorecard byte for byte. All 16 protected hashes matched. A read-only replay from the exact archived R1 source snapshot verified 54/54 cases in both runs and all 110 cumulative attempts against a fresh local Atlas index. This review made zero hosted requests.
- The [complete combined patch](M-08-M-09-comparison.patch) applies to `47ca1d6` with strict whitespace checks. The export excludes audit files and previous patch exports. Each applied file was checked against the workspace byte for byte. `git diff HEAD --check` passed.

Run the frozen comparisons from `backend/` with the existing project interpreter, dotenv disabled, and Atlas Local on `127.0.0.1:27029`. The resulting JSON contains the full scored case records. The stage study reissued the original vector search with a 24-row limit and 120 candidates on the same scope and vector, then inspected visible rows and their encoded evidence costs. The archived `conflict-02` case was diagnostic only.

```bash
mkdir -p /tmp/cyphr-comparison/frozen
PYTHON_DOTENV_DISABLED=1 python -m tests.evals.m09 --mode offline --out /tmp/cyphr-comparison/frozen
PYTHON_DOTENV_DISABLED=1 python -m tests.evals.m09 --mode atlas --out /tmp/cyphr-comparison/frozen
M03_ATLAS_LOCAL_URI='mongodb://127.0.0.1:27029/?directConnection=true' \
  PYTHON_DOTENV_DISABLED=1 python -m pytest -q tests/test_comparison_retrieval.py
```
