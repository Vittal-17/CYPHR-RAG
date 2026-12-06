# M-08R2-A R1 · Corrective routing review

R1 corrects all five independently reported counterexamples against `03bea108751c0cec156f372fa6d5f710d6dbd486`. All 911 regression tests passed without skips. Both frozen evaluators still exit 1. V2 diagnostics fell from 80 at R2-A to 63 per engine, versus 11 at HEAD. M-08 and M-09 remain open. [Closure audit](../../M-08-M-09-CLOSURE-01/REPORT.md) · [Original R2-A report](../REPORT.md)

## Counterexamples and boundary decisions

| Synthetic request or completion | R2-A | R1 |
| --- | --- | --- |
| Exclude the outdated Copper Ledger.pdf | Hard inclusion of the ledger | Filename exclusion with the other authorized sources eligible |
| Compare the former and latter documents | Resolves and cites only the former | Resolves both references in utterance order and cites both when eligible |
| Summarize Revised Copper Ledger.pdf | Matches the shorter Copper Ledger.pdf suffix | Unavailable before embedding. The exact longer title resolves if registered |
| The two reports disagree on manifold pressure | Clarifies without searching | Discovers eligible sources inside the KB. One cited source is insufficient for a complete two-source answer |
| Utility rewrites `5.2` as `5 2` | Embeds the changed value | Embeds the original UTF-8 question, including its trailing spaces |

[Exact before and after queries, predicates, context and citations](TRACES.json) · [Corrective tests](../../../../backend/tests/test_m08r2a_r1.py)

- The resolver recognizes exclusion operators separately from their arguments. A determiner and a supported status descriptor may qualify an exclusion. Unquoted names require a recognized boundary. A longer registered spelling wins, and quoting disambiguates titles that could also be read as a grammatical phrase. Out-of-grammar modifiers are conservative. The finite grammar cannot resolve all ambiguous unquoted titles or semantic negations.
- Grouped positionals keep plural and reversed references. First-turn disagreement and explicit discovery requests can search for a pair. Bare or deictic pair references such as “use both reports” and “those reports” still require a known pair. Earlier assistant turns cannot establish the pair. Ambiguous alternatives and conflicting inclusions/exclusions stop safely.
- API IDs remain hard filters. Textual exclusions apply alongside them. An unresolved or contradictory document request stops before search. If an authorized API target and an explicit positive name do not intersect, the unrelated target is withheld from generation. A target that covers only one requested position may produce a partial answer.
- Utility responses still need explicit stop metadata and valid plain-text shape. An expansion retains the literal question body, including original case, decimals, signs, units, identifiers, negation and relation wording. It can add one short attested phrase from the latest user turn at an edge. Insertions inside the question, tool calls, new document names or content identifiers, structural output, and known comparative and negation additions fall back to exact original bytes. This guard establishes literal preservation. Context relevance and semantic equivalence still require evaluation.

In two disjoint synthetic development cases holding provider, selector and scope fixed, a valid user-attested context phrase moved the dewar passage from rank 2 to rank 1 and left the gantry passage at rank 1. Recall@1 went from 1/2 to 2/2; Recall@6 remained 2/2. These are controlled mocked-utility observations. The production utility’s ability to produce such output remains unverified. [Development traces](TRACES.json)

## Frozen outcomes

All three checkpoints use the same original corpus, fixtures, scorer and comparator. R1 reran 54 cases and 10 isolation probes per protocol in both engines. V1/v2 paired on route, ranks and extractor prose. Zero isolation violations. The deterministic and raw report hashes, case changes and complete diagnostic deltas are recorded per engine. [Frozen delta](FROZEN-DELTA.json)

| V2 metric, both engines | HEAD | R2-A | R1 |
| --- | ---: | ---: | ---: |
| Frozen diagnostics | 11 | 80 | 63 |
| Recall@6 and @12 | .9896 | .8958 | .9167 |
| Precision@6 / @12 | .2500 / .1250 | .2257 / .1128 | .2326 / .1163 |
| MRR | .9688 | .8750 | .8958 |
| nDCG@6 and @12 | .9449 | .8668 | .8877 |
| Source coverage | 1.0000 | .8889 | 1.0000 |
| Strict routing accuracy | .6667 | .5000 | .5000 |
| Legacy answer correctness | 35/54 | 34/54 | 34/54 |
| Fixture grounding | 1.0000 | .9683 | .9844 |
| Citation precision / recall | .8500 / .7969 | .8421 / .7500 | .8475 / .7813 |
| Unsupported citation rate | .1500 | .1579 | .1525 |
| Abstention precision / recall | .3000 / .5000 | .3000 / .5000 | .3000 / .5000 |

- **Compared with R2-A.** The sole changed frozen case is `conflict-01`. It again finds and cites the same two sources as HEAD. That removes 17 v2 and 13 v1 diagnostics per engine, with no additional diagnostic keys relative to R2-A.
- **Compared with HEAD.** The 11 original v2 diagnostics remain. The 52 added keys trace to the five still-changed follow-ups. `follow-01` and `follow-02` lose their expected ranked passages on exact-question fallback and still abstain. `follow-04` changes ranks while retaining its answer and citation. `follow-05` keeps the expected passage after fallback, but the old rewrite includes an added filename and the requested strict route remains disputed. `follow-03` now clarifies an ordinal with only one explicit prior file; the original answer and citation remain lost. Atlas `compare-01` preserves its ranks and the same filename set in utterance order. The [closure audit](../../M-08-M-09-CLOSURE-01/REPORT.md#what-drives-the-frozen-failures) documents the other original blockers.
- **Metadata-only diagnosis.** The frozen utility bridge returns no finish metadata and prefixes the entire previous question. In a separate offline run, supplying only `stop` did not restore HEAD query bytes on any of the five cases. For `follow-01`, `follow-02` and `follow-04`, the old previous-question prefix also fails the new plain-phrase rule. `follow-05` adds a filename. `follow-03` clarifies before any utility call. The diagnostic ran outside the frozen scoring path. [Metadata sensitivity](METADATA-SENSITIVITY.json)
- **Binding misses.** V2 still fails absolute citation precision (.8475 versus .92) and abstention recall (.50 versus .95). Citation recall, unsupported citation rate and clean abstention precision still miss the separately documented floors. V1 reports 173 diagnostics per engine and undefined citation precision under the plaintext negative control. These runs supply no semantic acceptance grades. [Acceptance matrix](../../M-08-M-09-CLOSURE-01/ACCEPTANCE-MATRIX.md)

## Verification and portability

- **Full regression.** 599 modular backend + 178 legacy backend + 134 frontend = **911 passed**, including 35 new cases. Focused loopback Atlas coverage passed 148 tests. Exact-role Atlas generation, citations, persistence, replay, quota settlement and worker recovery passed. Both Chromium flows, frontend lint and build passed.
- **Integrity.** All 26 protected hashes, six public JV hashes and five original R2-A artifact hashes matched. The PDF benchmark reproduced byte for byte at `3e45c8cc765ee2388a5830408b838f87fcd9b50018f3c0b97560c77a31286c03`, retaining the page 1–2 seam gain. No external inference or credential access.
- **Archive portability.** R2-A needed commit `03bea10` in the object database just to load historical routing. The loader now reads a byte-identical, SHA-256-checked snapshot packaged with evaluation tests. It passed in a source export with no Git metadata. The historical plan and checkpoint tests still exercise their pinned inputs and the shared validator. Historical plan checks still require the original four separately retained patches named by the [protected preparation manifest](../../M-08V/scorecards.json). Other provenance checks and the PDF baseline still legitimately require Git history. CI and gate authority are unchanged.
- **Reproduce locally.** Use the existing Python 3.12.16 interpreter, synthetic settings, `PYTHON_DOTENV_DISABLED=1` and loopback-only networking. The [R2-A commands](../REPORT.md#verification-and-handoff) still apply. Add `tests/test_m08r2a_r1.py` to the focused pytest selection. Run both frozen commands unchanged and keep metadata sensitivity separate.

Independent review remains required for discovery and ordinal policy, real utility quality, semantic attribution and all previously open acceptance gates. [Cumulative patch](M-08R2-A-R1.patch) · [Exact staging paths](STAGE-PATHS.txt)
