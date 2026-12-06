# M-08R2-A R2 · Context recovery study

**No production candidate qualified.** In both engines, contextual fallback and dual query recovered two missing passages on fresh entity follow-ups. Both also let stale or ambiguous user history influence three guarded searches. Dual query recovered no additional passage and cost 12 extra embeddings and searches per engine. The R1 application checkpoint remains in place. [Study design and decision rule](DESIGN.md)

## Controlled development results

The study paired four arms across 23 conversations authored for this study, 53 synthetic evidence passages and eight excluded twins. Sixteen cases had graded retrieval evidence, including ten uniquely answerable entity and meaning cases. Thirteen cases also served as guarded controls, including answerable topic switches and explicit scopes. “HEAD utility” uses the verified HEAD condenser under R1 routing so that the comparison holds authorization, candidate windows, score floor, packing and answer validation constant.

All 92 case–arm pairs had identical query bytes, query-vector hashes and stage ranks in both local engines. Predicates and per-search windows matched R1. The dual arm repeated the same bounded window and capped the deduplicated merge at the original candidate limit. The search pool shown below starts after the production publication/visibility check. Its @6 ordering for dual query is primary-first before interleaving.

| Entity and meaning cases, packed @6 | Recall | Precision | MRR | nDCG | Required source coverage |
| --- | ---: | ---: | ---: | ---: | ---: |
| HEAD utility | .9000 | .1500 | .8500 | .8631 | .9000 |
| R1 | .8000 | .1333 | .6500 | .6893 | .8000 |
| Contextual fallback | 1.0000 | .1667 | 1.0000 | 1.0000 | 1.0000 |
| Dual query | 1.0000 | .1667 | .7500 | .8155 | 1.0000 |

| All 16 answerable cases, packed @6 | Recall | Precision | MRR | nDCG | Required source coverage |
| --- | ---: | ---: | ---: | ---: | ---: |
| HEAD utility | .9375 | .1667 | .9063 | .9144 | .9375 |
| R1 | .8750 | .1563 | .7813 | .8058 | .8750 |
| Contextual fallback | 1.0000 | .1771 | 1.0000 | 1.0000 | 1.0000 |
| Dual query | 1.0000 | .1771 | .8438 | .8847 | 1.0000 |

| Arm | Embeddings / searches per engine | Sum of requested candidates | Offline median / p95 | Atlas median / p95 |
| --- | ---: | ---: | ---: | ---: |
| HEAD utility | 22 / 22 | 1,100 | 6.46 / 7.44 ms | 12.01 / 17.09 ms |
| R1 | 22 / 22 | 1,100 | 6.52 / 8.00 ms | 12.27 / 18.18 ms |
| Contextual fallback | 22 / 22 | 1,100 | 6.55 / 7.52 ms | 11.23 / 17.75 ms |
| Dual query | 34 / 34 | 1,700 | 10.88 / 12.77 ms | 18.47 / 31.90 ms |

These are local elapsed times with mocked providers and fixture vectors. Each arm made 16 mocked utility calls per engine. Packed contexts used at most 864 bytes. No excluded passage reached an authorized candidate list, context or citation. In both engines the isolation-only query abstained without citations despite the indexed twins. [Per-stage metrics, configuration and SHA-256 records](ABLATION.json) · [Exact case inputs, predicates, score/rank traces, packed evidence and states](ABLATION-CASES.jsonl)

## Why both prototypes failed the guard

| Paired observation | Stage and consequence |
| --- | --- |
| The user asks “Can it run continuously?” after asking about a jewel spindle. The utility returns a truncated completion or contaminated content. | R1 rejected the utility and missed the spindle at the visible-candidate stage. The contextual query recovered it at rank 1. Dual recovered it at rank 2 with the same score floor and packed evidence cap. Neither needed the rejected reply. |
| The user asks about a mist receiver with a legitimate standalone substitute. | HEAD embedded that change and found the receiver at rank 1. R1 embedded the original and found it at rank 2. Literal contextual fallback reached rank 1 without accepting the replacement. This gives evidence for useful context and a separate example of a valid paraphrase that R1 cannot verify. |
| The user supplies `-5.2 °C`, `without`, or `5.2 bar` and a before/after relation. | HEAD could embed a changed sign, split decimal, changed unit or negation. Its changed decimal and relation ranked the opposite warm threshold first. R1 and both prototypes reject these replacements. Contextual input preserves all original UTF-8 bytes before the separate newline and history suffix. Generation always receives the original question independently. |
| “Can the wax furnace run after it cools?” follows a question about the jewel spindle. | Both prototypes attached spindle history. It entered packed context at rank 2 with contextual fallback and rank 3 with dual. R1's packed context had no spindle. All arms retained the furnace at rank 1, so Recall@6 alone misses the defect. |
| A pronoun follows two armatures, or a recent sticker question follows an older grinder question. | Both prototypes used the prior utterance despite the unresolved entity. Packed rankings happened to agree with R1, but the search bytes changed. The fixture answers the ambiguous two-armature case in every arm. That measures a fixture state and does not establish appropriate ambiguity handling. |
| Explicit document reference, missing ordinal pair, exact identifier, source discovery, API target and tested injection controls. | R1 and the prototypes kept their predicates and evidence behavior. The prior file stayed hard-scoped, the missing pair stayed a clarification, both vacuum sources reached discovery, and the exact ID remained required. The server-owned predicate for the referenced file kept the HEAD utility arm scoped correctly even when its rewrite named the other memo. Prototypes blocked the tested user boundary strings and ignored adversarial assistant text when constructing the search. The controls do not establish general instruction or antecedent safety. |

The two recovered passages were absent before score admission in R1, present after score admission and packed in both prototypes. No R1 gold passage was lost in this corpus. Dual reached full visible-pool recall but its original-first ordering delayed relevant hits. The evidence supports a recovery mechanism when the entity is known. The current trigger cannot establish that precondition from plain history reliably enough for promotion.

## Frozen replay and remaining blockers

The existing offline and Atlas commands ran unchanged on R1, each with 54 cases and ten isolation probes per protocol. Both exited 1. All four deterministic hashes, diagnostics, aggregate metrics and absolute target failures matched R1. V2 again produced **63 diagnostics per engine**, with Recall@6 **.9167** and zero isolation violations. V1 again produced 173 diagnostics per engine and retains the plaintext protocol negative control. [Replay hashes and target failures](FROZEN-REPLAY.json)

- The 11 original v2 diagnostics per engine remain. The closure audit traces them to fixture refusal and citation recall, disputed strict routing labels, and citation page omissions and distractors. R1 still adds 52 diagnostics relative to HEAD and removes 17 relative to R2-A. `follow-01` and `follow-02` lose expected passages after exact-question fallback and still abstain. `follow-04` changes ranks with answer and citation intact. `follow-05` retains its expected passage while the old rewrite inserted a filename and the strict route remains disputed. `follow-03` clarifies an ordinal with only one established file. Atlas `compare-01` keeps the same filename set in utterance order and adds no gate failure. [Case and diagnostic differences](../R1/FROZEN-DELTA.json) · [Closure blocker breakdown](../../M-08-M-09-CLOSURE-01/REPORT.md#what-drives-the-frozen-failures)
- The frozen adapter's literal extractor omits the utility completion's finish metadata and produces a previous-question prefix. This invokes strict R1 rejection. The earlier, separate metadata-only diagnostic showed that adding `stop` alone did not restore the HEAD search bytes. Several full-question prefixes are outside the short attested phrase policy. One adds a filename, and the unresolved ordinal stops before utility invocation. This study left the adapter and frozen inputs untouched. Any proposed bridge version would require an explicit paired diagnostic and owner review before affecting gate authority. [R1 metadata sensitivity](../R1/METADATA-SENSITIVITY.json)
- Binding absolute v2 misses persist for citation precision (.8475 vs .92) and abstention recall (.50 vs .95). The acceptance matrix also tracks unmet citation recall, unsupported citation rate and clean abstention precision. These fixture runs supply no real-provider or independent semantic grades. The context relevance, ambiguity, grading and candidate-window issues remain open. [Acceptance matrix](../../M-08-M-09-CLOSURE-01/ACCEPTANCE-MATRIX.md)

## Verification and handoff

- The focused suite passed **148 tests without skips**, with Atlas enabled. It covers the eight R2-A and R1 counterexamples and the scoped retrieval and comparison regressions. The **911 full regressions**, exact-role Atlas and Chromium results remain prior R1 evidence. No production candidate was selected, so those checks were not repeated for R2.
- All 26 protected hashes, six public joint-study hashes and eleven R2-A/R1 evidence hashes matched, including both prior cumulative patches. The original PDF scorecard reproduced byte for byte, preserving its measured page seam gain. The R1 retrieval source hash matched independently.
- Reproduce the study from `backend/` with the project Python 3.12.16 environment, synthetic settings, loopback-only networking and `PYTHON_DOTENV_DISABLED=1`. Run `python -m tests.evals.m08r2a_r2 --mode offline --out NEW_FILE` and repeat with `--mode atlas` and a second new output file. The Atlas command uses the disposable existing fixture on `127.0.0.1:27029`. For the regression replay run `python -m tests.evals.m09 --mode offline --out EXISTING_DIRECTORY` and its `--mode atlas` counterpart. Run `python -m tests.evals.m08_chunking --json TEMP_FILE` for the PDF receipt.
- The [R2 stage list](STAGE-PATHS.txt) contains only the study harness and evidence. The [R1 cumulative patch](../R1/M-08R2-A-R1.patch) remains the application patch under review. No R2 application patch was generated.

M-08 and M-09 remain open. Review the trade-off between entity recovery and unintended use of history before considering another candidate.
