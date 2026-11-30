# M-09 citation validation and prompt boundaries

**M-08 and M-09 acceptance remain open after M-09R1.** Both fixture engines still report 11 frozen failures, citation precision .8500 against .92, and clean abstention recall .5000 against .95. M-09R1 closes the swapped-citation scoring defect. Tier 2 results are unavailable.

The implementation is based on `47ca1d6` on `feat/enterprise-rag-modernization`. The complete M-08R1 checkpoint and its report and scorecards remain byte-identical. [M-08R1 checkpoint](../M-08/M-08R1.patch) · [M-08 report](../M-08/REPORT.md)

## R1 claim attribution

Before R1, two correct factual statements with two swapped authorized page citations scored 1.0 on answer correctness, grounding, citation precision and citation recall. Those historical metrics grade the answer text and the set of cited or retrieved pages independently. The regression now shows the same 1.0 on all four legacy metrics and 0 of 2 fully supported claims on the new attribution metric. The correctly mapped control scores 2 of 2. Tests also cover a partially supported compound claim, a claim supported jointly by two assigned passages, unsupported text pointing to a valid relevant passage, and a fully supported but irrelevant statement.

The validator preserves each immutable claim block and its ordered evidence IDs in the internal answer. The evaluator resolves those IDs to the exact authorized passages sent in the answer prompt and checks page and chunk provenance. The API payload, persistence and replay format carry the same rendered answers and citation snapshots. The R1 diagnostics report four independent quantities.

- **Reference validity** is the fraction of claim-reference links with verified authorization and provenance.
- **Question relevance** is the fraction of valid links with a positive frozen question relevance grade. The grade belongs to the question and passage pair and is also recorded per link.
- **Claim support** grades a claim only against its assigned passages. The fixture check compares normalized sentences and reports supported, partial and unsupported blocks. The Tier 2 path asks a judge to decompose one validated block at a time and grade every atomic assertion using only that block’s assigned passages. It reports both atomic grounding and whole-block support.
- **Answer correctness** grades whether the answer satisfies the question. A correctly attributed statement can still fail to answer it.

Both engines produced the same v2 attribution diagnostics on all 54 cases. All 64 claim-reference links were valid. Of those, 57 (89.06%) pointed to a passage with a positive question relevance grade. All 64 claims matched an assigned passage exactly. The scripted generator copies sentences and supplies their own evidence IDs, so this measures the fixture path. A separate mock-HTTP test sends the swapped citations through the same local adapter, production validator and Tier 2 rubric dispatch, and checks that the judge receives only the wrongly assigned passage for each claim. Semantic support remains a quality measurement, separate from the production validator's reference checks. [R1 scorecards](scorecards-r1.json)

The local adapter now forwards `refusal`, `finish_reason`, and missing or mistyped content to the production validator. The evaluator records protocol rejection, provider refusal, retrieval insufficiency and declared model abstention separately. Request limits and unavailable documents have their own reasons. Every failure path still uses the same citation-free fallback response. The evidence-abstention diagnostic counts only retrieval insufficiency and declared model abstention. All 54 v1 fallback responses were protocol rejections, giving 0 of 6 evidence abstentions despite the legacy recall of 1.0. V2 recorded ten declared abstentions, of which three were expected and seven were false refusals. Provider refusal was exercised with synthetic transport. Neither frozen arm produced one.

The R1 comparisons used the unchanged original comparator. Both arms preserved the original configuration, overall and category metrics, isolation probes, frozen failure lists and absolute runner results in both engines. All 54 v2 scored outputs, routes, ranks and citations matched the saved M-09 case results. The separate R1 scorecard contains per-claim assignments, abstention reasons, and the complete frozen failure lists. The 11 v2 failures are enumerated below. The absolute targets still fail for citation precision (.8500 versus ≥ .92), citation recall (.7969 versus ≥ .85), unsupported citation rate (.1500 versus ≤ .05), clean abstention recall (.5000 versus ≥ .95) and precision (.3000 versus ≥ .90). The runner's existing target set and equations remain in force. Tier 2 atomic faithfulness ≥ .95 and semantic correctness ≥ .88 remain unverified.

The swapped-reference blind spot and the adapter’s loss of refusal and truncation metadata were evaluator defects. The remaining frozen citation failures include wrong excerpt selection and missing expected citations when the scripted extractor supplies an incomplete answer or refuses. The extractor can copy a true, supported sentence that fails to answer the question. The held-out routing discrepancies remain the disputed annotations described below. The frozen results do not establish whether a real model can solve these cases, or whether a retrieval change is warranted.

## Tier 2 local readiness

The evaluator exercises `RetrievalService.generate_chat_response(structured=True)` and its production completion validator. It uses the real Atlas vector-search path and synthetic corpus. It replaces the external provider client with a loopback-only OpenAI-compatible adapter and runs the judge after validation. Transport tests exercise this call path with mock HTTP, including valid-but-swapped references, truncation, missing content, provider refusals and invalid judge responses. A missing or malformed judge assessment stops the evaluation. One judge response is required for each claim block. The judge can still overlook an assertion or misjudge entailment, so review results against human-checked positives, partial support and contradictions, and compare repeat runs before taking a Tier 2 acceptance decision.

An approved local stack requires all of the following.

- Atlas Local listening at `127.0.0.1:27029`. The evaluator creates and drops its own temporary databases, builds the vector index at the declared embedding dimension, and confirms both authorized and intentionally excluded synthetic chunks are indexed.
- An already installed embedding artifact exposed via `POST /v1/embeddings`. It must return finite, nonzero vectors of the declared length from 1 to 4096. The exact same pinned embedding model serves documents and queries.
- An already installed generation artifact exposed via `POST /v1/chat/completions`, supporting system and user roles, temperature 0.2 for generation and 0 for query condensation, and `max_completion_tokens` of 2048 for answers and 64 for condensation. Its context window must fit the application’s encoded input limit of 48,000 bytes plus chat framing and output, according to the actual tokenizer. The generation server returns M-09 JSON in `message.content`, upstream refusals in `message.refusal` and the provider termination reason in `finish_reason`.
- An already installed judge artifact on a chat completions endpoint supporting `response_format={"type":"json_object"}`, temperature 0 and a fixed nonnegative seed. It needs context for the correctness rubric and for each claim plus its assigned passages. The evaluator makes one correctness call per case and one entailment call per validated claim block. Each HTTP request has a 30-second timeout and the full run has a 30-minute deadline.
- A local JSON config with exactly `embedding`, `generation`, and `judge`. Each entry specifies numeric loopback `port` (1024–65535), `model` (the exact name echoed by the local endpoint), `artifact_sha256` (64 lowercase hex characters from the approved local artifact), and `runtime` (the precise serving build and quantization). Embedding also specifies `dimensions`; judge also specifies `seed`. Confirm the artifact hashes and serving parameters locally. The runner checks reported model names and config shape. Artifact hashes and runtime details are operator declarations. The adapter disables ambient credentials, proxies and redirects. [Config example](../M-07/REPORT.md)

Run from `backend/` with the project environment after verifying those local prerequisites.

```bash
PYTHON_DOTENV_DISABLED=1 python -m tests.evals.run_eval run --mode atlas-model \
  --model-config /tmp/cyphr-approved-local-models.json \
  --json /tmp/cyphr-tier2.json --markdown /tmp/cyphr-tier2.md
```

Inspect the semantic and isolation results in the scorecard. A successful runner exit confirms execution and the isolation check. Semantic acceptance depends on the reported targets, judge calibration, and reproducibility. Fixture and semantic runs have different evaluation configurations.

No approved model config or serving stack was present on this CachyOS host. The real-model command was not run. Model quality, latency, runtime compliance and semantic acceptance are unavailable. The local MongoDB and Atlas Local tests used disposable containers from existing images, with loopback listeners only.

## Response contract and persistence

- The server assigns answer-local `C1`, `C2`, and subsequent IDs in bounded evidence order, after retrieval applies user, KB, embedding provenance, READY state, published-attempt, and document filters. A citation snapshots `id`, `doc_id`, `chunk_id`, `filename`, `page_start`, `page_end`, and a snippet of up to 320 characters. Single-page legacy chunks use their stored `page`. A legacy chunk without `chunk_id` can use its MongoDB `_id`. A row missing valid scope, document identity, or page provenance stays out of the prompt and citation map.
- Each `answer` or `partial_answer` completion supplies one or more plain-text claim blocks and a nonempty list of authorized IDs per block. The server inserts inline `[C#]` markers and returns only referenced citations in first-use order. It adds a fixed insufficiency notice for partial answers. `abstain` and `clarify` accept only the state field and use server-authored copy with an empty citation array. Exact conversation recap requests use scoped user turns and server-authored quotation without document citations.
- Invalid JSON, duplicate fields, unexpected content in citation-free states, missing evidence, duplicate or unknown IDs, fabricated citation metadata, and model-authored inline markers fail closed as a citation-free abstention. Provider refusals also return the fixed abstention. The previous prose refusal classifier and both automatic source heuristics are removed. Conjunctions, colons, and dashes no longer change whether a factual block needs attribution. A valid ID establishes reference authorization and provenance. Semantic support remains a separate check.
- Generation, query condensation and automatic titles use fixed system messages. Their data is serialized in a user-role JSON envelope with escaped markup delimiters. Filenames and document text remain separate fields. History stays in data records, excludes incoming system-like role records, and removes prior server-generated citation markers from assistant text. The existing evidence and history limits apply to their encoded representations. Reasoning effort is requested only for the existing supported title model.
- `POST /chat` returns `response`, `state`, and `citations` alongside the existing chat fields. State and citations are saved with the assistant text in the same atomic conversation write as the user turn and receipt. Keyed replay reads the saved snapshot, including after a source chunk is removed. The frontend uses structured citations for new replies and shows the matching page span beside each ID. The historical parser still reads canonical saved PDF/page footers and leaves prose source lists without those annotations in the answer.

No index changes or data backfill are required for M-09. If a deployment defines a strict external validator for chat messages, allow optional assistant `state` and `citations` fields before writing structured turns. The M-08 schema additions and rollback remain documented in the M-08 report. When rolling back to M-08R1, retain the optional fields and saved text. The older client displays the inline markers as text. Restoring M-09 restores the structured source chips from the saved metadata.

## Routing and paired evaluation

An exact content identifier on the current turn takes precedence over implicit document affinity from an earlier user turn. Explicit current filenames, explicit caller targets, and clearly referential turns keep their existing supported routes. The regression uses a current code whose answer is in a different authorized file from the prior turn. Dense search remains the application path. BM25 and RRF remain evaluation-only.

The original v1 literal extractor and three frozen M-07 artifacts are unchanged. The evaluation reran the M-08R1 checkpoint with the original v1 fixture and comparator. On M-09, the v1 control presents the same extracted plaintext to the JSON validator. The v2 fixture uses the same extraction and answerability decisions and adds exact evidence IDs for copied claims. The v2 fixture receives the actual prompt passages and has no access to gold facts, relevance labels, or expected citations. Both M-09 arms use the same questions, embeddings, scope, ranks, source passages and extracted prose hashes. The M-08R1 and M-09 v2 scored prose also matched exactly on all 54 cases in both modes. The native v2 attribution comparison uses the original metric formulas, split and category floors, probes and forbidden-content checks with the declared protocol differences. Both v2 repeat runs matched the corresponding source and deterministic hashes. [Scorecards with configurations and failures](scorecards.json)

| Metric | M-07 frozen | M-08R1 replay | M-09 v2 | Target |
| --- | ---: | ---: | ---: | --- |
| Recall@6 / @12 | .9792 / .9792 | .9896 / .9896 | .9896 / .9896 | Recall@6 ≥ .85, met |
| Precision@6 / @12 | .2465 / .1233 | .2500 / .1250 | .2500 / .1250 | |
| MRR | .9583 offline, .9688 Atlas | .9688 | .9688 | ≥ .70, met |
| nDCG@6 / @12 | .9347 offline, .9394 Atlas | .9449 / .9449 | .9449 / .9449 | |
| Multi-document source coverage | .9444 | 1.0000 | 1.0000 | |
| Scripted answer correctness | .5926 | .6481 | .6481 | |
| Scripted exact-sentence grounding | 1.0000 | 1.0000 | 1.0000 | Tier 2 ≥ .95 unverified |
| Citation precision / recall | .7500 / .8906 | .7794 / .8281 | .8500 / .7969 | Precision ≥ .92, unmet |
| Unsupported citation rate | .2500 | .2206 | .1500 | |
| Clean abstention precision / recall | 0 / 0 | .3000 / .5000 | .3000 / .5000 | Recall ≥ .95, unmet |
| Cited abstention rate | 1.0000 | 0 | 0 | Zero, met |
| Isolation violations | 0 | 0 | 0 | Zero, met |

Both engines cleaned 3 of the 6 expected abstentions and falsely refused on 7 of 48 answerable or clarifiable cases. The remaining three unanswerable prompts elicited related factual excerpts that failed to answer the question. The v1 control rejected all 54 plaintext completions and recorded 48 false refusals. Its recall of 1.0 reflects protocol rejection and fails to demonstrate answerability. Each v1 arm recorded 127 frozen failures, enumerated in the scorecards. The compatible v2 citation precision gain comes from explicit excerpt attribution and removal of heuristic footers. The 1.0 scripted grounding score follows from copying the evidence text. No local generation or entailment judge was exercised, so real-model compliance, answerability, semantic faithfulness, and adversarial resistance remain unmeasured.

Application latency p50 / p95 was 2.591 / 3.236 ms offline and 6.750 / 8.247 ms on Atlas Local (MongoDB 7.0.48). Repeats measured 4.320 / 5.083 ms and 7.303 / 10.774 ms respectively. This is local fixture latency. All arms recorded zero violations in 54 cases and ten probes per engine. Probes included positive retrieval under the rightful scope for the same foreign-user and foreign-KB passages.

## Frozen failures

Both unchanged M-08R1 checkpoint comparisons still fail ten checks. The v2 multi-document development precision and unsupported-rate failures clear. The following 11 checks still fail against each original M-07 baseline.

| Split and group | Metric | Frozen | M-09 v2 |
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

The disputed annotations retain their original scores. `compare-01` names two files and the application retrieves both, while the annotation expects an unrestricted route. Its two required pages were retrieved. The extractor chose the handbook's muster location and a station description in place of the requested second fact. In `follow-05`, “its drill” can refer to the platform described in the preceding turn. Search remains at KB scope, still retrieves the gold evidence, and the annotation expects a hard file restriction. The extractor refused. The held-out `cite-04` case still retrieves the relevant page. The extractor chose two different facts, and M-09 drops a heuristic citation to a page that the answer never used. Answerability, retrieval-informed generation and selection of the exact supporting claims remain the unresolved quality gates.

## Local verification

R1 passed 77 targeted tests, including the real Atlas scope test. Full regressions passed 309 modular backend, 178 legacy backend and 116 frontend tests, with zero skips, for 603 total. The 20 new tests cover the attribution probes, local transport and invalid judge output. The synthetic provider stubs now supply explicit completion metadata where the SDK would supply it. The Chromium cross-page PDF citation, score abstention and replay flow passed on Atlas Local. Both database engines report MongoDB 7.0.48.

The original offline and Atlas comparisons each checked both protocols across 54 cases and ten probes per arm, with zero isolation failures. Each command exited 1 for the same frozen quality failures. R1 fixture application p50/p95 was 5.791/7.114 ms offline and 16.448/18.493 ms on Atlas Local for v2, measured alongside local regression work. The PDF benchmark output matched the preserved scorecard byte for byte. The frozen corpus, offline baseline, Atlas baseline, M-08R1 checkpoint and original M-09 scorecard matched their recorded hashes. [R1 scorecards](scorecards-r1.json)

The [combined R1 patch](M-08-M-09R1.patch) includes the full implementation from `47ca1d6` and excludes audit and patch artifacts. It was checked and applied to a clean baseline archive under strict whitespace checks. Each applied file matched the workspace byte for byte. `git diff HEAD --check` passed.

### Original M-09 verification

- The targeted backend run passed 87 cases. Full regressions passed 289 modular backend, 178 legacy backend, and 116 frontend tests with no skips, for 583 total. This retains all 542 baseline test cases. Assertions for the replaced heuristic now check explicit attribution, provenance, or rejection. Provider transport tests use synthetic HTTP stubs and preserve the existing scope and privacy checks.
- Frontend lint and production build passed. Local Chromium verified real PDF ingestion and a persisted pages 1–2 citation, score-stage abstention, and reload on Atlas Local. The independent M-05 browser flow passed historical source display, keyed replay, rename and deletion with local MongoDB.
- The separate PDF benchmark reproduced the M-08 scorecard byte for byte. The cross-page seam retains the 0-to-1 Recall@3 improvement and pages 1–2 attribution. The [M-08 PDF scorecard](../M-08/chunking-scorecard.json) has SHA-256 `3e45c8cc765ee2388a5830408b838f87fcd9b50018f3c0b97560c77a31286c03`.
- The [frozen corpus](../../../backend/tests/evals/corpus/v1.json) and the [offline](../M-07/baseline-offline.json) and [Atlas baselines](../M-07/baseline-atlas.json) matched their published SHA-256 values recorded in the scorecards. The preserved M-08R1 patch matches SHA-256 `abd1c954fc39c61e8a2b2825030500b6a9f3efc02b8dfe21fbad821376493f67`.
- The [combined M-08–M-09 patch](M-08-M-09.patch) excludes audit and patch artifacts. It applies to a clean archive of `47ca1d6` under strict whitespace checks. The patched paths match the workspace byte for byte. `git diff HEAD --check` passes.

## Reproduce locally

Run with the existing backend environment, synthetic provider settings, and dotenv disabled for tests. The normal MongoDB test instance uses numeric loopback port 27028. Atlas Local uses port 27029 and the test suite takes `M03_ATLAS_LOCAL_URI=mongodb://127.0.0.1:27029/?directConnection=true`. Evaluation creates and removes its own temporary databases. Run the commands below from `backend/`. Use `--split dev` for development. A final evaluation writes both JSON outputs and exits 1 for failed gates.

```bash
mkdir -p /tmp/cyphr-m09-final
python -m tests.evals.m09 --mode offline --out /tmp/cyphr-m09-final
python -m tests.evals.m09 --mode atlas --out /tmp/cyphr-m09-final
python -m tests.evals.m08_chunking --json /tmp/cyphr-m09-final/chunking.json
cmp /tmp/cyphr-m09-final/chunking.json ../docs/remediation/M-08/chunking-scorecard.json
python -m pytest tests -q -rs
python -m unittest verify_security.py
python -m tests.e2e_browser.run_m08_chromium
python -m tests.e2e_browser.run_m05_chromium
```

To reproduce the original checkpoint runs, apply `M-08R1.patch` to a temporary archive of `47ca1d6`. From its `backend/`, point `GIT_DIR` at the original repository metadata for commit provenance and run `python -m tests.evals.m08 --mode offline --json /tmp/checkpoint-offline.json` and the corresponding command for `--mode atlas`. The superseding fixture contract is used by the existing offline CI gate, which currently exits 1 locally on the reported quality failures.
