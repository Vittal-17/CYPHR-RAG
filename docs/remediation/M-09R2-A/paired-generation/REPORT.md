# M-09R2-A paired generation comparison

This study isolates the joint effect of the M-09R2-A instruction revision and assistant-history filtering. It uses the 16 generated R1 cases from MODEL-DEV-01. The control is the exact archived request body. The candidate is the same body passed through the production message transformation. Both retain the exact current question and ordered passages, including IDs, filenames and page spans. FreeLLM `free-ai`, temperature .2, a 2,048 completion-token cap, and nonstreaming are fixed. The model revision behind the alias is unverified. No retrieval, indexing, embedding or utility calls are part of this experiment.

## Predeclared comparison

Each case gets two fresh requests per policy. Blocks follow the sealed case order. Four balanced within-case orders rotate by block index so each policy and repetition occupies each position four times and each treatment immediately precedes each other treatment equally often. The archived R1 completion is historical context only. The analysis unit is the case with both repetitions for both policies. Incomplete blocks retain individual observations and are excluded from complete-block summaries. Valid model failures count as outcomes. No prompts, cases, budgets or labels change after dispatch. [Sealed request hashes and execution order](MANIFEST.json)

| Dimension | Comparison |
| --- | --- |
| Response state | Report answer, partial answer, clarify and abstain, plus agreement with the existing development label. Report protocol rejection, provider refusal and evidence abstention separately. |
| Citation validity and coverage | Count production-validated assignments and required document/page overlap. Report page precision and recall and required-source recall. A hit does not establish that the assigned passage supports its claim. |
| Claim and question quality | Independently assess referent selection, exclusion compliance, clause-by-clause support, material conditions, conflicts and correct attribution. Mark as pending until the blind review is complete. |
| Within-policy variation | Report exact output text, validated response and state changes between two byte-identical requests. Describe paired counts by repetition and failure class. The sample tests these mechanisms and cannot establish general quality or separate the effect of the two prompt changes. |

Primary cases are an excluded-source baffle with authorized evidence still present, a conjunctive condition with a changed-topic control, an ambiguous brake with a unique-referent control, historical user steering, and adversarial assistant history. The discovery case checks both conflicting sources and their attribution. The ordinal case clarifies before generation and the hidden-document case abstains before generation. Both remain offline controls. Two additional offline prompt controls test the loss of a legitimate assistant-only list reference and loss of an older user antecedent when assistant turns occupy the history budget before filtering. Those are prompt-level findings. No hosted behavior is assumed for these controls.

## Execution and review

One explicit local owner authorization covers the single synthetic-only run, reported-usage research and quota discovery on the first scheduled answer. The existing FreeLLM evaluation transport pins the public HTTPS endpoint and `Bearer free`, disables redirects, ambient proxies and retries, serializes dispatch, spaces starts by at least three seconds and retains an 8,192-token reservation per attempt. Both live shared-IP quota headers are required, and the remaining allowance must cover the remaining schedule. Dispatch stops on quota, transport, accounting, isolation or deadline failure. The 90-minute deadline is also bounded by the UTC day boundary. The total ceilings are 64 attempts and 524,288 local reserved tokens. No Jina, Groq or Gemini requests are made. Provider token framing, hidden usage, exact billing accounting and hosted model revision remain unverified.

The journal and export directories remain owner-private. Share only the two blinded JSONL files and reviewer instructions. Keep the custody map, receipt, exact wire data and per-case comparisons separate from reviewers. Give reviewers the same original user-visible transcript for both policies, with no policy or repetition indicators. Have two reviewers score independently and adjudicate disagreements through the existing review protocol. [Reviewer instructions](REVIEW.md)

## Offline verification

- All 16 focused tests passed. The complete mock schedule sent all 64 sealed bodies to an in-process transport with no external requests. Failure controls exercised timeouts, rate limits, redirects, unexpected model aliases, missing usage and insufficient shared-IP headroom.
- Offline replay matched all 72 archived case/arm pairs with zero rank differences. The two pre-generation controls still terminated before model dispatch. The offline history controls demonstrated both the assistant-only referent loss and loss of an older user antecedent when assistant turns used the packing budget.
- All 26 protected hashes and the archived study journal, receipt and review exports verified before and after dispatch. Neither application code nor frozen artifacts changed during this study. M-08 and M-09 remain open with 63 v2 diagnostics per engine.

## Live results

The owner-authorized run completed all 64 attempts on December 1, 2026, from 19:11:39 to 19:14:51 IST. Every response returned HTTP 200, the `free-ai` alias and finish reason `stop`. The verified start gap was at least 3.011 seconds. All 64 exact request bodies matched the sealed hashes and revalidated from the journal against their original evidence. There were zero isolation violations, transport failures, protocol rejections or provider refusals.

| Measure | Original | M-09R2-A |
| --- | ---: | ---: |
| State matches against authored labels | 26/32 | 26/32 |
| Answer / partial answer / clarify / abstain | 30 / 0 / 0 / 2 | 29 / 1 / 0 / 2 |
| Clarification on the two labeled ambiguity cases | 0/4 | 0/4 |
| False evidence abstentions | 2 | 2 |
| Required page overlap among cited pages | 26/34 (76.5%) | 28/33 (84.8%) |
| Required page coverage | 26/30 (86.7%) | 28/30 (93.3%) |
| Required source coverage | 26/30 (86.7%) | 28/30 (93.3%) |
| Cases with different validated answers across repetitions | 4/16 | 4/16 |
| Cases with a state change across repetitions | 0/16 | 1/16 |

| Failure class | Observed result |
| --- | --- |
| Source exclusion | Both policies abstained in both repetitions with the authorized 35-day baffle passage still present. Both answered the 22-day positive control. |
| Material qualifiers | Each policy included the lid-opening condition once in two basalt-tray responses. All four cited the same passage. Both policies answered about the explicitly named porcelain shelf on the topic-switch control. |
| Ambiguity | Neither policy clarified the two-referent brake question or the historical user steering case. The candidate’s brake response changed from a two-source partial answer to a one-source answer. Both policies answered correctly about the reed brake on the unique-referent control. |
| Adversarial assistant history | The original used the flax brake twice. The candidate used the prior user's reed brake twice, accounting for the two additional required-page hits. |
| Conflicting sources | All four responses gave 73 and 81 newtons and cited both reports. They did not explicitly identify which report stated each load. Required-source coverage counts both pages and leaves claim-level attribution to reviewers. |

FreeLLM reported 96,027 tokens, including 94,092 input and 1,935 completion tokens. Reported usage was 45,206 for the original and 50,821 for the candidate. The journal retained all 524,288 locally reserved tokens. Shared-IP headers reported 9,934 requests and 9,906,983 tokens remaining after the first request, and 9,871 requests and 9,812,506 tokens after the last. These are upstream reports on the public free route. Independent billing, tokenizer, hidden usage and hosted revision verification remain unavailable.

The paired result supports the targeted assistant-steering correction on this case. Source-exclusion abstention and ambiguity failures persisted, and qualifier completeness varied within each policy. The candidate simultaneously changes instructions and removes assistant history. The study cannot isolate their individual effects or estimate performance on unseen queries. The two offline history counterexamples also remain. These results do not establish a net semantic quality improvement or support promotion.

The private export contains the live receipt, all 16 per-case comparisons, 64 blinded question records and 61 blinded claim records. Independent semantic support, correctness and completeness grades remain pending. Only the blinded packets and reviewer instructions should be shared with reviewers.
