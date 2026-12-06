# MODEL-DEV-01 v3 · Owner execution addendum

**Awaiting owner approval and current account evidence.** The execution manifest has no trust anchor or journal destination. This addendum leaves the reviewed V3 package and the eight exact request bodies in place.

## Account evidence

| Provider | Owner statement | Evidence needed at execution |
| --- | --- | --- |
| Jina | Millions of tokens available. Exact key balance and tier are unmeasured here. | In the official API Key & Billing panel, verify the exact evaluation key has at least 768 unexpired free tokens and capacity for two calls. Record the actual key tier, request/token rate limits, known use by other clients and expiry. Verify automatic top-up, billing and any paid route are disabled. Public key limits differ across Jina pages, so the runner caps planning at 100 RPM and 100,000 TPM and honors lower documented limits. [Jina pricing and auto top-up](https://jina.ai/api-dashboard/pricing/) · [API limits](https://api.jina.ai/docs) |
| Groq | Unused today. Organization usage, tier and balances are unmeasured here. | Verify the dedicated key belongs to the organization shown as Free, with no paid Developer or Enterprise routing. Record at least four remaining daily requests and 8,704 daily tokens after accounting for other consumers. Verify the exact reset, RPM/TPM and applicable separate input/output minute limits in Limits and Usage. The published free `openai/gpt-oss-20b` numbers are 30 RPM, 1,000 RPD, 8,000 TPM and 200,000 TPD. [Groq limits](https://console.groq.com/docs/rate-limits) · [Tier and billing](https://console.groq.com/docs/billing-faqs) |
| FreeLLM | Unused today by the owner. Public-IP headroom, other consumers and the actual route are unmeasured here. | Confirm stable CachyOS egress without proxies, rotation or known competing callers. Review the advertised no-account/no-payment service and UTC window. Attach current same-IP evidence for two calls and 16,384 tokens, or explicitly approve discovery using the first sealed FreeLLM probe. Published caps are 10,000 requests and 10M tokens/day per IP, resetting at 00:00 UTC. [FreeLLM terms, limits and disclosures](https://apisfreellm.com/) |

Keep account screenshots, quota readings and terms evidence in private operator custody. Use sanitized evidence and hashes in the signed packet. Supply the account state relevant to the exact evaluation key or organization. Never share keys, tokens, billing identifiers, account screenshots or an IP address in chat. The runner verifies signatures, schema and expiry, while the owner verifies billing and allowance facts in the provider interfaces. The public pages were reviewed on 1 December 2026, with no authenticated account or inference endpoint access.

## Approval decisions

- [ ] I approve one dispatch of the eight sealed synthetic requests, with at most 8 attempts and 50,000 **local reserved** tokens, zero spend, no retries or fallback and a 12-minute deadline. I reviewed the endpoint-specific data disclosures, applicable terms, retention, organization privacy settings and evidence that no paid route, overage or top-up can apply.
- [ ] **Optional, FreeLLM discovery.** I approve `freellm-grounded` as one request against a presently unmeasured same-IP balance. I understand it may fail or use part of that shared allowance. The signed field must name this request's existing exact-body hash. This is attempt seven in the global schedule, with 8,192 tokens reserved first. Attempt eight needs both valid same-IP headers after attempt seven and at least one request and 8,192 tokens left. Lack of headroom, malformed/missing headers or 429 stops the run. There is no additional request to measure quota.
- [ ] **Optional, research accounting.** I approve `reported_usage_research` for the individually named bodies whose hosted framing or all-output bounds cannot be verified. For those bodies I accept that the 25,856 scheduled local reservations and 50,000 ceiling bound only our reservations. They cannot prove or enforce an upper bound on provider metered tokens. I accept first-observation uncertainty only on verified nonbillable routes. Missing, inconsistent or over-reserve usage stops the run with the entire debit retained. An undocumented Groq probe also stops if its reasoning-token breakdown is missing. Reported fields cannot establish whether the provider accounts for all hidden tokens.

The stricter `documented_bounds` path remains available when usable evidence exists for every body. Jina's public model materials, GPT-OSS's reference Harmony template and FreeLLM's public context claim do not establish exact hosted tokenization, system framing or hidden-token accounting. The byte hashes verify the input surface. No byte-derived token estimate, published maximum context, owner usage statement or historical measurement is substituted for a missing bound. A returned model alias records wire identity only. [GPT-OSS Harmony reference](https://github.com/openai/harmony/blob/main/docs/format.md) · [Groq reasoning](https://console.groq.com/docs/reasoning) · [FreeLLM public description](https://apisfreellm.com/)

## Signed record

Owner and authority ___ · reviewed package fingerprint ___ · approval UTC and expiry ___ · independent reviewer reference ___

Start with the fields in the original owner form and apply the following changes to the JSON. Use raw Ed25519 artifacts and canonical JSON as documented there. [Original owner form](OWNER-APPROVAL.md)

| Field | Execution revision |
| --- | --- |
| `schema` | `cyphr-model-dev-v3-owner-execution` |
| `plan_sha256` | Digest of the canonical plan returned by `load_preflight()[0]` **after** the owner installs the public fingerprint and one-time journal path in `OWNER-EXECUTION.json`. |
| `risk_disposition.meter_uncertainty`, `meter_policy` | State the chosen metering contract and its limits. Choose `documented_bounds` or explicitly approve `reported_usage_research`. |
| `meter_bounds` | Keep each exact `body_sha256`. For any unverified body under research accounting, use `source: "unverified_research"` and JSON `null` for `input_bound`, `all_output_bound` and `evidence_sha256`. Use the original fields and acceptable evidence sources for bodies with verified bounds. |
| `allowances.*.balance_source` | Use `provider_account_evidence` for verified balances. Only FreeLLM may use `approved_first_sealed_probe` with `requests` and `tokens` both `null`. Other signed FreeLLM evidence remains required, including current UTC window, free-only route, coordinated egress and expiry. |
| `freellm_first_probe_discovery` | Absent or `null` when using prior measured headroom. For discovery use `eeeb01356257d05cc5b62537c9b8be3d375e5d65db3ffc5b44ecdf6c2eb52c51`. |

Groq response headers can only tighten admission. Daily request headroom clamps the signed request count. The minute token limit clamps the local rolling TPM ceiling, and the latest observed minute headroom must cover the next full reservation. The runner records the reset headers and stops on insufficient observed headroom instead of assuming a reset restored it. Daily token capacity, minute request limits and any separate input/output caps come from signed account evidence. If Groq ever omits a documented quota header, sends contradictory counters or returns 429, the run stops. [Groq quota headers](https://console.groq.com/docs/rate-limits#rate-limit-headers)

## Execute after explicit approval

The owner installs the SHA-256 of the raw public key and a new canonical absolute journal path inside a private owner-controlled directory in [the execution manifest](OWNER-EXECUTION.json). For the commands below, `journal`, `approval`, `signature` and `owner_key` are shell variables pointing to the reviewed paths. Use the project Python 3.12 from `backend/`. Keep the provider credentials unset for the offline check.

```sh
umask 077
export PYTHON_DOTENV_DISABLED=1
python -c 'from tests.evals.m08r2a_preflight import load_preflight; from tests.evals.scoring import canonical, digest; print(digest(canonical(load_preflight()[0])))'
python -m tests.evals.m08r2a_preflight check-approval --journal "$journal" \
  --approval "$approval" --signature "$signature" --owner-key "$owner_key"
```

Load `JINA_EVAL_API_KEY` and `GROQ_EVAL_API_KEY` into the dedicated operator process from local secret custody without printing or shell tracing. Use only the verified evaluation keys. The dedicated FreeLLM adapter uses the literal public `Bearer free`. The live boundary reads credentials only after approval verification and one-time journal creation. Dispatch goes to the exact sealed HTTPS endpoints with TLS verification and no redirects, inherited proxies or cookies carried between requests.

```sh
python -m tests.evals.m08r2a_preflight live-preflight --journal "$journal" \
  --approval "$approval" --signature "$signature" --owner-key "$owner_key"
```

After completion or a stop, export the receipt locally. Preserve incomplete runs and use `seal-interrupted` only for a killed run. Keep the journal and projections private. Use `--reviewed-v3` with `receipt` or `review` to read an original V3 journal. An exported receipt reports reservations and provider-reported usage separately. A successful plain Groq low-effort probe can suggest the smallest observed cap for independent review. The typed JSON probe is assessed separately. No configuration is adopted by the tool. Preserve separate caps for the full study and do not dispatch it under this approval.

```sh
python -m tests.evals.m08r2a_preflight receipt --journal "$journal" > preflight-receipt.json
```
