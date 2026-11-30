# M-09P invite-only FreeLLM beta

This prepares the beta for independent review. M-08 and M-09 acceptance remain open. The beta is disabled by default, and verification uses synthetic inference fixtures on local CachyOS.

## Providers and outbound data

The standard application retains Google Gemini and Groq generation and Jina embeddings. The four retired provider IDs, `tokenforge`, `conduit`, `justworker` and `tabitoken`, remain outside the active catalog. Stored conversations keep their historical provider and model metadata, citations and replay behavior. The dedicated beta offers only FreeLLM generation, with `freellm/free-ai` as its sole selection. Jina remains the approved embedding provider under its existing privacy policy.

FreeLLM uses one server-side POST to `https://api.apisfreellm.com/v1/chat/completions` per admitted attempt. The transport supplies the public literal `Authorization: Bearer free`, strips inherited headers, ignores advertised secondary services, and disables redirects and ambient proxies. There is no browser-side provider request, automatic retry or fallback. The server applies the existing answer instructions and response validator, retains refusals and finish reasons for validation, and uses server-owned citations. FreeLLM receives the approved question and approved passage text, filenames and page spans. Beta turns omit chat history, and model-based query rewriting and title generation are skipped. Chats still persist and replay on the backend. Jina may receive the approved question for query embedding under its separate approval.

This beta uses a dedicated MongoDB database, operator-provisioned password accounts and a maximum of ten immutable user IDs in the allowlist. Public registration and OAuth are blocked, including the callbacks and exchange endpoint. Existing sessions are checked against the allowlist on each authenticated request. In production beta mode the backend requires `https://beta.cyphr.cfd` as the frontend origin and a database name beginning with `cyphr_beta_`. CORS and cookie-auth write checks use only the configured beta frontend origin. The database name check supplements separate database permissions and credentials.

Each invited account may have one approved knowledge base. Document uploads, deletions and KB mutations through the app are blocked. The beta UI shows operator-approved documents and asks testers to use the exact synthetic questions issued with the invitation. After authentication the server checks the literal UTF-8 question against the manifest before query embedding. Retrieval applies the existing scope and published-attempt rules within the approved document IDs. Before outbound generation the server checks the current READY publication and hashes each selected chunk over its scope, document, ingestion attempt, chunk, filename, page span and exact text. The server rejects a changed passage or prompt envelope before dispatch. Approved fixture records should remain unchanged during an enabled session.

## Quota accounting and availability

| Limit | Default | Configuration |
| --- | ---: | --- |
| Account tokens per UTC day | 1,000,000 | `FREELLM_USER_TOKENS_PER_DAY` |
| Account attempts per UTC day | 1,000 | `FREELLM_USER_REQUESTS_PER_DAY` |
| Deployment tokens per UTC day | 8,000,000 | `FREELLM_DEPLOYMENT_TOKENS_PER_DAY` |
| Deployment attempts per UTC day | 8,000 | `FREELLM_DEPLOYMENT_REQUESTS_PER_DAY` |
| Deployment dispatch and concurrency | At most 1 start per second and 2 in flight | Enforced by the ledger |
| Account concurrency | 1 in flight | Enforced by the ledger |

The `freellm_quota` collection contains a deployment ledger with `_id: "freellm-v1"`. Admission uses the MongoDB clock and a majority-acknowledged revision check to update both daily budgets, the deployment dispatch timestamp and the in-flight lease together. A worker must obtain a fresh acknowledgment before sending. A 500 ms dispatch window and a 1,500 ms reservation-start interval leave at least one second between application dispatches. Workers must share the same beta database and limit settings. The existing application worker restriction for process-local OAuth state remains in place.

A reservation charges one attempt and the serialized request's UTF-8 byte length plus up to 2,048 output tokens and a 1,024-token framing allowance. This is a conservative reservation estimate because the provider tokenizer and overhead are unverified. The server reconciles with internally consistent provider usage when available, including charging any overage. Failed, rate-limited and canceled attempts with unknown usage keep their reservation. A request proven unsent by the local dispatch or privacy gate can release both charges. A successfully replayed conversation receipt sends no inference and incurs no new charge. Each new wire attempt requires its own admission.

The daily counters roll at 00:00 UTC according to MongoDB. An attempt belongs to its reservation day. Reconciliation of an older in-flight attempt updates that day without charging the current day. Global cooldown and concurrency cross midnight. A 75-second wire deadline bounds each attempt, with 10 seconds for connect and 60 for read. When completion is uncertain or the client disconnects, the full debit and lease survive worker restarts. The lease expires after 120 seconds. Older counters expire from the active ledger after all leases from that day end.

A provider HTTP 429 stores a shared cooldown using a valid `Retry-After` value or 60 seconds when absent or invalid. The chat response exposes a sanitized `Retry-After`. Exhausted quota gives the UTC reset as the retry point. Busy requests receive a short retry interval. Admission fails closed on quota-store errors and never dispatches without confirmed reservation. The authenticated, uncached `GET /api/llm/freellm/usage` returns only the caller's remaining tokens and attempts, reset time and provider availability. The composer refreshes the indicator after an attempt and polls it while the beta workspace is open.

## Operator setup and emergency stop

1. Provision an isolated `cyphr_beta_*` database with the standard indexes and Jina vector index. Use a separate service identity restricted to that database. Do not import existing tenant data. Seed pre-reviewed synthetic documents through standard managed ingestion or a controlled offline seed. Only the approved current publication attempts may be used.
2. Pre-provision password accounts using the existing password hash implementation and a canonical email, immutable `user_id` and default KB. Provide strong, unique passwords by the operator's approved invitation process. Keep the account list, database identities and manifest private. Supply the exact approved questions with the invitation.
3. Place the manifest on an operator-owned, read-only path. Set `BETA_MODE=true`, `BETA_ALLOWED_USER_IDS` to the comma-separated list, and `BETA_TEST_MANIFEST_PATH` to that file. After privacy approval for both providers, add `freellm` and `jina` to `PROVIDER_PRIVACY_APPROVALS`. Configure Jina separately through its existing approval and embedding settings. Set `LLM_FREELLM_ENABLED=true` only on the beta backend. The catalog chooses FreeLLM without changing the standard application's model default. No FreeLLM secret is required.

The private manifest uses version 1. Replace the illustrative values below. Use `sha256_text(question)` and `approved_chunk_hash(row, scope)` from `backend/app/domains/freellm_beta.py` offline on independently reviewed content. Each document must be registry-managed with the corresponding published attempt and valid page provenance.

```json
{
  "version": 1,
  "accounts": {
    "approved-user-id": {
      "kb_id": "approved-default-kb-id",
      "questions": ["<sha256 of the exact approved question>"],
      "documents": {
        "approved-doc-id": {
          "attempt": "approved-published-attempt",
          "chunks": ["<sha256 of each individually approved chunk>"]
        }
      }
    }
  }
}
```

For a shared emergency pause, make a majority-acknowledged update of the existing ledger with `{$set: {paused: true}, $inc: {revision: 1}}`. Check that one record matched. This blocks new admissions across workers, while already admitted calls may finish. Set `LLM_FREELLM_ENABLED=false` and restart the beta workers to remove FreeLLM from the catalog. Remove `freellm` from the privacy approvals if approval is withdrawn. Keep the ledger so restarts and reenabling cannot reset allowance. If the ledger cannot be reached, stop the beta service to shut off further traffic. Do not suspend quota settings or rotate egress IPs to recover upstream capacity.

Render egress IPs may be shared and may face provider-side limits or cooldowns caused by other services. The ledger governs this application only. The upstream quotas, source IP assignment, availability and vendor data handling have not been verified here. A provider 429 stops the request and backs off across the deployment. There is no paid fallback. Obtain independent approval of the provider privacy terms, public endpoint terms and any ongoing free allowances before enabling. Use only the operator-approved synthetic test corpus even if an upstream allowance is available.

## Verification

- **759 full regressions passed** with zero skips. This includes 461 modular backend, 178 legacy backend and 120 frontend tests. All 736 prior cases ran. The 40 focused tests covered MongoDB worker races, restart and cancellation, expired dispatch tickets, UTC rollover, missing and reconciled usage, persistent 429 handling, exact endpoint restrictions, tenant and KB isolation, provenance, chat replay and catalog behavior. The historical joint-study tests verified the original source against its hash-pinned pre-beta release and exercised the current unchanged response validator. The finalized study's strict source and resume checks still apply.
- On MongoDB 7.0.48 and Atlas Local 7.0.48, local Chromium passed beta sign-in, real scoped retrieval using fixture vectors, citation display, quota exhaustion and reload. The existing cross-page PDF citation and historical chat flows also passed. Inference transport was mocked throughout.
- Both unchanged frozen comparators reproduced every archived diagnostic, target outcome and deterministic result hash across 54 cases per protocol. Each engine still reports 127 v1 diagnostics and 11 v2 blocking failures with zero isolation violations. The v2 absolute floors for citation precision and abstention recall still fail at .85 versus .92 and .50 versus .95. The PDF chunking scorecard reproduced byte for byte.
- Verified all 26 protected artifact hashes, six finalized joint exports, the private completed checkpoint and all 146 cached vectors. The acceptance supplement, reviewer materials and CI authority were preserved.

Run the local checks from `backend/` with the existing project interpreter and `PYTHON_DOTENV_DISABLED=1`. Use disposable loopback MongoDB on port 27028 with `ttlMonitorSleepSecs=1` and Atlas Local on port 27029. For the legacy suite supply synthetic-only auth and provider configuration. Keep prior protected local exports available for the pinned historical tests.

```bash
M03_ATLAS_LOCAL_URI='mongodb://127.0.0.1:27029/?directConnection=true' python -m pytest tests -q -rs
python -m unittest verify_security.py
python -m tests.e2e_browser.run_m09p_chromium
python -m tests.e2e_browser.run_m08_chromium
python -m tests.e2e_browser.run_m05_chromium
```

The [combined patch](M-08-M-09P.patch) is against `47ca1d6` and excludes audit artifacts, earlier patch exports and private runtime material. It was checked and applied with strict whitespace handling to a clean baseline archive.

Independent privacy and beta implementation review remain pending. M-08 and M-09 still require independent semantic assessment, unseen acceptance fixtures and resolution of the original frozen gates. No live inference or deployment was performed.
