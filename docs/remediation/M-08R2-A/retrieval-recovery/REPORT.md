# M-08 retrieval recovery

**2 December 2026.** Both local engines recovered `lab2` and `lab3` at packed rank 1. Recall@6 rose from .9167 to .9583 and each engine removed 10 frozen v2 diagnostic keys. The original gate still fails. Hosted calls were zero. M-08 and M-09 remain open for independent review. [Incremental patch](M-08-retrieval.patch) · [Exact diagnostic keys and stage traces](VERIFICATION.json) · [Binding closure matrix](../../M-08-M-09-CLOSURE-01/ACCEPTANCE-MATRIX.md)

## Follow-up evidence loss

HEAD `03bea10` accepted a utility completion by length and passed its text to the vector encoder. R1 requires a complete response with `finish_reason=stop` and limits additions to a short literal phrase from the latest user turn. The frozen utility extractor prefixes the preceding user question and omits finish metadata. R1 therefore embedded the original pronoun question alone. Both lab passages were absent from the visible candidate window, before score admission or packing. Both searches used the same tenant, KB, provenance and document predicates as HEAD. [R1 comparison](../R1/REPORT.md) · [Exact rewrite, predicate and rank traces](VERIFICATION.json)

| Case | HEAD | Prior R1-based candidate | Corrected |
| --- | --- | --- | --- |
| `follow-01` | `lab2` ranked 1 | `lab2` absent | The latest user question links a plural group to the previously identified batch. A literal ranking suffix carries the linked question and exact identifier. `lab2` ranks 1 with a score of .700172. |
| `follow-02` | `lab3` ranked 1, `lab2` ranked 2 | Both absent | The latest user turn explicitly selects the permit. A literal ranking suffix carries only that topic. `lab3` and `lab2` rank 1 and 2 with scores of .703705 and .599254. |

Both recoveries reproduced with the original six-row search window and the corrected query vector. The original question bytes, including units, signs, negation and qualifiers, still reach generation and persistence through the existing path. Only ranking uses the suffix. The same resolver owns scope, and the broad-query budget uses the original question. Focused controls cover a new selected entity, a new exact-ID chain, competing or mismatched referents, a newer explicit subject, historical instructions, and a legitimate validated utility expansion. The fixture still produces model abstention for both recovered cases. The new English reference rules cover these explicit constructions. Target-model relevance, broader reference resolution and semantic grades remain unverified. [Fresh regression tests](../../../../backend/tests/test_m08r2a_r1.py) · [Historical context-recovery trade-offs](../R2/REPORT.md)

## Candidate window and lexical admission

- **Publication underfill.** On recorded Jina vectors for `cite-03`, an unpublished attempt occupied raw position 6 and the existing visibility stage removed it. `signal2` followed at raw position 7 with a .643301 score. The ordinary primary query now requests up to twice the visible limit within the existing `numCandidates` cap. At the same vector and score cutoff, the authorized candidate list grows from five to six, `signal2` enters context at rank 6, and `signal1` and `signal3` remain the cited pages. A fresh crowded fixture on both engines checks the six-row cap and rejects unpublished, stale-attempt, orphan and scoped-out twins. The existing beta window and comparison supplement retain their prior bounds. The larger window added trailing eligible rows in 36 frozen cases. Their previous ranked prefixes, states, prose, citations and routing were preserved. End-to-end latency and relevance on larger managed indexes remain unmeasured. [Window controls](../../../../backend/tests/test_comparison_retrieval.py) · [Saved-vector replay](VERIFICATION.json)
- **Lexical admission.** The saved `paraphrase` alternative reaches the supplemental pool at .719760 and fails production selection admission because it shares no literal topic terms. The wider diagnostic pool finds the `lexical-distractor` alternative at .684483, but both existing dense variants omit it from context while the filing index remains. The short comparison skips supplemental search when fewer than two topic terms remain. Its recorded vector ranked both required passages in the main window, while the scripted crowd control still exposes the omission. Two named-source alternatives in another replay fail at the score gate. The comparison selector and thresholds stay at the R1 values. The evidence leaves hybrid selection and the comparison relevance trade-off open. [Existing ablation and negative controls](../../M-08V/execution/REPORT.md) · [Stage-by-stage replay](VERIFICATION.json)

## Frozen results and review decisions

| Metric, same on both engines | HEAD | Prior candidate | Corrected |
| --- | ---: | ---: | ---: |
| V2 diagnostics | 11 | 63 | 53 |
| V1 diagnostics | 127 | 186 | 176 |
| Recall@6 and @12 | .9896 | .9167 | .9583 |
| MRR | .9688 | .8958 | .9375 |
| nDCG@6 and @12 | .9449 | .8877 | .9293 |
| Strict routing accuracy | .6667 | .5000 | .5000 |
| Multi-document source coverage | 1.00 | 1.00 | 1.00 |

All six engine commands exited 1. Each protocol ran 54 cases and 10 isolation probes with zero violations. V2 retains the original 11 diagnostic keys plus 42 others, and still misses citation precision (.8475 vs .92) and clean abstention recall (.50 vs .95). The exact keys and their values are in the receipt. Fixture output, state and citation metrics matched the prior candidate. [Frozen verification](VERIFICATION.json)

- `follow-03` still clarifies before retrieval. The latest user turn names a single file, while “latter” requires an established pair. HEAD used the sole file and retrieved `signal1`. The authored expectation needs an independent ruling. `follow-04` keeps `budget2` at rank 1 and its citation. HEAD also retrieved the secondary `station3` page by including the preceding craft question. The skiff name is supplied by the assistant, and safe recovery of that lower-grade passage is still unverified.
- `follow-05` retains `station4` and KB-wide scope. An independent reviewer still needs to decide whether the platform reference implies a file filter. `compare-01` retains both named files while the authored label expects an unrestricted route. The comparison and exclusion positives continued to pass. The `conflict-02` wording and M-09 semantic grades remain in independent review. [Original routing and semantic disputes](../../M-08-M-09-CLOSURE-01/REPORT.md) · [M-09 evidence and blockers](../../M-09R2-B/closure/REPORT.md)

## Verification and handoff

The affected selection passed **372 tests** on CachyOS with loopback MongoDB and Atlas Local. All 26 protected hashes, the frozen gate inventory, the generation implementation and independent review packets matched. The PDF scorecard reproduced byte for byte. The wider test discovery also found source-locked historical provider-study suites. Their seal rejected the changed source before replay, and their manifest remains bound to its original revision. Managed Atlas, independent unseen runs and production tokenizer and migration checks remain outside this verification. The five-path patch passed forward and reverse checks against the prior candidate and the current workspace. The index is empty. [Patch paths and hashes](VERIFICATION.json)
