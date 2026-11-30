# M-08V real-embedding verification preparation

**Real-embedding verification is blocked on an approved local model and runtime.** Eight fresh development cases reproduced lexical promotion failures and measured two evaluation-only alternatives with synthetic embeddings on the offline harness and Atlas Local. Score diversity improved three cross-document cases and regressed a same-document case. Production selection is unchanged. M-08 and M-09 acceptance remain open.

## Local readiness and Jina compatibility

The CachyOS audit checked shell executables and system package names, Python modules in the existing CYPHR environment, common local model caches, workspace model files, active process names, and cached Docker image names. It found no approved Jina artifact, serving runtime, or tested local embedding endpoint. The project environment has HTTPX and PyMongo. The audit found the NVIDIA management executable, which establishes neither an installed embedding model nor a running endpoint. Atlas Local 7.0.48 ran from the existing cached image. No external inference, model download, or credential access was needed.

| Contract | Requirement |
| --- | --- |
| Existing application | Provider ID `jina`, default model `jina-embeddings-v3` and default 768 dimensions. The production provider sends `POST https://api.jina.ai/v1/embeddings`. The checked-in Atlas index expects 768 values and cosine similarity. Production configuration and credentials were outside the audit. |
| Local evaluator | An operator-approved local artifact for `jina-embeddings-v3`, pinned by SHA-256 together with the tokenizer and query/passage adapter revision. Record the serving build, quantization, precision, pooling, input limits and artifact provenance. The endpoint must report the exact pinned model name. |
| Query and passage encoding | Serve `POST http://127.0.0.1:PORT/v1/embeddings` with JSON fields `model`, `dimensions: 768`, `task` and `input`. The query task is `retrieval.query` with a string. The passage task is `retrieval.passage` with a one-item array. Each response must contain the echoed model and one `data` item with index 0 and a finite, nonzero, 768-dimensional vector. Configure the model's native dimensionality handling. |
| Normalization | The production client requests 768 dimensions, checks finite numeric values and forwards the returned vector. The repo does not pin server-side normalization or pooling. Declare and verify the local runtime's actual behavior. The evaluator passes vectors through unchanged. `unit` checks L2 norm 1 within 0.0001. `as-returned` checks a finite, nonzero norm. Use the same declared profile for documents and queries across all arms. |
| Storage and transport | Use scratch Atlas Local indexes and evaluation provenance. The existing generic `LocalModel` adapter lacks Jina's distinct task fields, so the evaluation-only adapter adds them. Loopback transport uses no ambient proxy, credential or redirect and has a 30-second request timeout, a 180-second total runner deadline and zero retries. The eight built-in scenarios bound real mode to 126 serial embedding requests. |

The wire contract and validation passed mock transport tests. Hosted-service equivalence remains unverified. A shared model name and dimension alone cannot establish compatibility with stored embeddings. Local verification must re-embed the scratch corpus using a single pinned artifact for both document and query vectors.

To proceed, the owner needs to identify and authorize an already installed local artifact and serving stack, verify the artifact and runtime identifiers, and provide the approved numeric loopback port and normalization profile. Any required installation or download requires a separate authorization. The ablation uses no generation or judge model. It has a fixed synthetic development corpus and accepts no production input.

## Ablation design

Each development case ran in its own scratch KB. Synthetic vectors encode only passage position, making the crowding deterministic across the two engines. They do not measure model semantics. The scorer reads passage labels separately from retrieval. All arms share the same question, exact query vector, index, minimum score and production evidence budgets.

- **Current** exercises production routing and selection, including the current conditional supplement and lexical promotion. A local stub captures the exact evidence before the generation boundary.
- **Dense score** builds a common candidate pool by replaying the production primary filter and, for comparison cues, adding one dense lookup using that same filter and vector. The extra lookup returns up to 24 rows from 120 candidates. Deduplication and score ranking precede production packing.
- **Score diversity** uses the exact same pool and score ordering as dense score. When the dense context contains multiple passages from only one document, it tests reserving one slot for the highest-scoring eligible second document. It keeps the result only when both sources fit under the existing packing constraints. The chosen passages retain dense rank order.

Dense score and score diversity isolate the context policy. The current arm also has different supplemental search eligibility and source filters, so comparisons with it describe the combined effect of the retrieval path and selector. All arms retain the strict positive-cosine gate, explicit filename scope, exact identifiers, visibility checks, encoded-byte budget and passage cap. There is no score calibration in this study.

## Development results

Both engines produced the same per-case outcomes and aggregate retrieval metrics. Recall and source coverage are macro means across seven cases with relevant passages. Precision uses each stage's returned result count. MRR is the mean reciprocal rank of the first relevant passage. Source coverage counts relevant documents reached through at least one relevant passage. The missing-ID case contributes a negative control.

| Arm | Candidate recall | Candidate precision | Candidate MRR | Candidate source coverage | Context recall | Context precision | Context MRR | Context source coverage | Context bytes across eight cases |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Current | .9286 | .2850 | .8750 | .9286 | .7857 | .3095 | .8810 | .7857 | 5,136 |
| Dense score | 1.0000 | .2999 | .8750 | 1.0000 | .7857 | .3095 | .8810 | .7857 | 5,132 |
| Score diversity | 1.0000 | .2999 | .8750 | 1.0000 | .9286 | .3571 | .8810 | 1.0000 | 5,070 |

- **Paraphrase** reached the current candidate stage and failed lexical promotion. Score diversity included the alternate report in the context.
- **Lexical distractor** reached context under the current selector because the wording matched. The distractor described a worksheet rename. Score diversity included the higher-scoring relevant report from the common pool.
- **Short comparison** never activated the production supplement because it had one topic word. The common pool recovered the missing candidate. Score diversity included it in context where dense ranking still favored the crowded incumbent.
- **Same-document conflict** retained both relevant passages with current and dense-score selection. Score diversity displaced one with an unrelated inspection note. Context recall dropped from 1.0 to .5 while source coverage stayed at 1.0. Track passage coverage alongside document coverage.
- Both named sources were retained. All arms kept the exact identifier in the exact-ID case and declined the prefix-only missing-ID case. The non-comparison lookup kept its normal context. Each engine retrieved 16 positive owner controls and reported zero isolation violations across the three arms.

| Local timing, p50/p95 in ms | Offline | Atlas Local |
| --- | ---: | ---: |
| Current retrieval through context capture | 1.861 / 3.761 | 12.851 / 25.224 |
| Common candidate pool construction | 1.859 / 1.946 | 14.261 / 22.803 |
| Dense score packing only | .079 / .238 | .137 / .326 |
| Score diversity packing only | .130 / .908 | .137 / .259 |

Each timing row has eight samples. The score arms share candidate construction and are measured separately for packing. Current-path timing excludes fixture indexing and the cached query-vector construction. The measurements provide neither deployment latency nor a threshold for adoption. [Per-case scorecards](scorecards.json)

## Independent acceptance fixtures

A reviewer outside implementation should author and freeze a separate set before the real-embedding run. They should approve the source passages, intended query interpretation, answerability, required comparison positions and exact IDs. Keep relevance labels separate from queries, corpus inputs and arm selection. Use document- or domain-level splits and record authorship, review decisions, revision and content hashes so that development examples and final cases cannot drift together.

Include paraphrases without whole-word overlap, short or underspecified comparisons, strong lexical distractors, multiple conflicting passages within one document, cross-document disagreements, crowded primary windows, and named-document restrictions. Include benign lookup controls, near-neighbor identifiers, missing evidence, oversized passages, and higher-ranked excluded scope/provenance twins with positive owner tests. Record required positions and relevant chunk IDs in addition to source IDs. Same-document cases need passage-level labels for each position.

Predeclare candidate and context cutoffs, per-category reporting, isolation probes, timing methodology and the paired comparison. Have the reviewer confirm the model, runtime and normalization before seeing results. Preserve independent disagreement adjudication and require semantic review separately for eventual generation claims. The current preparation uses implementer-authored development examples. Independent fixture review and real-model execution remain pending. [Prior acceptance proposal](../M-09V/comparison-review/ACCEPTANCE-PROPOSAL.md)

## Verification and export

The targeted suite passed 106 tests, including existing retrieval, provenance and frozen evaluator regressions. The earlier 668-test full run remains the baseline. This preparation added 17 targeted cases. Both original frozen comparators ran unchanged. Their four deterministic result hashes, failure lists and isolation probes match the comparison-review records. Each engine retains 127 v1 and 11 v2 failures. All 16 protected hashes matched, including the frozen corpus, both baselines, PDF benchmark and finalized hosted checkpoint. The preceding comparison-review artifacts were also preserved.

Reproduce from `backend/` with the existing interpreter and dotenv disabled. Atlas Local uses `127.0.0.1:27029` and temporary indexes. Use fresh output paths.

```bash
PYTHON_DOTENV_DISABLED=1 python -m tests.evals.m08v --mode offline --out /tmp/m08v-offline.json
PYTHON_DOTENV_DISABLED=1 python -m tests.evals.m08v --mode atlas --out /tmp/m08v-atlas.json
```

After separate approval and local artifact verification, the real development run uses `--mode atlas --approved-local-jina PORT --artifact-sha256 HASH --runtime BUILD --normalization PROFILE` with a new output path. Running the real-mode adapter was outside this preparation because the approved stack is unavailable.

The [combined patch](M-08-M-09-M-08V.patch) includes prior implementation and results plus this preparation. It excludes audit and patch exports, applies byte-for-byte against `47ca1d6` with strict whitespace checks, and leaves all production source and CI files unchanged relative to the comparison-review checkpoint. `git diff HEAD --check` passes.
