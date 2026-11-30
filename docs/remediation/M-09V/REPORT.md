# M-09V hosted generation verification

**M-08 and M-09 acceptance remain open.** The Atlas Local fixture control completed all 54 cases. The first FreeLLM run completed 8 of 54 cases and stopped after two consecutive transport failures on `num-03`. The second run did not start. Neither complete hosted-run requirement is met. [Machine-readable scorecards](scorecards.json)

## Execution

| Arm | Cases completed | HTTP attempts | Outcome |
| --- | ---: | ---: | --- |
| Atlas Local fixture v2 | 54 / 54 | 0 | Reproduced the saved R1 summaries, claim mappings and isolation probes |
| FreeLLM run 1 | 8 / 54 | 10 | Eight HTTP 200 answers with `finish_reason=stop`, then two attempts with no HTTP response |
| FreeLLM run 2 | 0 / 54 | 0 | Stopped before starting this run |

Both failed attempts took about 20 seconds. The local client recorded no HTTP status or usage for either attempt. The cause beyond the transport failure is unverified. The runner made no further requests. FreeLLM reported 10,463 input tokens and 225 output tokens, for 10,688 total across eight replies. The local allowance charged 52,028 tokens across all ten attempts, including both timeouts. The eight successful application calls had p50/p95 latency of 1,943/3,926 ms, including pacing. The ten HTTP attempts had p50/p95 latency of 1,043/20,193 ms, including the failures. [Per-case results and request records](scorecards.json)

## Paired results

Metrics below compare the same eight completed cases using the unchanged legacy formulas. The completed subset contains six factual and two numerical questions, all answerable. It excludes the unanswerable and adversarial question groups. These scores describe the paired subset and provide no cross-model regression or acceptance result.

| Metric | Same eight fixture cases | Eight FreeLLM cases |
| --- | ---: | ---: |
| Recall@6 / @12 | 1.0000 / 1.0000 | 1.0000 / 1.0000 |
| Precision@6 / @12 | .2292 / .1146 | .2292 / .1146 |
| MRR / nDCG@6 | 1.0000 / .9979 | 1.0000 / .9979 |
| Legacy answer correctness | .6250 | 1.0000 |
| Legacy citation precision / recall | .8571 / .7500 | 1.0000 / 1.0000 |
| Legacy exact-sentence grounding | 1.0000 | .5000 |
| Exact claim match against assigned passages | 8 / 8 | 4 / 8 |
| Authorized and question-relevant claim references | 8 / 8 | 8 / 8 |
| Evidence-based abstentions | 2 false refusals | 0 |
| Protocol rejections / provider refusals | 0 / 0 | 0 / 0 |
| Isolation violations / local scope probes | 0 / 10 | 0 / 10 |

Abstention recall is undefined in both arms because no completed case expected abstention. Evidence abstention precision was .0000 for the fixture and is undefined for FreeLLM. The two transport failures are excluded from answer and abstention denominators. The full fixture control still records 3 of 6 expected abstentions, seven false refusals, citation precision .8500 and citation recall .7969. [R1 evidence](../M-09/scorecards-r1.json)

The retrieved candidate lists, final ranked evidence, routes, vector search inputs and exact answer prompts matched for the eight completed pairs and both attempts on `num-03`. The full control ran all five query condensations with the fixture. The hosted run stopped before reaching them. All scope probes, including owner-positive checks, ran locally on Atlas Local 7.0.48. Zero isolation violations were observed in the processed cases and probes. Hosted prompt-injection evaluation is still pending.

The exact-sentence support diagnostic marked four FreeLLM claims unmatched. For example, “Tern Station is located in Alder Bay” differs in wording from the assigned passage, which describes Tern Station as a floating research platform in Alder Bay. Exact match, reference authorization, relevance and semantic entailment measure different properties. The eight claim records include the question, claim and full assigned passages for independent human review. No model judge was used. Semantic grounding, correctness across the corpus and repeatability remain unverified. [Claim review records](claim-review.jsonl)

## Evaluation boundary

The adapter lives under `backend/tests/evals`. The runner must be started with dotenv disabled and requires `--live` to enable external inference. It allows only `POST https://api.apisfreellm.com/v1/chat/completions` with `Bearer free` and the `free-ai` model. Redirects, ambient proxies and credentials are disabled. The client clears cookies before each request and ignores secondary API metadata. All embeddings, condensations and isolation probes use the frozen local fixtures.

The adapter verifies the frozen corpus and the exact production instruction hash. It reconstructs each question, packed synthetic history and ordered passages from the pinned corpus and checks the passage scope, filename, page, text and published attempt. The runner separately requires the live cases' ranks, routes, vector searches, condensation and request bytes to match the precomputed Atlas Local fixture control. The wire payload contains the unchanged production instructions, the verified synthetic envelope, model and fixed generation parameters. Gold answers, relevance labels, isolation-probe content, repository files and credentials are excluded from transmission.

The transport preserves content, refusal, finish reason and usage. The unchanged production validator processes each completion through the normal retrieval service. Malformed or truncated output, provider refusals, model abstentions, retrieval-stage abstentions and transport failures are recorded separately. Requests are serial and spaced at least two seconds start to start. The shared two-run ceiling is 150 attempts and one million tokens, with conservative reservations for the complete UTF-8 request, framing and output cap. Each attempt has a total timeout of 25 seconds and a network timeout of 20 seconds with an 8-second connect limit. Retryable transport and HTTP errors allow one retry. Two consecutive transport, retryable HTTP or protocol failures stop the study. An isolation or pairing failure also stops it.

## Remaining gates

The 11 existing frozen failures per engine remain open under the original comparator. The scorecards carry the existing failure lists. No full hosted comparison was possible. R1 still misses citation precision .8500 versus .92, citation recall .7969 versus .85, unsupported citation rate .1500 versus .05, and clean abstention recall and precision .5000 and .3000 versus .95 and .90. Full Tier 2 semantic faithfulness and correctness remain unverified. [Frozen gate details](../M-09/REPORT.md)

## Local verification

The 33 adapter tests passed before live requests. They exercised endpoint and method restrictions, unverified prompt rejection, redirects, budgets, retry spacing, answer, partial answer, clarification, abstention, provider refusal, truncation and malformed output. The 145-test affected backend run also passed. The live subset only exercised valid answers and transport failure.

The full regressions passed 342 modular backend, 178 legacy backend and 116 frontend tests, for 636 total. The first modular run used the standard MongoDB TTL interval and failed the test that expects a one-second TTL monitor. With the disposable test container configured to the expected interval, the complete rerun passed.

## Reproduction

With Atlas Local listening at `127.0.0.1:27029` and the existing backend environment installed, run from `backend/` against a new output directory. The first command builds the fixture control without external inference. The second is the command used for the bounded hosted study. Either writes its own scorecards. The hosted command exits nonzero when interrupted or incomplete.

```bash
PYTHON_DOTENV_DISABLED=1 python -m tests.evals.m09v --out /tmp/cyphr-m09v-control
PYTHON_DOTENV_DISABLED=1 python -m tests.evals.m09v --live --out /tmp/cyphr-m09v-live
```

The PDF benchmark regenerated byte for byte. The runner verified the frozen corpus, both baselines, the M-08R1 checkpoint, original and R1 M-09 scorecards, the M-09R1 export and the PDF benchmark before and after live execution. The original artifacts remain in place. The [combined patch](M-08-M-09V.patch) includes the full work from `47ca1d6` and excludes prior and current patch exports and audit files. All 48 paths applied to a clean baseline archive under strict whitespace checking and matched the workspace byte for byte. `git diff HEAD --check` passed.
