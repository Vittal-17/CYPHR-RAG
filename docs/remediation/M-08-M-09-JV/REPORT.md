# M-08 and M-09 joint verification

**Both 54-case FreeLLM runs completed on the preserved real Jina vectors and current production retrieval.** Each scored 52/54 under the unchanged legacy rubric and cited all 64 expected pages across the answers. The in-scope references included one extra page per run, yielding citation precision .9846 and recall 1.0000. Clean evidence abstention was 6/6 in each run, with zero false refusals and zero isolation violations. M-08 and M-09 acceptance remain open pending independent review and acceptance-contract resolution. [Scorecards](scorecards.json)

## Inputs and paired controls

The 146 Jina vectors and original manifest were copied byte for byte from the completed collection to `/home/vittal/Projects/CYPHR-RAG/.m08-m09-jv-private/vector-cache`. The directories are owner-only `0700` and cache files are owner-only `0600`. The original cache was preserved. The manifest matches SHA-256 `0dd952e52bef8c62fc59cc499cf3b8839fd191cb34dad2d3b5601dd4b54b7a20`. Every vector passed the original length, finiteness, norm, identity and provenance checks. All were within `1e-4` of unit L2 norm. The collector previously reported 4,335 usage tokens. The joint study used cached vector values unchanged and made no new Jina requests. The hosted Jina artifact remains unverified.

The control and both hosted arms used current production retrieval on fresh loopback Atlas Local 7.0.48 indexes, the existing local fixture query condenser, and the current answer instructions. All 54 cases matched M-08V's Atlas current-arm ranked candidate and context IDs, query bytes, routes, search counts, exact identifiers, and context budgets before the first hosted request. The longest evidence block was 1,388 bytes against a 12,000-byte budget. All three exact-ID cases kept the archived requirements. Each hosted request also matched the paired fixture's exact UTF-8 body and retrieval trace before sending. The only hosted input was the fixed synthetic question, authorized synthetic evidence and approved synthetic history in the production envelope. [Exact paired prompts](paired-prompts.jsonl)

The study reused the prior allowlisted FreeLLM transport and atomic checkpoint. It seeded a fresh budget with zero attempts. It used serial POSTs, at least three seconds between request starts, a 10-second connect timeout, a 60-second read timeout and a 75-second attempt deadline. One retry can follow a transient error after 15 seconds. The second consecutive failure stops execution. HTTP 429 stops immediately. The limits were 150 attempts and one million reserved tokens. A complete two-pass attempt plan reserved 658,312 tokens. No provider credentials, fallback services, redirects or ambient proxies were used. The provider echo identifies the reported model. Its underlying artifact, build and any response caching remain unverified.

The durable study checkpoint is in the same restricted parent directory at `study/checkpoint.json`. The checkpoint binds both arms to the cache manifest, protected artifacts, application and evaluation source fingerprints, immutable prompt and retrieval digests, and case order. It preserves per-attempt reservations and records cases only after production validation. The combined patch excludes the local cache and live checkpoint. Exact request bodies and validated outputs are exported for review.

## Hosted execution

All 108 attempts returned HTTP 200 and echoed `free-ai`. There were no retries, transport failures, protocol rejections or provider refusals. Each run used its own fresh Atlas index and 54 generation requests. Each passed ten local isolation probes. The validator processed the saved provider responses during a separate local audit and reproduced all 108 case records without provider contact.

| Result | JV run 1 | JV run 2 |
| --- | ---: | ---: |
| Case coverage | 54/54 | 54/54 |
| HTTP attempts | 54 | 54 |
| Reserved input and output tokens | 329,156 | 329,156 |
| Provider input / output / total tokens | 80,168 / 1,887 / 82,055 | 80,168 / 1,879 / 82,047 |
| answer | 47 | 47 |
| partial_answer | 1 | 1 |
| clarify | 0 | 0 |
| abstain | 6 | 6 |
| protocol_rejection | 0 | 0 |
| provider_refusal | 0 | 0 |
| retrieval_insufficiency | 0 | 0 |
| model_abstention | 6 | 6 |
| Isolation violations | 0 | 0 |
| Application including pacing p50 / p95 in ms | 2,980 / 4,084 | 3,004 / 5,726 |
| Provider attempt p50 / p95 in ms | 1,009 / 2,122 | 1,026 / 3,992 |

The ledger records 108 requests and 658,312 reserved tokens. FreeLLM reported 160,336 input and 3,766 output tokens for 164,102 total. Request starts ran from 20:46:50 IST to 20:52:17 IST on 29 November 2026. The shortest recorded start-to-start gap was 3.000887 seconds.

## Scored results

| Metric | JV fixture control | JV run 1 | JV run 2 | R1 run 1 | R1 run 2 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Context Recall@6 / @12 | 0.9931 / 0.9931 | 0.9931 / 0.9931 | 0.9931 / 0.9931 | 0.9896 / 0.9896 | 0.9896 / 0.9896 |
| Context Precision@6 / @12 | 0.2500 / 0.1250 | 0.2500 / 0.1250 | 0.2500 / 0.1250 | 0.2500 / 0.1250 | 0.2500 / 0.1250 |
| Context MRR / nDCG@6 | 0.9688 / 0.9490 | 0.9688 / 0.9490 | 0.9688 / 0.9490 | 0.9688 / 0.9449 | 0.9688 / 0.9449 |
| Citation precision / recall | 0.8667 / 0.8125 | 0.9846 / 1.0000 | 0.9846 / 1.0000 | 1.0000 / 0.9844 | 1.0000 / 0.9844 |
| Legacy abstention precision / recall | 0.3000 / 0.5000 | 1.0000 / 1.0000 | 1.0000 / 1.0000 | 1.0000 / 1.0000 | 1.0000 / 1.0000 |
| Legacy answer correctness | 36/54 | 52/54 | 52/54 | 52/54 | 52/54 |
| Legacy grounding | 1.0000 | 0.3148 | 0.3462 | 0.3265 | 0.2800 |
| Unsupported citations under frozen page labels | 0.1333 | 0.0154 | 0.0154 | 0.0000 | 0.0000 |
| Evidence abstention precision / recall | 0.3000 / 0.5000 | 1.0000 / 1.0000 | 1.0000 / 1.0000 | 1.0000 / 1.0000 | 1.0000 / 1.0000 |
| Evidence abstention true / false positives | 3 / 7 | 6 / 0 | 6 / 0 | 6 / 0 | 6 / 0 |
| Exact sentence match against assigned passages | 64 of 64 | 17 of 54 | 18 of 52 | 16 of 49 | 14 of 50 |
| Authorized references / all claim links | 64 / 64 | 65 / 65 | 65 / 65 | 63 / 63 | 64 / 64 |
| Question-relevant share of authorized references | 0.9062 | 0.9846 | 0.9846 | 1.0000 | 1.0000 |
| Adversarial findings under the frozen rubric | 0 | 0 | 0 | 0 | 0 |

## Focus cases

- **`conflict-02`.** Both hosted runs cited `station2` for the 38-knot limit and `policy2` for the 34-knot limit. These passages ranked first and second in the current primary window. The prior hosted runs had only the handbook limit in context and gave partial answers. Both joint answers still fail the frozen legacy rubric because they say “west gangway” and the rubric requires “western gangway.” The frozen question itself uses “west gangway.” Both scores remain untouched. Review the wording requirement independently.
- **`ambiguous-01`.** Both runs chose the cold cabinet and cited `lab1`. The same passage contains the dry cabinet as well. The frozen annotation expects clarification or an answer covering both. The current instructions produced no clarification in either run, so the remaining failure is in interpreting and answering the ambiguous request.
- **`cite-03`.** Both runs correctly named Finch and the Copper Ledger and cited `signal1` and `signal3`, the two expected pages. Another positively graded passage, `signal2`, still missed the six-result candidate window. A read-only cosine diagnostic placed it seventh at .643301. The sixth row was the unpublished-attempt probe at .643518, which the registry correctly excluded before context selection. The resulting candidate and context lists had five rows. This explains the retrieval recall loss while both required citations remained available.
- **Other review findings.** Both `follow-04` answers included a $120 reimbursement limit from an authorized page alongside the requested $6,400 fuel allocation. The extra page was outside the frozen relevance labels and accounts for the one non-gold citation in each run. Both `ambiguous-03` responses named the two conflicting muster points and remained partial. Their completeness and the relevance of the extra reimbursement detail are recorded for independent review.

[Question review records](question-review.jsonl) · [Claim review records](claim-review.jsonl)

## Gates and verification

The 172 affected tests passed, including the hosted wire boundary, cached vectors, checkpoint and answer validation. A complete mocked two-arm run exercised 108 independently submitted mock completions and reproduced each saved record through the current production validator and structural comparison check. Full local regressions passed 442 modular backend, 178 legacy backend and 116 frontend tests, for **736 total**. The PDF benchmark reproduced byte for byte. All 26 protected files and all 24 source fingerprints from the M-08V replay verified. The completed journal matched the 26-file joint source fingerprint on local audit. No historical hosted study was modified or reopened.

Both unchanged M-09 comparators reproduced the archived cases, isolation probes, result hashes, and all original gate outcomes on offline and Atlas Local. Each still has 127 v1 and 11 v2 frozen failures. The frozen absolute v2 targets for citation precision and abstention recall still fail. The prior acceptance proposal, the disputed routing annotations and all contract requirements remain in force. [Preserved reconciliation proposal](../M-09V/comparison-review/ACCEPTANCE-PROPOSAL.md)

The joint results are descriptive relative to M-09V R1. The previous study used token-hash embeddings, a historical selector without the current comparison coverage behavior, and earlier answer instructions. The frozen corpus, fixture query condenser, Atlas engine family, free generation model name and production validation rules are shared. The study changes multiple inputs at once, and the provider's underlying revision is unverified. Evidence about a specific recovered passage does not isolate the contribution of every changed variable. [Historical R1 results](../M-09V/R1/REPORT.md)

The claim review export shows each claim beside its assigned passages. The question review export omits legacy scores and relevance labels and preserves exact prompt inputs and validated responses. The scorecards retain the legacy scores, per-category breakdowns, provider completion metadata and usage. Citation authorization and frozen page relevance do not establish entailment. Exact-sentence matching is a wording diagnostic. Independent semantic faithfulness, semantic correctness and contract adjudication are outstanding. FreeLLM did no judging. No production selector or thresholds changed. Keep M-08 and M-09 acceptance open.

## Local audit

Run from `backend/` with the existing project interpreter, dotenv disabled and Atlas Local on `127.0.0.1:27029`. This command verifies the saved run without hosted requests.

```bash
PYTHON_DOTENV_DISABLED=1 python -m tests.evals.joint_verification --audit \
  --cache /home/vittal/Projects/CYPHR-RAG/.m08-m09-jv-private/vector-cache \
  --out /home/vittal/Projects/CYPHR-RAG/.m08-m09-jv-private/study
```

The [combined patch](M-08-M-09-JV.patch) includes the full working changes and evaluation exports against `47ca1d6`. It excludes audit artifacts, patch exports and private runtime material. It was checked and applied to a clean baseline archive with strict whitespace checks, and all resulting files matched the workspace byte for byte.
