# M-09P R1 adaptive FreeLLM quota

Prepared for independent review on CachyOS using disposable MongoDB, Atlas Local and Chromium with mocked inference. Beta activation is still pending. M-08 and M-09 acceptance remain open.

## Usage and composer

`GET /api/llm/freellm/usage` returns the authenticated account ID, configured account token and request totals, counts used and remaining, the MongoDB observation time, the UTC reset instant, availability and an optional limit reason. It sends `Cache-Control: no-store`. Shared exhaustion is reported as a reason without disclosing the deployment balance or another account's usage.

| Limit reason | Meaning |
| --- | --- |
| `account` | The account's request or token budget has reached its configured cap. |
| `deployment` | The shared request or token budget has reached its configured cap. |
| `insufficient_reserve` | Positive token capacity remains, but the attempted reservation does not fit. The usage endpoint reports this when the available balance falls below a conservative lower bound derived from the fixed wire envelope. The chat endpoint checks the exact request, including approved passages and maximum output. A smaller approved request can still fit after a request-specific denial. |
| `upstream` | The application observed a provider 429 and entered upstream cooldown. |

The composer uses one polite live region. An available account sees the quota banner when either measure reaches 90% of its configured limit. The display includes both balances, actual counts and the exact reset instant formatted in the browser's local time zone. It keeps the same banner through 100%. Busy, cooldown, missing data, store unavailability and early exhaustion have separate messages at any utilization. A provider completion with missing or inconsistent usage keeps its full server reserve. The display reflects the amount charged.

Send and unmodified Enter are blocked whenever an authoritative snapshot says inference is unavailable or the snapshot is still loading. The input remains editable. A FreeLLM 429 or 503 restores the original submitted text if the user has not started a replacement. Account and session changes invalidate snapshots and pending reads. The hook refreshes at settlement, on focus and visibility, and at rollover using MongoDB's observation time. Visible polling is 30 seconds normally, with a 3-second minimum for retry-driven polls. Requests time out after 8 seconds and event-driven starts are coalesced to at most one per second for each active session. Hidden tabs resume polling when visible. Other tabs receive an invalidation nonce and fetch their own authenticated snapshot. Account identifiers and balances are never stored in the tab signal. Every wire attempt still requires atomic MongoDB admission.

## Quota reliability

- The dispatch ticket is checked after request hooks, immediately before handing off to the HTTP transport. A simulated slow hook exceeded the 500 ms window. The transport recorded zero calls and MongoDB refunded the provably unsent reservation. Pacing is measured at application handoff. Network delays after handoff can alter the arrival interval at the provider.
- Token reconciliation now uses one ticket-conditioned MongoDB increment and removal. Concurrent and duplicate settlements apply once, including across an unrelated ledger revision. The admission CAS still uses a bounded retry and fails closed without acknowledgment. Unknown usage and uncertain transmission retain the full debit. The reservation remains attributed to its original UTC date.
- A 429 starts a tracked cooldown write when response headers arrive. Canceling the request during that write leaves the task running. A revision-independent MongoDB update atomically extends the shared deadline, removes the lease and retains the full debit. This works even when the lease has already expired. Graceful shutdown drains outstanding cooldown writes. Each write has up to two five-second attempts. If both fail to acknowledge, the observing worker fails closed and logs a sanitized error. Until a deadline is acknowledged, peers cannot observe that particular upstream response. An unconfirmed cooldown requires operator investigation and the existing emergency pause before restarting the affected worker.
- The approved question, exact synthetic source provenance, trusted instructions and production response validator continue to gate generation. Each admitted attempt uses the single approved HTTPS completion endpoint with no upstream retry or fallback.

## Three-tester quota configuration

For three approved accounts, configure the same settings on every beta worker sharing the dedicated database. Keep the allowlist and synthetic corpus manifest operator-managed. The following values give each tester up to 1,000,000 tokens and 1,000 attempts per UTC day from a shared 3,000,000-token and 3,000-attempt ledger.

```dotenv
FREELLM_USER_TOKENS_PER_DAY=1000000
FREELLM_DEPLOYMENT_TOKENS_PER_DAY=3000000
FREELLM_USER_REQUESTS_PER_DAY=1000
FREELLM_DEPLOYMENT_REQUESTS_PER_DAY=3000
```

These are application budgets. The upstream free allowance, data handling and shared Render egress limits still require independent confirmation and explicit operator approval. Use the existing shared pause and disable flag if upstream behavior becomes uncertain. [M-09P operator setup](../REPORT.md)

## Clean-checkout historical evidence

The combined patch carries a 305,208-byte lossless archive of eight previously pinned patch inputs under `docs/remediation/M-09P/R1/historical-evidence.tar.xz`. The archive SHA-256 is `683dda33bc7139dad60fc3ee92a4d4f24128c96dd135e80d466a76d6038fd434`. The historical regression fixture limits archive entries to the expected paths and sizes, verifies each expanded SHA-256 and checks any original copies present beside the checkout. It applies the exact pre-beta joint release to a temporary archive of `47ca1d6`, then runs the original joint verifier there against the 26 original protected hashes and 24 historical source fingerprints. No private journals, vector caches, hosted access or earlier separately downloaded patches are needed to run the regression. The checkout needs the baseline Git object and the existing project Python dependencies.

```bash
git apply --check --whitespace=error-all /path/to/M-08-M-09P-R1.patch
git apply --whitespace=error-all /path/to/M-08-M-09P-R1.patch
cd backend
PYTHON_DOTENV_DISABLED=1 python -m pytest tests/test_joint_verification.py -q
```

## Verification

- **779 full regressions passed, with zero skips**. This includes 467 modular backend, 178 legacy backend and 134 frontend tests. Frontend ESLint passed. The targeted backend run passed 46 tests and the clean-checkout run passed all 20 historical evidence tests. The first full backend run caught a disposable MongoDB prerequisite. Restarting the container had restored the TTL monitor to 60 seconds. The full rerun passed after setting `ttlMonitorSleepSecs=1` as required by the existing migration test.
- Local Chromium passed invite-only sign-in, scoped Atlas retrieval and citations, a quiet indicator below 90%, focus refresh at 90%, a 05:30 local reset display for UTC midnight, early request exhaustion, the Enter guard, retained unsent text and reload. The existing cross-page citation and historical chat workflows passed. All inference was mocked.
- Verified all 26 protected SHA-256 values. Offline and Atlas Local ran all 54 cases per frozen protocol. Both engines reproduced the four original deterministic result hashes, every diagnostic and every absolute target outcome, with zero isolation failures. Each engine has 127 v1 diagnostics and 11 blocking v2 failures. V2 citation precision is .85 versus .92 required, and clean abstention recall is .50 versus .95 required. The PDF chunking scorecard reproduced byte for byte. [Frozen gate inventory](../../M-08-M-09-JV/acceptance-v1/FROZEN-GATES.json)
- The 125-path combined patch applies against `47ca1d6` with strict whitespace handling and was checked against the workspace file bytes. `git diff HEAD --check` passed. The export excludes audit output, standalone patch exports and private runtime artifacts. [Combined patch](M-08-M-09P-R1.patch)

Independent implementation and privacy review, independent semantic assessment, unseen acceptance fixtures, and resolution of the original frozen gates are still required.
