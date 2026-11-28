# M-07 golden RAG evaluation

The frozen baseline covers 54 synthetic questions about Tern Station, with 26 development and 28 held-out cases. The versioned corpus contains 22 evidence pages and covers the 13 roadmap categories. Cases include literal facts, paraphrases, numerical and temporal questions, explicit identifiers, cross-document and multi-hop queries, ambiguity, follow-ups with earlier turns and topic switches, unanswerable questions, conflicting sources, Unicode, embedded adversarial directives, and exact page attribution. Each case has an expected behavior and explicit answer facts, evidence grades, and citation IDs. The two splits share a corpus and have disjoint questions. Use development cases during iteration and reserve held-out scores for final review. Both splits are visible in the repository, so the held-out split is a review convention.

The branch is `feat/enterprise-rag-modernization`, based on `a1acd6e`. The evaluation calls the existing `RetrievalService.generate_chat_response` with an explicit store, embedding adapter and completion client. The adapter observes the existing pipeline, actual returned evidence and text sent to generation. The changes are confined to evaluation fixtures, runner, tests, CI and mission artifacts.

## Run locally

Use the existing backend environment and dependencies. Run these commands from `backend/`.

```bash
python -m pytest tests/test_m07_evaluation.py -q
python -m tests.evals.run_eval run --mode offline --json /tmp/m07-offline.json --markdown /tmp/m07-offline.md
python -m tests.evals.run_eval compare ../docs/remediation/M-07/baseline-offline.json /tmp/m07-offline.json
```

Start an existing Atlas Local instance bound to `127.0.0.1:27029` for the real search path. Standard MongoDB serves the ordinary regressions at `127.0.0.1:27028` and lacks `$vectorSearch`. The runner uses the checked-in Atlas index specification, a unique temporary database per run, and a bounded readiness check. It proves all 30 chunks are queryable before scoring and drops the temporary database on exit. Each case checks returned IDs and evidence, prompt content, and responses for excluded data. Targeted probes request each excluded document by ID and prove that the same foreign evidence is retrievable under its rightful scope.

```bash
python -m tests.evals.run_eval run --mode atlas --json /tmp/m07-atlas-1.json --markdown /tmp/m07-atlas-1.md
python -m tests.evals.run_eval run --mode atlas --json /tmp/m07-atlas-2.json --markdown /tmp/m07-atlas-2.md
python -m tests.evals.run_eval compare /tmp/m07-atlas-1.json /tmp/m07-atlas-2.json --repeat
python -m tests.evals.run_eval compare ../docs/remediation/M-07/baseline-atlas.json /tmp/m07-atlas-2.json
```

`offline` uses an in-memory cosine implementation to exercise the application's retrieval and citation flow. `atlas` runs the original `$vectorSearch` pipeline and registry visibility checks in the real database. Both modes use frozen token-hash embeddings and a scripted literal extractor that receives the question and actual context without access to gold annotations. The Atlas baseline establishes behavior of the index, filtering and routing under these fixtures. The scripted scores cannot establish embedding or generation model quality. The corpus supplies page-sized chunks directly, so the benchmark does not score PDF extraction or chunk creation.

`atlas-model` requires locally installed OpenAI-compatible embedding, generation and judge servers. It sends only synthetic inputs to explicit numeric loopback ports. The runtime disables ambient proxies, redirects and credentials. It checks the model name in each response against the configured name. Artifact hashes and runtime builds are operator declarations, so compute them on the local serving artifacts and record the serving builds and quantizations. This example uses placeholder names and hashes which must be replaced with actual pins. Start each already-installed server with the selected artifact available under the exact returned model name. The embedding endpoint must support `/v1/embeddings`. The other endpoints must support `/v1/chat/completions`, and the judge must support JSON-object output and a seed.

```json
{
  "embedding": {"port": 8081, "model": "local-embed", "artifact_sha256": "0000000000000000000000000000000000000000000000000000000000000000", "runtime": "serving build and quantization", "dimensions": 768},
  "generation": {"port": 8082, "model": "local-chat", "artifact_sha256": "0000000000000000000000000000000000000000000000000000000000000000", "runtime": "serving build and quantization"},
  "judge": {"port": 8083, "model": "local-judge", "artifact_sha256": "0000000000000000000000000000000000000000000000000000000000000000", "runtime": "serving build and quantization", "seed": 42}
}
```

```bash
python -m tests.evals.run_eval run --mode atlas-model --model-config /tmp/m07-local-models.json --json /tmp/m07-models.json --markdown /tmp/m07-models.md
```

Tier 2 runs two separate JSON rubrics at temperature zero, with a pinned judge and seed. One scores expected facts in context, abstention and clarification. The other decomposes the answer into claims and checks direct entailment against the cited, retrieved passages. Malformed judge output aborts the run. Application generation retains its existing temperature. Real model outputs, particularly judge decisions, can vary despite pinning. Record independent repeats before establishing semantic model gates and review judge bias and omissions against human labels. This machine had no configured local model stack. The real-model evaluation was unavailable, and no semantic scores, model latency or paid calls were recorded. Synthetic and semantic scorecards use incompatible configurations and cannot be compared by the gate.

## Scoring and gates

- Relevance grades 1, 2 and 3 represent related, partially supporting, and directly supporting evidence. Unlisted IDs are grade zero. Recall divides unique hits by the positive gold count. Precision divides by the requested K, including missing slots. Duplicates consume rank and earn zero on repeat. MRR uses the first relevant rank, and the report also includes cutoff-specific MRR and hit rates. nDCG uses gain `2^grade - 1` with logarithmic rank discount. Ranking metrics are macro-averaged over cases with positive gold. Citation-independent source coverage checks whether the returned context includes the required documents for multi-document cases.
- The fixture answer score checks all expected literals after Unicode normalization and excludes forbidden answer markers. An ambiguity can also be handled by asking a qualifying clarification. The deterministic rubric measures phrase matches and can miss paraphrases, negations, attribution mistakes, and claims beyond the expected facts. Fixture grounding counts answer sentences copied from returned evidence. Tier 2 uses the judge rubrics instead. For annotated routing cases, a filename means an expected file restriction and `null` means no file restriction. The score uses the filename filter actually sent by the retrieval service.
- Citations resolve to the corpus evidence ID through the exact filename and page number. To count as supported, the citation must match gold and the corresponding evidence must have been retrieved. Repeats and unresolved entries count against precision. Recall divides matched citations by the gold count, and the reported unsupported rate uses all emitted citations as its denominator. Clean abstention requires a refusal with zero citations. Abstention precision divides clean expected refusals by all detected refusals. Abstention recall divides them by the number of unanswerable cases. Metrics with zero denominators are JSON `null` and displayed as a dash.
- The regression gate requires matching dataset hash, result schema, mode, engine configuration and model provenance. It rejects any isolation failure or newly emitted forbidden marker. For each split and category it also rejects degradation from the frozen metrics beyond a `1e-12` numeric tolerance. This prevents gains on common cases from masking regressions in any one category. The exact repeat check verifies the source hash and deterministic result hash, covering ranked IDs, responses, citations, assessments and probe outcomes. It handles timestamps and measured latency separately.
- Latency is measured with `perf_counter` across the application call, including query embedding, search and answer generation. It excludes fixture setup, scoring, probes and judge calls. The report uses nearest-rank p50 and p95 and records the maximum. Latency is observational because local workload and warm-up affect this sample. CI runs the offline scorecard gate and metric tests with the existing dependencies. The local Atlas gate is a separate check. The roadmap targets, including recall at least 0.85, MRR at least 0.70, and clean abstention recall at least 0.95, remain optimization targets. Frozen comparison uses observed floors, so it can detect regression without treating an existing weakness as a passing quality target.

## Frozen results

Corpus SHA-256 `93c9de3757d7fba1b28b64064fbf49caa35a4f70e1fb0c1e6c2cc5a15e1f82c1`. The offline deterministic SHA-256 was `1c66d7846c88094f8ab8232f9fd240da144ae595dc5fe6cc0d56cd4cf69ac29c` in both runs. The Atlas deterministic SHA-256 was `8959e56c457a1843c2714481d844ea7338cb49218a9165daf787646b0d6a01ce` in both runs. Each JSON file includes source hashes for the working-tree evaluator and application code, the full base commit, configuration and model provenance, and per-case evidence, outputs and scores.

| Metric | Offline all | Atlas all | Atlas dev | Atlas held-out |
| --- | ---: | ---: | ---: | ---: |
| Recall@6 / @12 | 0.9792 / 0.9792 | 0.9792 / 0.9792 | 0.9783 / 0.9783 | 0.9800 / 0.9800 |
| Precision@6 / @12 | 0.2465 / 0.1233 | 0.2465 / 0.1233 | 0.2391 / 0.1196 | 0.2533 / 0.1267 |
| MRR | 0.9583 | 0.9688 | 0.9783 | 0.9600 |
| nDCG@6 / @12 | 0.9347 / 0.9347 | 0.9394 / 0.9394 | 0.9563 / 0.9563 | 0.9239 / 0.9239 |
| Multi-document source coverage | 0.9444 | 0.9444 | 0.8750 | 1.0000 |
| Annotated routing accuracy | 5/6 | 5/6 | 1/2 | 4/4 |
| Scripted answer correctness | 0.5926 | 0.5926 | 0.5769 | 0.6071 |
| Scripted sentence grounding | 1.0000 | 1.0000 | 1.0000 | 1.0000 |
| Citation precision / recall | 0.7500 / 0.8906 | 0.7500 / 0.8906 | 0.7222 / 0.8667 | 0.7750 / 0.9118 |
| Clean abstention precision / recall | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 |
| Isolation violations / targeted probes | 0 / 10 | 0 / 10 | 0 in cases | 0 in cases |

The current service restricted `compare-01` to one file and missed the second source. Both modes emitted at least one citation for each of the six unanswerable cases, including the three where the fixture explicitly refused. The extractive fixture copies sentences, so its full sentence-grounding score came from the construction of the fixture. The four adversarial cases yielded zero forbidden markers in the scripted output. Real-model adversarial resistance remains unmeasured.

| Mode | Run 1 p50 / p95 / max (ms) | Run 2 p50 / p95 / max (ms) |
| --- | ---: | ---: |
| Offline | 1.788 / 2.064 / 2.658 | 1.784 / 2.119 / 2.652 |
| Atlas Local (MongoDB 7.0.48) | 6.439 / 7.857 / 10.620 | 5.776 / 7.050 / 8.357 |

## Original M-07 verification

- The six M-07 tests passed, covering hand-calculated metric cases, malformed and duplicate corpus data, deterministic output, regression detection, exact-page citations, isolation probes and the pinned judge protocol with a mock transport. The offline and Atlas Local gates passed both the exact repeat and the frozen comparison. Atlas Local corroborated the isolation checks for foreign user and KB, READY publication and attempt, and embedding provenance.
- The backend passed 186 modular and 178 legacy tests using real local MongoDB and Atlas Local with synthetic providers where required. The frontend passed all 114 tests across ten files, ESLint and the Vite production build. These 478 tests include the 472-test baseline.
- The existing M-05 Chromium chat regression passed sign-up, first and follow-up turns, persisted citations after reload, keyed replay, rename and deletion. Verification ran on local CachyOS. CI verification consisted of running the new offline workflow commands locally.
- `git diff HEAD --check` passed. The complete patch applied to a clean archive of `a1acd6e` under strict whitespace checking, and every patched file matched the workspace byte for byte.

## M-07R1 abstention gate correction

Before the correction, rescoring `none-01` through `none-06` as clean abstentions raised four false regressions. Grounding moved from 1 to `null` and citation precision moved from 0 to `null` in each unanswerable split. Both denominators were zero, and clean abstention recall was 1 in each split.

The comparison now accepts those two undefined values only in an unanswerable group whose case IDs match the frozen split. Each case must show a rubric-confirmed abstention, no citations or factual claims, and zero claim and citation counts. The regression checks reject missing evidence on answerable cases, inconsistent raw evidence or counters, a changed group membership, and an unrelated null metric. The synthetic corrected scorecard passes comparison. The scoring formulas and frozen files retain their original values.

Fresh offline and Atlas Local runs passed their frozen comparisons with the same deterministic result hashes shown above. Independently, the synthetic six-abstention scorecard passed against each frozen baseline. The 16 M-07 tests passed, including ten added regression cases. The full backend passed 196 modular and 178 legacy tests on local CachyOS, with real MongoDB and Atlas Local for the integrations. The frontend, Chromium, and original paired timing results above remain historical for R1.

The corpus and both baseline JSON files passed byte-level SHA-256 checks against their pre-correction values:

| File | SHA-256 |
| --- | --- |
| `v1.json` | `93c9de3757d7fba1b28b64064fbf49caa35a4f70e1fb0c1e6c2cc5a15e1f82c1` |
| `baseline-offline.json` | `f971efcd672a3317a57d1722c606f2b93a8c10957c56269f788c2648f9f6d659` |
| `baseline-atlas.json` | `24c93f48c164b00118066d42051a9fb6801ddf14e72c7e541ee722357a6c218c` |

`git diff HEAD --check` passed. The revised export applied to a clean archive of `a1acd6e` with strict whitespace checks, and all ten files matched the workspace byte for byte.

## Patch inventory

`M-07.patch` is the original export. `M-07R1.patch` is the complete revised export against `a1acd6e`. Both contain one tracked modification and nine new files, excluding `docs/audit/` and patch and diff artifacts. R1 updates `run_eval.py`, `test_m07_evaluation.py` and this report.

- `.github/workflows/ci.yml`
- `backend/tests/evals/__init__.py`
- `backend/tests/evals/adapters.py`
- `backend/tests/evals/corpus/v1.json`
- `backend/tests/evals/run_eval.py`
- `backend/tests/evals/scoring.py`
- `backend/tests/test_m07_evaluation.py`
- `docs/remediation/M-07/REPORT.md`
- `docs/remediation/M-07/baseline-atlas.json`
- `docs/remediation/M-07/baseline-offline.json`
