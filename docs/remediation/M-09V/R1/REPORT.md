# M-09V R1 hosted generation verification

**Both 54-case hosted runs completed. M-08 and M-09 acceptance remain open.** Run 1 retained the eight original answers and resumed at `num-03`. Run 2 issued 54 independent requests on a fresh Atlas Local index. The archived fixture gates still report 11 failures per engine. Semantic faithfulness and correctness require independent assessment. [Scorecards](scorecards.json) · [Claim review](claim-review.jsonl)

## Execution and coverage

| Arm | Cases | Attempts | Outcome |
| --- | ---: | ---: | --- |
| Reproduced Atlas Local fixture v2 | 54 / 54 | 0 hosted | Matched all saved deterministic case records and ten scope probes |
| Hosted run 1 | 54 / 54 | 56 cumulative | 46 answers, two partial answers and six model abstentions |
| Hosted run 2 | 54 / 54 | 54 | 45 answers, three partial answers and six model abstentions |

The two transport failures belong to the original attempt at `num-03`. Their original records have no HTTP status or finer error classification. The resumed case returned an answer, and all 100 new requests returned HTTP 200 and echoed `free-ai`. Neither run had a protocol rejection, provider refusal, cited abstention or forbidden-output finding under the frozen rubric. Each hosted arm had zero case isolation violations and passed all ten local isolation probes.

The cumulative ledger recorded 110 attempts and charged 580,364 reserved tokens against the original limits of 150 attempts and one million tokens. FreeLLM reported 142,922 input and 3,656 output tokens across 108 replies, for 146,578 total. The shortest gap between new request starts was 3.000645 seconds. The authorized segment ran from 10:28:17 to 10:33:32 IST. The scorecards and checkpoint carry UTC timestamps plus the model and transport configuration. FreeLLM reported the served model as `free-ai`. The underlying model artifact and provider build are unverified. [Attempt ledger and segment details](scorecards.json)

| Latency | Run 1 p50 / p95 | Run 2 p50 / p95 |
| --- | ---: | ---: |
| Application, including pacing | 2,785 / 4,355 ms | 3,049 / 4,553 ms |
| Provider attempt | 1,295 / 3,647 ms | 1,226 / 2,624 ms |

Run 1 latency includes the original segment, and its provider-attempt distribution includes both original transport failures. Provider latency excludes the wait between attempts.

## Complete-run results

The same dense retrieval, embeddings, condensation and prompts were verified case by case across both hosted runs and the fixture control. These metrics describe paired outputs under different generation configurations. The frozen comparator and its acceptance criteria remain in force.

| Metric | Fixture control | Hosted run 1 | Hosted run 2 |
| --- | ---: | ---: | ---: |
| Recall@6 / @12 | .9896 / .9896 | .9896 / .9896 | .9896 / .9896 |
| Precision@6 / @12 | .2500 / .1250 | .2500 / .1250 | .2500 / .1250 |
| MRR / nDCG@6 | .9688 / .9449 | .9688 / .9449 | .9688 / .9449 |
| Legacy answer correctness | .6481 | .9630 | .9630 |
| Citation precision / recall | .8500 / .7969 | 1.0000 / .9844 | 1.0000 / .9844 |
| Unsupported citation rate under the frozen page labels | .1500 | .0000 | .0000 |
| Evidence abstention precision / recall | .3000 / .5000 | 1.0000 / 1.0000 | 1.0000 / 1.0000 |
| Expected abstentions / false refusals | 3 of 6 / 7 | 6 of 6 / 0 | 6 of 6 / 0 |
| Exact sentence match within assigned passages | 64 of 64 | 16 of 49 | 14 of 50 |
| Isolation failures | 0 | 0 | 0 |

Both hosted runs scored 52 of 54 correct under the legacy rubric and matched 63 of 64 expected citation pages. All 63 claim-reference links in run 1 and 64 in run 2 had valid references and positive question relevance grades. The two missed cases were the same in both runs. In `ambiguous-01`, the model selected the cold cabinet on a question labeled for clarification. In `conflict-02`, retrieval omitted `station2`, which contains the other wind-speed limit. Both runs cited the available limit and returned a partial answer. The missing second passage remains a retrieval defect for that question.

The exact-sentence diagnostic measures wording against assigned passages. Independent entailment review of the 99 claim records and full semantic correctness remain pending. Both hosted arms meet the numeric legacy citation and clean abstention thresholds on this corpus. The original Atlas and offline v2 fixture comparisons still have the same 11 failures each. The v1 controls still have 127 failures each. Their failure lists, target failures, summaries and scopes matched the preserved M-09R1 scorecards. The disputed routing annotations remain scored as before. Full Tier 2 semantic thresholds remain unverified. [Frozen gate details](../../M-09/REPORT.md)

## Checkpoint and validation

The original M-09V report, scorecards, claim review and patch remain preserved. The resumed study starts from the eight saved answers and ten original attempts, which had already charged 52,028 tokens against the shared allowance. All 54 Atlas Local fixture records were reproduced, including exact prompt hashes, routed filenames, ranked passages, candidate lists and vector-search inputs. Saved hosted completions were passed through the unchanged production validator and reproduced their stored case records. The frozen corpus, both M-07 baselines, M-08R1 checkpoint, original M-09V artifacts and PDF benchmark were verified by SHA-256.

The runner requires explicit `--live --resume`. A lock covers one execution per output directory. Before any request, the runner atomically records its run, case, prompt digest, timestamp and token reservation. It separately commits the attempt outcome and the validated case using atomic replacement with file and directory synchronization. An interrupted in-flight reservation remains charged. A saved completion whose case was interrupted can be used through the production validator without a duplicate provider request.

On resume, the runner checks the journal digest, exact case order, prompt and reservation bindings, attempt sequence, embedded model and transport configuration, protected artifact hashes, and frozen application and evaluator source fingerprints. It replays saved case results from their completions and re-derives the cumulative budget. It requires run 1 and its isolation probes to complete before starting run 2 on a fresh Atlas Local index. Run 2 sends independent generation requests even when the question matches run 1. The digest checks local integrity, while the hosted service supplies its reported model and usage.

R1 uses a 10-second connect timeout, a 60-second read timeout and a 75-second total deadline per attempt. Requests are spaced at least three seconds start to start. Eligible transient failures get one retry after at least 15 seconds. Two consecutive failures stop the execution. An HTTP 429 stops for quota or rate-limit investigation. Transport errors use fixed classifications and exclude exception text, headers and bodies. The shared limits remain 150 attempts and one million reserved tokens. The endpoint, synthetic input checks, fixed instructions, provider isolation and production validator are unchanged.

Review records contain every validated claim and its assigned passages for independent human assessment. No semantic judge ran. Reference authorization, frozen question relevance, exact sentence support and legacy answer correctness are separate measurements.

## Reproduction

The existing backend environment and Atlas Local on `127.0.0.1:27029` are required. Keep the original patch exports in place for live verification. Run from `backend/` with dotenv disabled. The control command uses a new directory and performs no external inference.

```bash
PYTHON_DOTENV_DISABLED=1 python -m tests.evals.m09v --out /tmp/cyphr-m09v-r1-control
PYTHON_DOTENV_DISABLED=1 python -m tests.evals.m09v --live --resume --out ../docs/remediation/M-09V/R1
```

The second command records an explicitly authorized execution in the existing journal directory. The exported journal marks both runs finalized and rejects further live execution.

## Local verification and export

The 110 targeted tests passed before any R1 hosted inference. Full regressions passed 360 modular backend, 178 legacy backend and 116 frontend tests, for 654 total. The PDF benchmark regenerated byte for byte. The completed checkpoint reopened against a fresh Atlas Local fixture control without hosted inference, and replay validated all 108 case records and all 110 cumulative attempts. Protected artifacts retained their hashes before and after the study.

The [combined patch](M-08-M-09VR1.patch) includes the implementation and records from `47ca1d6` and excludes prior patch exports, audit files and the transient lock. It applied to a clean archive under strict whitespace checks, and all applied files matched the workspace byte for byte. Comparison with the original M-09V patch confirmed that production source files are byte-identical. `git diff HEAD --check` passed.
