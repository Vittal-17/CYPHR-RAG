# MODEL-DEV-01 v3 · Unexecuted owner approval form

**Status: unsigned and unapproved.** This form authorizes no dispatch. Fill it only after independent review.

## Scope to approve

- [ ] I authorize one preflight run, with the exact eight sealed request bodies, at most 50,000 reserved tokens, zero spend and no retries, provider fallback, egress change or credential rotation.
- [ ] I reviewed the exact HTTPS destinations, the complete transmitted text, privacy and terms for each provider, and the fixed-free allowance and no-overage evidence for the test identities. The supplied evaluation data is synthetic. No repository code, production state, real documents or private records are in scope.
- [ ] I understand the test can stop incomplete, including on HTTP 429, invalid metadata, account reset or unverifiable counters. Uncertain attempts retain their reservations. This approval is for preflight only and starts no full-study run.

- Owner name and authority ____________________
- Decision date/time UTC ____________________
- Approval expiration UTC ____________________
- Independent review reference ____________________
- Reviewed manifest digest ____________________
- Owner public-key fingerprint ____________________
- One-time canonical private journal path ____________________

## Evidence to record before signing

| Item | Evidence reference and owner decision |
| --- | --- |
| Jina free evaluation key scope | Unexpired credit/standing, current available requests/tokens, rolling rate caps, absence of billing/top-up, expiry and other traffic. ___ |
| Groq free organization scope | Current remaining daily requests and tokens, exact RPM/TPM, both separate minute ceilings or proof none apply, reset, other traffic and no paid route. ___ |
| FreeLLM current public-IP scope | Same egress, UTC window, current remaining request and token headroom, coordinated consumers, expiry and independent privacy/terms review. Use only reviewed existing evidence. This package does not provide preliminary live-discovery calls. ___ |
| Every sealed request body | Conservative input and all-output token upper bounds tied to its exact SHA-256. Record the provider counter or documented/confirmed upper bound, including framing, special tokens and hidden completion reasoning wherever applicable. ___ |

If present-day allowance evidence or conservative meter bounds cannot be established, record **declined or deferred**. Approval of research uncertainty cannot supply missing metering, privacy or free-budget evidence.

## Residual research risks

Write an explicit disposition for each item. Continuation permits observing the declared capability only.

| Key | Disposition to supply |
| --- | --- |
| `synthetic_privacy_and_terms` | Identify the reviewed provider terms, logging/retention and processing evidence and accept the limited synthetic transfer. Document what remains unknown. ___ |
| `hosted_model_provenance` | Distinguish reported alias, documented support and observable wire counters from model artifact, quantization, deployment revision, exact tokenizer/template and hidden internals. Record any unresolved identity limits. ___ |
| `small_nonrepresentative_sample` | Confirm the probes measure mechanics and output observed in a single run. They supply no statistical conclusion about utility truncation, cost or answer quality across the sealed corpus. ___ |

## Machine record

After approval, install the reviewed raw Ed25519 public-key SHA-256 and canonical one-time journal path into the manifest trust fields. This creates a new reviewed manifest revision. Sign only after the revised phase and source pins are verified. The supplied trust fields are null.

The detached signature is 64 raw bytes over the UTF-8 canonical JSON approval document. The public key is 32 raw bytes. The signature uses the owner’s existing authorized signing process. Never store a private key or provider credential in the approval packet. Use `tests.evals.scoring.canonical` for the digest of the revised manifest object and the signature input, using sorted keys, compact separators and UTF-8. All timestamps below use ISO 8601 UTC.

| JSON field | Required value |
| --- | --- |
| `schema`, `scope`, `max_spend` | `cyphr-model-dev-v3-owner-preflight`, `preflight-only`, `0` |
| `owner`, `plan_sha256`, `journal_directory` | Named authorized owner, SHA-256 of canonical manifest JSON, pinned absolute journal destination under a private owner-controlled parent |
| `approved_utc`, `expires_utc` | Signed approval timestamps |
| `risk_disposition` | Object with the three named entries above and nonempty decisions |
| `meter_bounds` | Object keyed by every probe ID. Each record has `body_sha256`, `input_bound`, `all_output_bound`, `source` and `evidence_sha256`. Accepted sources are `provider_exact_counter`, `provider_documented_upper_bound` and `provider_confirmed_upper_bound`. Success requires a genuine conservative bound, even if actual provider usage remains unavailable. |
| `allowances` | Object keyed by `jina`, `groq`, `freellm`. Each has `scope` set to `evaluation-key`, `free-organization`, or `same-public-ip` respectively. Include positive `requests`, `tokens`, `rpm`, `as_of_utc`, `reset_or_expiry_utc`, `evidence_sha256`, and explicitly verified `free_only`, `no_topup_or_overage`, `shared_consumers_accounted_for` and `separate_token_limits_confirmed`. Include applicable `tpm`, `input_tpm` and `output_tpm`. Null separate caps mean confirmed absence. FreeLLM combined TPM is null. |

Evidence artifacts stay in owner custody. Their hashes bind the signed attestations. Code checks signature, shape, body digests, scope, limits and time, while the owner and reviewer check the truth and sufficiency of the underlying evidence. An owner signature alone is insufficient if facts remain unknown. [Preflight manifest](PREFLIGHT-MANIFEST.json) · [Exact bodies](PREFLIGHT-REQUESTS.json)
