# BETA-READY-01 readiness report

Prepared for owner review on local CachyOS from the M-09P R1 checkpoint at `47ca1d6`. The beta is disabled and undeployed. M-08 and M-09 acceptance remain open.

## Audit and correction

- The repository has a generic Render-compatible Procfile and Dockerfile, with no saved Render service configuration. The standard Vercel config allows the standard API and Render hosts and would block `https://api.beta.cyphr.cfd`. The proposed isolated beta uses a separate Vercel project and beta-only CSP template, with a distinct Render service at the proposed API hostname. Existing platform state, routing, TLS and public hostnames were outside this local audit.
- R1 records a 429 in MongoDB, with a process-local fail-closed flag if the two writes fail. A restarted process could lose that flag. Production beta now requires an operator-paused, preexisting Mongo ledger and acquires an exclusive, majority-acknowledged worker lock at startup. The lock survives clean exit, crashes, automatic restarts and UTC rollover. A replacement cannot start until an operator confirms prior termination, resolves uncertainty and clears the lock while paused. Quota reads, reservations and settlement are tied to the current owner. The one-instance setting is still required in Render. The lock coordinates only services using the same isolated database and ledger.
- Production startup verifies the exact frontend and API origins, valid beta mode, one worker, `SameSite=Lax`, a dedicated `cyphr_beta_*` database and `documents` collection, Jina v3 at 768 dimensions, and an exact manifest-to-allowlist-to-account/Default-KB match. Cookie and CORS checks use the same beta origin. Alternate API hosts fail before authentication or preflight. The cookie-free health probe provides only the fixed liveness response.
- The package includes two proposed fictional PDFs as reproducible text sources, three exact questions, an offline account and manifest helper, and namespace-scoped Mongo roles. The rollout uses 1M tokens and 1,000 attempts per UTC day per tester, with 3M tokens and 3,000 attempts shared. Those limits are application configuration. Provider terms and allowances are pending.

## Local verification

- **799 regressions passed** with zero skips (487 modular backend, 178 legacy backend and 134 frontend). The 20 readiness cases cover invalid settings, exact account/manifest scope, two-worker races, lost claim acknowledgments, unconfirmed cooldown and replacement, approved production-origin sign-in and restrictive cookies/CORS, and publication integrity through managed PDF ingestion. The first legacy invocation timed out in the default sandbox. The reported run used disposable loopback MongoDB and a socket guard that barred external connections.
- Local MongoDB and Atlas Local passed. A separate network-disabled MongoDB authorization run verified the supplied roles, positive runtime operations and denial of other-database reads, user/corpus writes and ledger insertion/deletion by the runtime. The 768-dimensional vector-index specification passed offline validation. The Chromium beta flow passed with real scoped Atlas retrieval and mocked inference. Render/Vercel/managed Atlas settings, the actual beta TLS path and a new backend OCI image were not tested.
- Frontend lint and the Vite production build passed. The bundle uses the exact beta API URL and the CSP permits its inline theme initializer by digest. An initial Vite invocation ran in the working directory, where Vite discovers the local dotenv file. The reported frontend build, tests and Chromium flow ran from a separate export without local dotenv files. The initial build output was discarded.
- All 26 protected SHA-256 values and the R1 patch and historical archive hashes matched. All 20 historical-evidence tests passed in a baseline export with the R1 release and no loose historical patch files. The PDF benchmark reproduced SHA-256 `3e45c8cc765ee2388a5830408b838f87fcd9b50018f3c0b97560c77a31286c03`.

## Frozen gates

The original offline and Atlas comparators reproduced all four deterministic hashes, complete diagnostic lists and absolute target outcomes. Each engine covered all 54 frozen cases per protocol, with zero isolation violations. The v1 control retained 127 diagnostics and undefined citation precision. Each v2 run retained 11 blocking failures. [Original gate inventory](../../M-08-M-09-JV/acceptance-v1/FROZEN-GATES.json)

| V2 checks | Remaining failures on both engines |
| --- | --- |
| Development citation recall | Overall, ambiguity, follow-up |
| Held-out routing | Overall, follow-up |
| Held-out citation recall | Overall, factual, follow-up, citation-page |
| Held-out citation-page | Citation precision and unsupported-citation rate |
| Absolute floors | Citation precision .85 versus .92; clean abstention recall .50 versus .95 |

M-08/M-09 still require independent semantic review, approved unseen acceptance fixtures and owner resolution of the frozen contract. The readiness package adds no acceptance authority.

## Before staging or activating

1. The owner reviews and separately authorizes staging the exact engineering checkpoint. The list includes the prior R1 paths and readiness additions. The overlay applies on top of R1, which in turn applies to `47ca1d6`. No audit outputs, loose patch exports, private credentials, generated account bundles or manifest files belong in the stage list. [Stageable paths](STAGE-PATHS.txt) · [Readiness overlay](BETA-READY-01.patch) · [Pinned R1 patch](../R1/M-08-M-09P-R1.patch)
2. Before any platform or DNS change, obtain explicit approval of the isolated target, hostnames/TLS, single-instance stop-before-start and recovery plan, beta notice and consent, private invite and manifest custody, synthetic content and registry/Atlas probes, and monitored rollback controls. Verify actual host preservation, proxy/rate-limit behavior, served CSP and credentialed browser flow with providers off.
3. Before any egress, obtain separate privacy and confirmed zero-cost allowance approvals for Jina and FreeLLM. Confirm vendor terms, retention/training and logging, shared Render egress limits, no charge or top-up, and the operator response to ambiguous 429s. Enable and unpause only under explicit authority. If cooldown or free availability cannot be independently confirmed, keep the beta disabled. [Deployment and rollback runbook](RUNBOOK.md)
