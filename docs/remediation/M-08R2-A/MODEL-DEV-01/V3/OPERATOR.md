# MODEL-DEV-01 v3 · Preflight and Atlas rehearsal

**Mock verification only.** The live-preflight trust anchor and one-time journal path are unset. The full-study driver has no live mode.

## Probes and interpretation

The eight requests are pinned separately from the full 18-case corpus, four arms, gold labels and selection criteria. Jina tests the two embedding tasks and 768-dimensional finite nonzero output with index zero. Groq runs one literal rewrite three ways, holding the query and history fixed across default-effort 64, low-effort 64, and low-effort 128. A separate low-effort 256 call tests the typed entity contract and verbatim user span. Every Groq request excludes returned reasoning text and uses the same model and temperature. The offline fixture deliberately simulates a `length` outcome for the default-effort 64 probe. It does not predict live behavior. [Exact request table](PREFLIGHT-REQUESTS.json) · [Groq Chat API](https://console.groq.com/docs/api-reference)

FreeLLM receives one grounded answer request and one evidence-insufficient request through the unchanged answer instructions. The real application validator checks each projected reply. All three providers retain exact alias, finish reason/refusal or embedding indices, and consistent usage fields where reported. A reported reasoning-token subset is recorded separately, without retaining reasoning text. Valid truncation, protocol rejection, refusal and evidence abstention remain distinct. No claim-quality or deployment result follows from a raw alias, a single pass, or any mock output. [Pinned provider evidence](../PROVIDER-EVIDENCE.md) · [Binding acceptance matrix](../../../M-08-M-09-CLOSURE-01/ACCEPTANCE-MATRIX.md)

Pick no new production or full-study utility configuration in this task. Use a later independently reviewed preflight report to judge whether low effort and one of the observed caps merits further development. The plain and typed probes have separate endpoints of assessment, and the single typed case cannot tell whether the larger cap or the changed task accounts for an outcome.

## Run mock checks on CachyOS

Use a new private scratch directory, project Python 3.12, and the existing disposable Atlas Local fixture on `127.0.0.1:27029`. From `backend/` with dotenv disabled and an external-egress guard:

```sh
export PYTHON_DOTENV_DISABLED=1
export M03_ATLAS_LOCAL_URI='mongodb://127.0.0.1:27029/?directConnection=true'
python -m tests.evals.m08r2a_preflight mock --journal /tmp/model-dev-v3-preflight
python -m tests.evals.m08r2a_preflight review --journal /tmp/model-dev-v3-preflight
python -m tests.evals.m08r2a_atlas_replay atlas-mock \
  --journal /tmp/model-dev-v3-atlas --out /tmp/model-dev-v3-atlas.json
python -m tests.evals.m08r2a_atlas_replay offline-replay \
  --journal /tmp/model-dev-v3-atlas --out /tmp/model-dev-v3-replay.json
```

Atlas orchestration creates a fresh scratch database/index, waits for all 24 indexed rows including eight excluded controls, runs actual R1 scope and retrieval, journals complete four-arm cases and drops the database at exit. It checks a positive exact identifier, a hidden exact identifier and exclusion controls. The journal stores exact prompts, reply projections, case/rank traces and hashes. Offline replay reads the same persisted passage/query vectors and utility/completion responses, and constructs a fresh scoped fixture search and validation path. A query/utility/authorization difference stops the replay. Whole-prompt equality is required for answer comparison. Any differing prompt is marked unpaired and excluded from answer comparisons. MongoDB's order of purely set-based `$nin` lists is normalized only for the equivalence check. Actual ordered filters are retained. Neither driver contacts a provider.

## Live boundary for separately approved future use

The implemented HTTPS route is restricted to the sealed v3 preflight. It checks a detached Ed25519 signature over the phase, current manifest, risk disposition, allowance evidence and each exact body's meter bounds before loading dedicated Jina/Groq evaluation credentials. It uses only the pinned one-time journal path, with a private owner-controlled parent and atomic in-flight debit before dispatch. The transport uses normal TLS validation and exact POST URLs, with no proxy inheritance, redirects, cookies from prior requests, fallback or automatic retry. FreeLLM uses the public literal `Bearer free`. The approval record and signature never transmit.

After review and a **separate explicit authorization**, the operator supplies the approved public trust fields, a signed document and its signature. No credential belongs in a file argument or log. The executable interface is:

```sh
python -m tests.evals.m08r2a_preflight live-preflight \
  --journal ABSENT_PINNED_PRIVATE_PATH --approval OWNER_APPROVAL_JSON \
  --signature OWNER_SIGNATURE_RAW --owner-key OWNER_PUBLIC_KEY_RAW
```

A stale token estimate, an unresolved conservative cap covering provider framing and hidden completion use, or unknown same-IP headroom keeps live dispatch blocked. Public tokenizer artifacts and the reported model names do not establish hosted equivalence. The tests exercise the signed branch with synthetic proof, fake credentials and substituted MockTransport. They supply no evidence of a real service's metering contract, billing status or privacy setting. [Owner approval form](OWNER-APPROVAL.md) · [Budget](BUDGET.md)

## Stop and handoff

Stop on the first transport/envelope error, 429, quota/expiry failure, over-cap observed count, or a journal failure. Preserve an honest incomplete record. A valid model response with a different outcome is observed and reported by the fixed scope of the probe. Review or explicitly seal a killed run with `review` or `seal-interrupted`. A sealed or already-created run directory cannot be used for dispatch. Keep incomplete debits in the cumulative record, with no restart at a reset or after a cooldown.

The additive v3 patch requires the existing R1/R2 and MODEL-DEV-01 v2 material at their sealed hashes. The patch and generated mock receipt are separate artifacts. [V3 patch](MODEL-DEV-01-v3.patch) · [Mock verification receipt](MOCK-RECEIPT.json)
