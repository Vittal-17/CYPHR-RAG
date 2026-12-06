# Local execution and independent review

## Offline

From the repository root on CachyOS, use the existing local environment. The prepare command reconstructs the approved candidate, archived development vector and utility inputs, actual retrieval traces, oracle contexts and exact generation request digests.

```bash
cd backend
eval_python=/home/vittal/Projects/CYPHR-RAG/ragenv/bin/python
env -i PATH="$PATH" PYTHON_DOTENV_DISABLED=1 "$eval_python" \
  -m tests.evals.m09_model_comparison prepare
env -i PATH="$PATH" PYTHON_DOTENV_DISABLED=1 "$eval_python" \
  -m pytest tests/test_m09_model_comparison.py tests/test_m09r2b_generation.py \
  tests/test_m09_chat_answers.py tests/test_m08r2a_routing.py -q
```

## Owner-controlled dispatch

One explicit approval must cover the exact manifest and all three bounded execution windows. The private sibling directory `/home/vittal/Projects/CYPHR-RAG/.m09-model-comparison-private` is mode 0700. In that directory, use `allowance-1.json`, `allowance-2.json` and `allowance-3.json` with mode 0600. Record `wave`, `manifest_sha256`, `approval_utc`, `approval_expiry_utc` and `providers`. The first and last approval timestamps stay identical for the whole campaign with an interval of up to 72 hours. Use ISO 8601 UTC for timestamps.

For `providers.gemini`, `providers.groq` and `providers.freellm`, use the following fields.

| Field | Value |
| --- | --- |
| `scope` | `free-project`, `free-organization` or `same-public-ip`, respectively |
| `free_only`, `no_paid_overage`, `shared_usage_accounted_for`, `model_and_shared_limits_checked` | `true` only after actual verification. Use the most restrictive applicable ceiling across per-model and shared quotas. Keep other consumers out of the wave or reserve headroom for them. |
| `rpm`, `tpm`, `input_tpm`, `output_tpm` | Current applicable values. RPM is required. Use null for an absent rate dimension. Gemini requires known input TPM. |
| `requests_remaining`, `total_tokens_remaining` | Verified remaining capacity for the wave. Use a conservative shared projection across daily, remaining credit and other cumulative token dimensions. If a provider has no daily token cap, document that fact in owner notes and use the scheduled local token allocation. FreeLLM records nulls because its first scheduled answer verifies shared headroom. |
| `valid_from_utc`, `valid_until_utc` | Verified provider quota window. Each later wave starts in a distinct normal window. Check current availability and reserve before opening the wave. |

Use dedicated free-tier evaluation credentials via local environment variables `GEMINI_EVAL_API_KEY` and `GROQ_EVAL_API_KEY`. The credentials should never be pasted into chat, the manifest or a journal. Keep the same project, organization, keys and public egress across the campaign. The normal application and its provider policy are unchanged.

After authorization, from `backend/`, pass both the approved manifest digest and the exact current wave. A wave's existing journal prevents redispatch. Incomplete waves are preserved. The CLI needs TLS access only to the three pinned provider destinations.

```bash
approved_manifest=ad9dda95cc578060ae255307127cc3e335ce27b4fb4513c03893dcd2cf7f0186
PYTHON_DOTENV_DISABLED=1 "$eval_python" -m tests.evals.m09_model_comparison \
  live --wave "$current_wave" --authorize "$approved_manifest"
```

## Later-wave custody

For this campaign, Wave 1’s original stopped journal stays in its original path. Its independently sealed continuation supplies the actual completed prefix for later admission. Verify both Wave 1 seals and receipts offline with the evaluation-only adapter.

```bash
env -i PATH="$PATH" PYTHON_DOTENV_DISABLED=1 "$eval_python" \
  -m tests.evals.m09_later_waves verify
```

After explicit owner approval of the continuation seal, verify the free-only scope and quotas for each wave in the same Gemini project, Groq organization and FreeLLM egress. Gemini needs at least 20 requests for each arm and 40 across the project. Groq needs at least 20 per arm, 40 across the organization and the conservative shared token reserve. Use the original `allowance-1.json` authorization timestamps in `allowance-2.json` and `allowance-3.json`. Record the verified provider windows, available balances and limits using the fields above. Keep account evidence private. The following numbers are admission requirements, with provider metering and the existing rolling limits applied separately.

| Wave | Earliest based on Gemini and FreeLLM day boundaries, IST | Gemini project reserve | Groq organization reserve | FreeLLM same-IP reserve |
| --- | --- | ---: | ---: | ---: |
| 2 | 3 December 2026, 13:30 | 40 requests, 184,224 tokens | 40 requests, 185,704 tokens | 20 requests, 91,382 tokens |
| 3 | 4 December 2026, 13:30 | 40 requests, 177,720 tokens | 40 requests, 179,200 tokens | 20 requests, 88,130 tokens |

Confirm Groq’s current daily headroom separately. Its captured token header measures the minute balance. The first scheduled FreeLLM response checks shared-IP capacity in each eligible window. The original authorization expires 5 December 2026 at 17:26 IST. Wave 3 requires an eligible closed Wave 2 and a new verified window for each provider. [Gemini project limits and reset](https://aistudio.google.com/docs/rate-limits) · [Groq quota scope and headers](https://console.groq.com/docs/rate-limits)

When the current window is verified, bind the command to the exact owner-approved allowance file. The two local `.eval-key` files stay in the original private directory. The dispatcher writes new Wave 2 or 3 journals alongside the original stopped journal. All 37 missed Wave 1 slots stay unattempted. The prior Gemini 503 permits only new slots in a verified new window. Persistent provider failures and existing transport and quota stops still apply.

```bash
study_dir=/home/vittal/Projects/CYPHR-RAG/.m09-model-comparison-private
approved_custody=52f60f6470a87ac3114ee76362281d325dcbe2c65d850c552036ff3f023c8b1b
read -r allowance_sha _ < <(sha256sum -- "$study_dir/allowance-$current_wave.json")
env -i PATH="$PATH" PYTHON_DOTENV_DISABLED=1 "$eval_python" \
  -m tests.evals.m09_later_waves live --wave "$current_wave" \
  --approve-custody "$approved_custody" --allowance-sha256 "$allowance_sha"
```

After a later wave closes, use the adapted entry point with the existing blinded exporter. It creates a new private `review-waves-1-2` or `review-waves-1-3` under `wave-one-continuation` and preserves earlier packets. The single-wave export remains the review source until a later journal exists.

```bash
env -i PATH="$PATH" PYTHON_DOTENV_DISABLED=1 "$eval_python" \
  -m tests.evals.m09_later_waves export
```

## Export and handoff

Run the existing paired-style exporter after the authorized campaign using a fresh private child output directory. The optional `--review-out` path must be inside a private owner-controlled directory. Keep one stable export for each independent handoff.

```bash
env -i PATH="$PATH" PYTHON_DOTENV_DISABLED=1 "$eval_python" \
  -m tests.evals.m09_model_comparison export
```

The private output includes the verified wave seals, all planned slots, case-level actual/oracle pairs, latency and usage summaries, per-trial outcomes and hashed review artifacts. Raw response bodies and sealed transport artifacts stay in the three wave journals.

Send the blinded question and claim packets to each assigned reviewer after the owner releases them. Apply the existing independent review instructions. For the optional rejected-answer packet, judge the underlying raw reply against the supplied passages even when parsing failed. Keep the raw semantic judgment separate from the user-visible answer grade. Use opaque IDs and retain independent reasoning and original judgments. The custodian alone keeps the model map, opposite-arm linkages, attempted-order information and raw transport journal. Providers may self-identify within an answer. Report that exposure if it occurs. Only unblind after independent grading is fixed. Preserve the original acceptance packets in their separate custody workflow. [Paired reviewer instructions](../../M-09R2-A/paired-generation/REVIEW.md) · [Existing acceptance handoff](../qualification/REVIEW-HANDOFF.md)
