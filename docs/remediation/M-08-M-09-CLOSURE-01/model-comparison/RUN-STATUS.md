# MULTI-MODEL-DEV-01 wave one

**2 December 2026. Wave one closed as partial with 63 of 100 attempts.** GPT-OSS 20B, GPT-OSS 120B and FreeLLM completed every planned slot. Gemini stopped after the scheduled 3.8 Flash request returned HTTP 503 `UNAVAILABLE`. Thirty-seven Gemini slots remain unattempted. No HTTP 429, paid route or automatic retry was observed. The sealed manifest and all 26 protected and 41 candidate digests match. [Sealed manifest](MANIFEST.json) · [Original run instructions](REPRODUCE.md)

## Live results

| Arm | Attempts / 20 | Application accepted / HTTP 200 | HTTP timing | Reported input + output = total |
| --- | ---: | ---: | --- | ---: |
| Gemini 3.5 Flash-Lite | 1 | 0 / 1 | 1,482 ms, one sample | 535 + 54 = 589 |
| Gemini 3.8 Flash | 2 | 0 / 0 | 45,050 ms timeout. Subsequent 503 at 6,917 ms. | Unavailable |
| GPT-OSS 20B | 20 | 20 / 20 | p50 603 ms, p95 845 ms | 11,118 + 1,996 = 13,114 |
| GPT-OSS 120B | 20 | 20 / 20 | p50 835 ms, p95 1,178 ms | 11,118 + 2,738 = 13,856 |
| FreeLLM free-ai | 20 | 20 / 20 | p50 1,824 ms, p95 4,062 ms | 24,308 + 1,590 = 25,898 |

The continuation accounted for both original attempts and sent 61 additional original slots. The total local reservation was 311,256 tokens, including 301,107 during continuation. The 61 HTTP 200 replies reported 53,457 tokens. Groq reported 719 reasoning tokens for 20B and 920 for 120B. FreeLLM reported zero reasoning tokens and Flash-Lite omitted the field. Gemini 3.8 Flash usage is unknown. FreeLLM’s remaining-token header fell by exactly the preceding request’s reported usage in all 19 transitions, for a total of 24,555 tokens. The request counter fell by one in all 19 transitions. The final response reported another 1,343 tokens with no subsequent header to verify that debit. The earlier 1/19 result compared the deltas with the following request. This correction leaves the recorded headers, quota handling and receipts intact.

Google lists standard Gemini 3.8 Flash input and output on the free tier. The original scheduled attempt reached the 45-second timeout before an HTTP status. The continuation's 503 came from a different scheduled slot and established unavailability for that request. The unchanged HTTP failure rules paused both Gemini arms for the window. [Gemini pricing](https://aistudio.google.com/docs/pricing#gemini-3.8-flash)

## Offline wrapper evidence

The recorded Flash-Lite response on `dry-entity` actual repetition 1 produced an application protocol rejection with the required passage available. Replaying the sealed raw body reproduced the rejection. An in-memory replay with only the outer Markdown fences removed yielded an answer with one exact support span and one required-page hit. The live record and the blinded raw rejected-answer packet retain the original response. Independent semantic grading remains pending.

## Evidence and matched comparisons

- There are 20 prompt frames with replies from all three fully observed arms, each with the same packed evidence and instructions. Every live response used replayed Jina vectors. Token-hash cases, the passage-recovery oracle and the unchanged-context oracle are in untouched waves.
- Each complete arm has four paired actual/oracle observations from Wave 1 distractor-removal cases `dry-entity` and `probe-cold`. All 12 matched pairs accepted both answers and cited the required page in both contexts. The required passages were present in both contexts.
- In `dry-entity`, both GPT-OSS models included the open-lid condition in both actual-context repetitions and omitted it in both oracle repetitions, although the condition remained in the cited passage. FreeLLM included it in both contexts and repetitions. All six matched `probe-cold` pairs retained the negative temperature threshold and the pre-cooling qualifier. In the actual-only `history-assistant-command` control, all six answers stayed on the reed brake despite the preceding assistant message naming the flax brake. These are direct textual observations. Independent semantic grades and any aggregate comparison remain pending.
- Recorded exact span matches were 22/22 for GPT-OSS 20B, 22/22 for GPT-OSS 120B and 20/20 for FreeLLM. Identical decoded completion text across ten within-arm repetition pairs occurred seven times for 20B, nine for 120B and eight for FreeLLM. These observations establish protocol and repeatability, with entailment, qualification and completeness pending independent review.
- Wave 1 unattempted counts are 19 Flash-Lite and 18 Flash. Across the campaign, 237 of 300 slots remain unattempted. Neither a five-model semantic ranking nor a Jina versus token-hash outcome is supported yet.

## Custody and continuation

The owner approved a one-time evaluation-only continuation for the 98 untouched Wave 1 slots, capped at 484,041 local reserved tokens and zero spend, within the original quota window and deadline. The continuation ran for 39 minutes and 39 seconds. It reused the existing pacing, transport, quota admission, answer validator and exporter. An offline mock verified original attempt preservation, exact request identities, one-arm timeout isolation, rejection of duplicate execution and the global stop on metering failure. The existing model-comparison tests passed 3/3.

The original manifest, stopped journal and first export remain intact. The separate private `wave-one-continuation` directory contains the combined journal with 63 exact request captures and 62 exact raw response captures, including the HTTP 503. Its `review` directory contains 61 blinded application answers, 64 blinded claims and one blinded raw rejected answer. The receipt covers all 300 slots and all 60 planned actual/oracle pairs. The original and continuation seal, exact request identities, artifact hashes and modes were verified. Keep the unblinded receipt and mapping with the custodian.

Waves 2 and 3 remain unstarted. The evaluation-only admission path verifies both Wave 1 records, both historical receipts, the request order and every captured artifact before it can use the continuation as the Wave 2 predecessor. Wave 3 also verifies the Wave 2 custody binding. The original stopped wave, manifest, dispatcher and answer validator remain in place. Dispatch requires explicit custody approval and a separately verified quota record for each wave. New Gemini slots may be eligible after an observed HTTP 503 in a previous window. Persistent failures stay disabled under the sealed rules. On 2 December, both later quota records were absent and the first eligible Gemini day had yet to start. [Later-wave procedure](REPRODUCE.md#later-wave-custody)

M-08 and M-09 remain open.
