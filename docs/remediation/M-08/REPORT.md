# M-08 retrieval and PDF chunking

**R1 is verified locally. Mandatory acceptance gates remain open.**

## R1 retrieval and refusal handling

- The regression first reproduced `Summarize QX-714` returning an insufficient-information response when the scoped file was `QX-714.pdf` and its body omitted that label. The fix recognizes the stem as a selector when the wording denotes a file. A bare content question about `QX-714` still requires the identifier in a passage and can find it anywhere in the KB. A query that names the PDF and separately asks about the identifier still requires both constraints.
- A clear document reference can inherit the immediately preceding user's explicit file mention. The current turn's selectors take precedence. Positional references resolve in mention order, while topic switches, assistant-only names, and earlier user mentions leave KB search unrestricted. The same READY, publication, tenant, and provenance filters apply to inherited scopes.
- When the default ranked selection lacks a requested source or exact identifier, selection can reserve eligible supporting passages before filling the remaining context. The fallback uses the existing candidate, chunk, and byte limits. The score floor stays at 0.5.
- Explicit generated refusals omit the source footer, including structured provider refusals and recognized plain-text refusals. Mixed answers, quoted refusals, and standalone negative factual claims retain the existing citation path. The retrieval ranks and answerable-context selection are independent of this response check.

### R1 frozen acceptance

The development runs used only the development split. The final runs used all 54 cases in both engines and retained the existing M-07 comparison. The R1 dense results are identical across engines for the metrics below.

| Metric | Frozen M-07 | R1 dense | Target or comparison |
| --- | ---: | ---: | --- |
| Recall@6 / @12 | .9792 / .9792 | .9896 / .9896 | Recall@6 ≥ .85, met |
| Precision@6 / @12 | .2465 / .1233 | .2500 / .1250 | Above both frozen results |
| MRR | .9583 offline, .9688 Atlas | .9688 | ≥ .70, met |
| nDCG@6 / @12 | .9347 offline, .9394 Atlas | .9449 / .9449 | Above both frozen results |
| Clean abstention precision / recall | 0 / 0 | .3000 / .5000 | Recall ≥ .95, unmet |
| Citation precision / recall | .7500 / .8906 | .7794 / .8281 | Precision rises and recall falls |
| Isolation violations | 0 | 0 | Zero required, met |

Three of six unanswerable cases produced clean abstentions through generated-refusal handling. Two were development cases and one was held out. The scripted generator still answered the other three with adjacent facts. Seven answerable cases also received scripted refusals. For example, the gold page for `follow-01` remained first in context and the old automatic citation disappeared when the model declined to answer. This explains why removing misleading citations improves precision while reducing citation recall.

Each dense comparison reported ten failed checks. Development failed overall citation recall, multi-document citation precision and unsupported citation rate, plus ambiguous and follow-up citation recall. Held-out failed overall routing accuracy and citation recall, factual citation recall, and follow-up routing accuracy and citation recall. The development referential case `follow-03` now takes its named file. The remaining held-out routing annotation expects a hard filename filter for the generic possessive in `follow-05`, which can refer to the platform. R1 leaves that search in KB scope and still retrieves the gold page. The frozen annotation for `compare-01` expects unrestricted search even though the question explicitly names two files. R1 retrieves both required documents. The frozen annotation still scores the route as incorrect.

For `compare-01`, both gold pages remain in context. The script answers with the handbook's muster point and an unrelated fact about the operations document. The existing answerable-response citation heuristic also cites a handbook page that shares generic terms. Repairing those citation checks requires M-09 answer–evidence attribution. The generation-dependent gaps are recognizing when the retrieved text cannot answer the question, answering when it can, and citing the pages that support the actual answer. R1 retains the relevant evidence and leaves the generation prompt and attribution design in place.

BM25 and RRF remain evaluation-only. On Atlas Local they still failed 33 and 23 frozen checks respectively. Each ablation had zero isolation violations across 54 cases and ten targeted probes. Both dense repeats matched their first run's deterministic and source hashes. Dense p50 / p95 latency was 2.507 / 3.189 ms offline and 14.196 / 26.235 ms on Atlas Local. The Atlas repeat measured 8.019 / 11.544 ms. These measurements are observational. The [retrieval scorecards](retrieval-scorecards.json) preserve the original rows and add the R1 splits, ablations, repeat hashes, and exact failure lists under `r1`.

### R1 verification

- The targeted retrieval and chunking run passed 54 cases. The full local CachyOS run passed 250 modular backend, 178 legacy backend, and 114 frontend cases, for 542 total with no skips. This preserves the 518 reviewed cases and adds 24. Frontend lint and build passed, and the Chromium upload, cited answer, score abstention, and reload flow passed on Atlas Local.
- The independent PDF benchmark reproduced the checked-in scorecard byte for byte, including the 0-to-1 cross-page Recall@3 improvement and pages 1–2 provenance. All three frozen SHA-256 values below matched. The original comparison thresholds, annotations, and scoring logic stayed in force.
- The [complete R1 patch](M-08R1.patch) excludes audit and patch artifacts. It applies to a clean archive of `47ca1d6` with strict whitespace checks. All 23 patched paths match the workspace byte for byte. `git diff HEAD --check` passed.

Reproduce R1 by using the local setup below and running `tests.evals.m08` for `dense`, `bm25`, and `rrf` in both modes at the default score floor. Use `--split dev` for development. A full run writes its scorecard before returning exit 1 for unmet gates. The synthetic .53 sweep below is the original M-08 experiment.

## Original M-08 results

The work is based on `47ca1d6` on `feat/enterprise-rag-modernization`. Dense retrieval at the default cosine floor cleared the Recall@6 and MRR targets, retrieved all required sources on the fixture comparisons, and recorded zero scope violations. Both frozen comparisons rejected the candidate on eight routing and citation metrics. The frozen unanswerable cases also missed the 0.95 clean-abstention recall target.

## Retrieval and scope

- The current turn determines filename routing. Full filenames and boundary-delimited stems can name several files. A missing explicit PDF, a comparison missing eligible evidence for a named file, and a query missing its exact identifier all produce a citation-free insufficient-information response. An explicit document ID takes precedence. Prior turns can inform a referential query rewrite, and the rewrite cannot change scope.
- Both search backends apply user, KB, embedding provider, model, dimensions, and applicable document filters before candidate selection. MongoDB checks the filters again on returned rows and uses the registry to verify READY state and the published attempt. The existing compatibility path still admits eligible legacy chunks. The Atlas probes include positive controls for the same evidence in its rightful scope.
- Dense search normally returns up to 6 or 12 candidates from a search depth of 50 or 60. Named comparisons consider up to 48 rows and can fetch up to four more per omitted file, with at most twelve requested files. A request can therefore examine at most 96 returned rows and submit up to 12 chunks. Duplicate chunk IDs and normalized text within a document are removed. Comparison sources retain room in the final selection.
- The default score rule requires finite, strictly positive cosine similarity. Atlas maps neutral cosine to 0.5. A configured cutoff above 0.5 is inclusive. The evidence context is limited to 12,000 UTF-8 bytes and shrinks for long questions under the 48,000-byte input policy. History, file labels and output have separate limits. Assistant source footers are removed from history passed to the models. When evidence is insufficient, the service returns before answer generation and adds no source footer.

## Frozen-corpus results

All scores come from the M-07 synthetic embedding and scripted generation fixtures. The table shows all 54 cases. Precision, recall and nDCG use the frozen cutoffs. Application latency includes embedding, retrieval and scripted generation. The measurements are observational.

| Engine and retrieval | Recall@6 / @12 | Precision@6 / @12 | MRR | nDCG@6 / @12 | Clean abstention P / R | Latency p50 / p95 (ms) | Frozen failures |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Frozen offline dense | .9792 / .9792 | .2465 / .1233 | .9583 | .9347 / .9347 | 0 / 0 | 1.788 / 2.064 | — |
| M-08 offline dense | .9896 / .9896 | .2500 / .1250 | .9688 | .9449 / .9449 | 0 / 0 | 2.404 / 3.711 | 8 |
| M-08 offline BM25 | .9688 / .9688 | .2465 / .1233 | .9531 | .9402 / .9402 | .0909 / .1667 | .758 / 1.119 | 57 |
| M-08 offline RRF | 1.0000 / 1.0000 | .2535 / .1267 | .9792 | .9673 / .9673 | 0 / 0 | 2.606 / 3.608 | 14 |
| Frozen Atlas Local dense | .9792 / .9792 | .2465 / .1233 | .9688 | .9394 / .9394 | 0 / 0 | 6.439 / 7.857 | — |
| M-08 Atlas Local dense | .9896 / .9896 | .2500 / .1250 | .9688 | .9449 / .9449 | 0 / 0 | 8.327 / 11.474 | 8 |
| M-08 Atlas Local BM25 | .9826 / .9826 | .2465 / .1233 | .9740 | .9601 / .9601 | .1000 / .1667 | 8.739 / 12.511 | 37 |
| M-08 Atlas Local RRF | .9931 / .9931 | .2500 / .1250 | .9792 | .9678 / .9678 | 0 / 0 | 14.237 / 21.411 | 26 |
| M-08 synthetic cutoff .53, both engines | .9896 / .9896 | .2500 / .1250 | .9688 | .9449 / .9449 | .1000 / .1667 | offline 2.551 / 3.689, Atlas 7.540 / 9.099 | 6 each |

- Dense achieved 1.0000 development and .9800 held-out Recall@6 in both engines. Development MRR was .9783 and held-out MRR was .9600. Multi-document source coverage rose from .9444 to 1.0000. The identifier category kept a 1.0000 Hit@6 in both splits and engines.
- BM25 and RRF remain evaluation-only. RRF improved held-out ranking, but development Recall@6 declined from 1.0000 to .9855 on Atlas Local, it added frozen metric failures, and Atlas p95 rose from 11.474 ms to 21.411 ms. There is no separate reranker in the application.
- The cutoff sweep used development questions only. Offline clean-abstention recall rose from 0 at .50 to .3333 at .53 and .55, .6667 at .58, and 1 at .60. Recall@6 over the same sweep was 1, 1, .9855, .8116, and .7101. The .53 experiment was fixed before final acceptance. It cleanly abstained on one development case and zero held-out cases. These results establish neither a production cutoff nor real-model quality.
- Two frozen follow-up annotations expect the previous turn's hard filename filter. M-08 leaves those turns in KB scope, lowering the strict routing metrics even though the relevant evidence remains retrievable. The multi-document annotation for `compare-01` expects an unrestricted search, while M-08 uses both explicitly referenced files and retrieves both required sources. Development citation precision also falls from .7222 to .7105, and multi-document citation precision falls from .7500 to .6667. The existing citation heuristic still runs after generation on eligible context. Improving citation attribution belongs to M-09.
- Runtime low-score and missing-evidence abstention passed the boundary tests and the local browser flow. On the frozen corpus the neutral floor returned eligible positive-cosine evidence for all six unanswerable cases. The existing generator and citation heuristic produced zero clean abstentions in the two default dense runs.

The [retrieval scorecards](retrieval-scorecards.json) include split metrics, failed checks, configuration, repeat hashes, and latency. Both default dense repeats matched their first run's deterministic and source hashes. Each mode and ablation recorded zero violations across 54 cases and ten targeted probes. Additional local Atlas tests covered deleted, failed, stale and unpublished chunks and wrong-model, wrong-provider and wrong-dimension provenance.

The controlled comparison validates the candidate and frozen result hashes and permits only the declared retrieval experiment configuration. The dataset, engine, embedding and generation fixtures, scoring schema, case order, probes, category floors, and forbidden-content rules still go through the original M-07 comparator. The existing offline CI gate will reject the current candidate.

## PDF ingestion and compatibility

The independent PDF scorecard generated four PDFs with the existing test writer, parsed the PDFs through pypdf and compared the current chunker with the source from `47ca1d6`. Single-chunk seam Recall@3 improved from 0 to 1 with the expected page span 1–2. The three other cases retained Recall@3 of 1 and their expected page attribution. The false headers `HTTP 500`, `API KEY`, and `Q1 2025` stayed in the surrounding section. Tests also covered blank pages, independent sections, invalid overlaps, and forward progress at maximum valid overlap. [PDF chunking scorecard](chunking-scorecard.json)

The chunker carries unfinished text across consecutive pages and flushes at section changes, completed sentences at page edges, and gaps in extracted pages. New chunks store optional `page_start` and `page_end` and set the legacy `page` field to their first content page. The existing citation formatter still reads `page`. Existing document and chunk IDs, texts, embedding vectors, page fields, and persisted chat citations need no rewrite or backfill.

### Migration and rollback

1. Keep the existing vector index, registry indexes, and M-03/M-04 migration state. The only application schema addition is the two optional fields on newly ingested chunks. If a database has a custom validator that enumerates allowed chunk fields, permit the two integer fields as optional before accepting new ingestion.
2. The separate [BM25 search index specification](../../../infra/atlas/m08_bm25_eval_index.json) is provisioned by the ablation runner inside a disposable Atlas Local database. Dense application retrieval does not depend on that index. The runner removes the disposable database on exit.
3. For an application rollback, drain ingestion writers using the existing registry procedure and restore the M-07 code. Keep the new chunks, page metadata, and existing search indexes. M-07 reads their original fields and ignores the two optional fields. Clear `RETRIEVAL_MIN_SCORE` if it was set for M-08. An experimental BM25 index can be dropped independently if it was provisioned outside the disposable database. Re-embedding and citation rewrites are unnecessary.

## Reproduce locally

Run from `backend/` in the existing project environment. Use numeric loopback MongoDB on port 27028, Atlas Local on 27029, and the synthetic backend settings from the local test suite or CI. Disable dotenv loading for regressions and set `M03_ATLAS_LOCAL_URI=mongodb://127.0.0.1:27029/?directConnection=true`. The evaluation runner itself creates and drops its own local databases and uses synthetic providers.

```bash
python -m pytest tests -q -rs
python -m unittest verify_security.py
python -m tests.e2e_browser.run_m08_chromium
python -m tests.e2e_browser.run_m04_chromium
python -m tests.e2e_browser.run_m05_chromium
python -m tests.evals.m08_chunking --json /tmp/m08-chunking.json

for score in 0.5 0.53 0.55 0.58 0.60; do
  python -m tests.evals.m08 --mode offline --split dev --min-score "$score" --json "/tmp/m08-dev-$score.json"
done
for mode in offline atlas; do
  for variant in dense bm25 rrf; do
    python -m tests.evals.m08 --mode "$mode" --variant "$variant" --json "/tmp/m08-$mode-$variant.json"
  done
  python -m tests.evals.m08 --mode "$mode" --min-score 0.53 --json "/tmp/m08-$mode-dense-synthetic.json"
done
```

Acceptance comparisons write a scorecard before returning exit 1 when any frozen gate fails. Full scorecards include individual rankings and gate reasons. Compare the deterministic hashes with the checked-in scorecards to verify reproduction independently of latency.

## Verification record

- Local CachyOS backend passed 226 modular and 178 legacy tests with no skips. Frontend passed 114 tests, ESLint and the production build. This preserves all 488 baseline tests and adds 30 M-08 cases.
- Local Chromium passed the M-04 upload, delete and replay checks, the M-05 chat persistence and citation checks, and the M-08 two-page upload, grounded answer, citation-free score abstention and reload checks.
- SHA-256 checks matched the frozen files byte for byte.

| Frozen file | SHA-256 |
| --- | --- |
| `backend/tests/evals/corpus/v1.json` | `93c9de3757d7fba1b28b64064fbf49caa35a4f70e1fb0c1e6c2cc5a15e1f82c1` |
| `baseline-offline.json` | `f971efcd672a3317a57d1722c606f2b93a8c10957c56269f788c2648f9f6d659` |
| `baseline-atlas.json` | `24c93f48c164b00118066d42051a9fb6801ddf14e72c7e541ee722357a6c218c` |

- The complete patch excludes the audit directory and patch artifacts. It applies to a clean archive of `47ca1d6` with strict whitespace checks. Every patched path matches the workspace byte for byte. `git diff HEAD --check` passes.
