# BETA-READY-01 R1 deployment and rollback runbook

**Hosting superseded by BETA-OCI-01.** Use the [OCI runbook](../BETA-OCI-01/RUNBOOK.md) for hosting and lifecycle. This historical runbook retains the Atlas roles, provisioning and operator CAS procedures referenced by the OCI runbook.

Status **prepared for owner review**. The commands below describe a future approved rollout. No cloud resources, DNS, accounts, provider access or deployments were created for this readiness work. M-08 and M-09 acceptance remain open.

## 1. Release and platform configuration

| Item | Proposed setting |
| --- | --- |
| Public frontend | `https://beta.cyphr.cfd` on a separate Vercel project with root directory `frontend` |
| Public API | `https://api.beta.cyphr.cfd` on a separate Render web service with root directory `backend` |
| Render process | One instance, autoscaling off, one Uvicorn worker, no reload, disabled auto-deploy and no preview services |
| Render readiness probe | `GET /health` over the platform's internal ingress. The public endpoint is also available at the exact API origin. |
| Frontend production build | `VITE_API_BASE_URL=https://api.beta.cyphr.cfd`, `npm run build`, output `dist` |
| Certificates | Cover both exact hostnames. A `*.cyphr.cfd` certificate alone does not cover the two-label `api.beta.cyphr.cfd`. |

The repository contains a generic backend Procfile and Dockerfile and the standard frontend's Vercel config. It has no Render Blueprint or checked-in settings for existing Render and Vercel projects. Use the following explicit Render start command with the `backend` root. Select approved Python/dependency versions from the reviewed release and use `pip install -r requirements.txt` as the native service build command. The generic Docker target binds port 8000. If the owner selects Docker, set Render `PORT=8000` or supply the following command as the service's Docker command. The service must expose the same port Render probes.

```bash
exec uvicorn main:app --host 0.0.0.0 --port "$PORT" --workers 1 \
  --lifespan on --timeout-graceful-shutdown 90 --no-access-log \
  --proxy-headers --forwarded-allow-ips "${FORWARDED_ALLOW_IPS:-127.0.0.1}"
```

The operator must verify the precise trusted proxy hops with Render. Never use `FORWARDED_ALLOW_IPS=*`. Until the trusted hop is verified, keep the loopback default and confirm how the login rate limiter sees clients before approving access. Verify that Render preserves `Host: api.beta.cyphr.cfd` at the ASGI boundary. Do not send users to a Render hostname. Production beta rejects alternate API hosts before auth, preflight or any cookie issuance. `GET /health` is the only alternate-host exception and sends the fixed health body without cookies.

The checked-in standard Vercel CSP allows the standard API and Render hosts and blocks the proposed beta API. For the isolated beta deployment package, copy `infra/beta/vercel.json` to `frontend/vercel.json` **in the approved release directory before Vercel reads project configuration**. The standard project keeps its repository config. Disable Vercel Git auto-deploy and previews for this manual release. Inspect the produced bundle for the exact API origin and the served headers for the beta CSP. The allowed browser connections are the beta frontend and API. The CSP pins the built HTML's inline theme initializer by SHA-256. If the initializer changes, review it and verify the new digest against `dist/index.html` before shipping. The invite screen may be publicly visible. Authentication, data and generation require an approved account. The owner must approve beta-specific privacy copy before inviting testers. The repository's existing `/privacy` page describes the standard service.

The frontend uses credentialed HTTPS requests across the two sibling origins. `access_token` is host-only, `Secure`, `HttpOnly`, `SameSite=Lax`, `Path=/`. The `csrf_token` is host-only, `Secure`, `SameSite=Lax`, `Path=/` and accessible to the API's cookie flow. No `Domain` or `Partitioned` attribute is used. The app obtains the signed CSRF value from `/api/csrf` and sends `X-CSRF-Token` with writes. Existing session binding and origin checks apply. Credentialed CORS allows just `https://beta.cyphr.cfd`, with no Vercel preview, apex domain, default Render hostname or wildcard origin. Use a distinct beta signing key, isolated deployment configuration and no inherited standard-service identity or environment group.

```dotenv
ENVIRONMENT=production
FRONTEND_URL=https://beta.cyphr.cfd
BACKEND_URL=https://api.beta.cyphr.cfd
COOKIE_SAMESITE=lax
WEB_CONCURRENCY=1
PYTHON_DOTENV_DISABLED=1
BETA_MODE=true
MONGODB_DB_NAME=cyphr_beta_pilot01
MONGODB_COLLECTION_NAME=documents
JWT_ALGORITHM=HS256
BETA_TEST_MANIFEST_PATH=/etc/secrets/cyphr-beta-manifest.json
LLM_FREELLM_ENABLED=false
LLM_GEMINI_ENABLED=false
LLM_GROQ_ENABLED=false
PROVIDER_PRIVACY_APPROVALS=
EMBEDDING_PROVIDER=jina
JINA_EMBEDDING_MODEL=jina-embeddings-v3
EMBEDDING_DIMENSIONS=768
FREELLM_USER_TOKENS_PER_DAY=1000000
FREELLM_USER_REQUESTS_PER_DAY=1000
FREELLM_DEPLOYMENT_TOKENS_PER_DAY=3000000
FREELLM_DEPLOYMENT_REQUESTS_PER_DAY=3000
```

Set `BETA_ALLOWED_USER_IDS` to the three IDs from the private bundle. Set `MONGODB_URI` and `JWT_SECRET_KEY` as distinct beta-only secret settings through approved custody. Put the exact approved manifest on the path supplied by the platform and confirm it is read-only to the app and absent from frontend assets. Keep OAuth client variables and additional origins unset. Jina needs a separately approved beta-only credential and allowance to seed the corpus and embed approved runtime questions. FreeLLM uses the literal `Bearer free` and needs no secret. Do not put secrets, MongoDB settings or corpus manifests into `VITE_*`. The budgets above count accounted tokens and attempts per UTC date and reset at `00:00 UTC`. The existing dispatch, concurrency and no-fallback rules still apply. These values do not establish a provider's free allowance.

## 2. Isolated storage and offline preparation

Choose a dedicated MongoDB/Atlas deployment or project and an empty `cyphr_beta_pilot01` database. Allowlist only reviewed beta network paths. Use different database users from the standard service. Have the setup administrator create the nine named collections in [the role specification](../../../../infra/beta/mongo-roles.json). In MongoDB, define each role with `roles: []` and privileges `{resource: {db: "cyphr_beta_pilot01", collection: <name>}, actions: <list>}` from the file. Use the equivalent namespace grants in Atlas and test them on that target. Use one identity per role. If the original readiness roles were installed in a disposable environment, review the one-action R1 difference and update the runtime role in place during the stopped window. Inspect effective privileges, including inherited roles, before boot.

| Identity | Required operations |
| --- | --- |
| Runtime | Read/aggregate identity, KB, chat, corpus and registry data within the selected database. Read migration state. Run existing startup index commands. Insert/read/revoke sessions and issue/consume bootstrap proofs. Insert/update/remove chats for turn persistence, CAS, compensation and deletion. Update `knowledge_bases` for the M-05 write-lease claim and release. Read/update the existing quota ledger for ownership, accounting and cooldown. |
| Provisioner | Insert/read the three users and Default KB rows. Read/insert/update the document registry for publication CAS, and read/insert/remove chunks for ingestion and failed-attempt cleanup. No quota or index grant. |
| Search administrator | Read, list and create search indexes or query the indexed vectors on the precreated `documents` namespace as allowed by the role. |
| Quota operator | Read, insert the initial ledger once and perform audited updates for pause, cooldown and worker recovery. |

MongoDB's collection-level `update` permits updates to any document and field in that collection. The runtime's KB grant covers lease acquisition via `findAndModify` and release via `update`. It also makes application ownership filters and the beta's refusal of KB mutations part of the security boundary. Likewise the runtime and quota operator can update ledger fields, so the role cannot prevent an in-place counter reset by someone holding either identity. There is no app reset route and the runtime cannot insert, delete, upsert a new row or drop the ledger. Use restricted secret custody, the isolated database, stop-before-start, and reviewed operator commands. Treat direct use or compromise of the runtime credential as a service and quota incident. Never reset in-place counters to resume service. MongoDB denies direct runtime user and corpus writes, new KB insertion/deletion and cross-database data access. Tenant and KB membership are enforced by the application when multiple testers share the beta database.

Run `MongoStore.ensure_indexes()` offline using the **runtime identity** before seed ingestion. The same identity must retain namespace `createIndex` rights because every startup reruns these checks. The setup administrator can inspect the resulting B-tree and TTL index definitions. Confirm the exact unique names and partial filters in `backend/database.py`, the document registry and chat turn-receipt indexes, and the `expires_at` TTL indexes on `sessions` and `oauth_exchanges`. The quota ledger uses only the normal unique `_id` index with no TTL.

With the **search administrator** on the precreated collection, use the following commands with mongosh from the approved release root. The pinned [vector index](../../../../infra/atlas/vector_index.json) specifies 768-dimensional cosine vectors and seven filters. Atlas Local 7.0.48 exercised the direct collection commands with the supplied role. The generic provisioner first uses `listCollections`, and its PyMongo `$listSearchIndexes` aggregation required a database-scoped grant in the local authorization test. Use the direct collection command to keep the grant scoped. If a managed target rejects it, stop for review and obtain a verified collection-scoped platform procedure. Never broaden privileges or overwrite an existing index as a recovery step.

```javascript
const betaDb = db.getSiblingDB('cyphr_beta_pilot01');
const {name, type, definition} = JSON.parse(require('node:fs').readFileSync('infra/atlas/vector_index.json', 'utf8'));
const scan = betaDb.runCommand({listSearchIndexes: 'documents'});
if (scan.ok !== 1 || String(scan.cursor.id) !== '0' || scan.cursor.firstBatch.length !== 0) {
  throw new Error('Inspect the existing index state before proceeding');
}
const creation = betaDb.runCommand({createSearchIndexes: 'documents', indexes: [{name, type, definition}]});
if (creation.ok !== 1) throw new Error('Search index creation was not confirmed');
```

Repeat the collection-scoped listing for a bounded interval of at most 120 seconds. Require the exact definition, `READY`, `queryable: true` and scoped positive and negative vector results. The provisioner and search administrator are short-lived. Revoke them after verification and keep quota operation under separate custody. Prove cross-database access and forbidden operations with the actual roles before activating.

The proposed corpus uses two fictional one-page PDFs with three exact questions covering a direct answer, a comparison and unavailable evidence. Review the wording, filenames, exact questions and generated PDF bytes before approval. The package has no real people, business documents or history. Use a fresh mode-0700 directory outside the checkout and the installed project interpreter, with no inherited secrets or dotenv. The helper has no network or database client entry point.

```bash
umask 077
PRIVATE_DIR=$(mktemp -d /tmp/cyphr-beta-operator.XXXXXX)
mkdir "$PRIVATE_DIR/pdfs"
PYTHON_DOTENV_DISABLED=1 PYTHONPATH=backend python infra/beta/prepare.py accounts "$PRIVATE_DIR/accounts.json"
PYTHON_DOTENV_DISABLED=1 PYTHONPATH=backend python infra/beta/prepare.py pdfs "$PRIVATE_DIR/pdfs"
sha256sum infra/beta/corpus-v1.json "$PRIVATE_DIR"/pdfs/*.pdf
```

Use a private interactive terminal. Enter each approved canonical email, display name and independently generated password of at least 20 characters. The helper stores only application-format hashes, generates immutable user and Default KB IDs and writes a mode-0600 Extended JSON bundle. Store it in approved custody. Use the provisioner to insert `users` and `knowledge_bases` from this bundle into the empty beta database. Verify exactly three password-only rows, exactly three distinct active Default KBs, canonical unique emails, and the intended user-to-KB assignment. Stop on a duplicate or partial import. Compare both collections with the original bundle and restore only missing expected rows after review. Do not rerun the generator to recover IDs or let anyone create accounts via the app. Supply each invited person only their own sign-in information and the exact approved question strings through an approved invitation channel. Never distribute the private bundle or other accounts' metadata.

With the approved corpus, Jina policy, allowance and outbound credential in place, the operator imports each reviewed PDF separately for each account using `Runtime.ingestion.process_and_store_document(filename, pdf_bytes, user_id, kb_id)` in a controlled provisioning process. Use the isolated provisioner URI and set `settings = Settings.from_env()` before constructing `Runtime(settings, MongoStore(settings.mongo))`. Keep `BETA_MODE=false` and `LLM_FREELLM_ENABLED=false` in the offline provisioning process. Call only the ingestion service, check the target DB explicitly, and close the runtime in `finally`. Do not start the ASGI app or its lifespan. Production startup deliberately rejects standard mode on a beta database. Refuse existing nonempty publications unless resuming the same exact PDF, account and KB. Seed through the managed path to get READY registry records with current published attempts and unmodified Jina passage vectors. Keep the app's public upload, deletion and KB-write routes closed.

After import, privately export `{ "registry": [...], "chunks": [...] }` in Extended JSON, with every row from `document_registry` and `documents` in the isolated DB. Exclude `embedding` in the document projection to keep the export small. Use the exact filenames, text, publication state and metadata; verify the persisted vectors separately with the index probe. The expected total is six registry rows and six chunks. No other source documents, scopes or historical attempts belong in this pilot. Generate and hash the candidate manifest offline after independent review of the export.

```bash
PYTHON_DOTENV_DISABLED=1 PYTHONPATH=backend python infra/beta/prepare.py manifest \
  "$PRIVATE_DIR/accounts.json" "$PRIVATE_DIR/publication.json" "$PRIVATE_DIR/pdfs" "$PRIVATE_DIR/manifest.json"
sha256sum "$PRIVATE_DIR/manifest.json"
```

The tool checks the reviewed PDF hash and extracted one-page chunk against the actual READY registry record, pinned embedding metadata, exact tenant and KB scopes, attempt and provenance. It uses the production approval hash function and hashes the exact UTF-8 questions. Do not manually add approval hashes for altered chunks. Store the reviewed PDF and manifest digests in the private change record. Startup requires the manifest's accounts to match the allowlist and verifies the database has just their password accounts and expected active Default KBs.

## 3. Start paused and verify

Keep `LLM_FREELLM_ENABLED=false` and provider approvals empty while verifying the service. If the cluster scope, credentials, index or approved manifest are unavailable, stop. With the quota operator and the service stopped, bootstrap the ledger once in the selected isolated DB. Check it is absent first. Use an acknowledged majority write.

```javascript
const ledger = db.getSiblingDB('cyphr_beta_pilot01').freellm_quota;
ledger.insertOne({ _id: 'freellm-v1', revision: 0, paused: true, days: {}, active: {}, next_start: 0, cooldown: 0 },
                 { writeConcern: { w: 'majority', wtimeout: 5000 } });
```

Start exactly one instance. An atomic majority-acknowledged claim requires the preexisting paused ledger and no prior `worker_id`. It writes the owner and MongoDB start time. Startup refuses a missing/unpaused ledger, an existing owner, or an uncertain write. The lock persists across process exit, automatic restarts, rollovers and clean shutdowns. It stays held if a mandatory index check fails after the claim. Render's restart or rolling redeployment machinery cannot clear it. A replacement started too early fails lifespan, never passes readiness and may be retried by the host. Keep the planned outage for replacements. Before activation, rehearse stopping the old service, preventing restarts or queued deploys, and confirming zero running instances before the operator clears the lock. If the selected Render service cannot enforce that sequence, leave it disabled. Use one worker and one instance pointed at the same ledger throughout. The lock coordinates only processes using that ledger, including after a configuration change.

Smoke-test certificate/hostname, CSP, `GET /health`, invite-only auth policy, three successful approved logins and logout, denied registration/OAuth, rejected unapproved origins and scope, disabled usage/catalog, and fixture registry/index counts. Test requests from the production apex, Vercel preview/default and Render alias are denied or lack access as appropriate. Keep the frontend and API URLs exact. No provider traffic is needed for these checks. A Render HTTP 200 health response means application startup completed. It does not attest MongoDB availability after startup, quota readiness, vector queryability, provider reachability or allowance.

Before enabling, obtain owner authorization for the approved build and isolated target, independent beta/privacy review and tester consent, pinned corpus/manifest review, proof of separate database permissions and verified provider conditions. Verify current terms, logging/retention/training and subprocessor policy for FreeLLM and Jina, confirmed zero-cost allowances with billing/top-ups disabled, provider limits and Render shared egress implications. If the provider's free allowance does not cover the requested ceiling, stop for the owner's decision. The app's quota cannot enforce a vendor-wide or shared-IP limit. Confirm the rollout and rollback controls, including stopping all workers on Render, using a paused ledger and retaining evidence. Changing flags to enabled triggers the replacement sequence below. Start with `paused:true`, verify the new owner, then obtain explicit permission to unpause. No live smoke test is part of this local readiness task.

## 4. Pause, restart, investigate and roll back

1. **Pause.** Use `{_id:'freellm-v1'}` with `{$set:{paused:true},$inc:{revision:1}}` and majority write concern. Require one matched row and a confirmed reread. An already admitted attempt can still be handed off within its 500 ms ticket and run to its 75-second deadline. A paused ledger blocks new FreeLLM attempts. If all outbound calls must stop, or the database write cannot be confirmed, stop the service immediately. A request already in progress can be uncertain, and the FreeLLM ledger pause alone does not block a Jina embedding that precedes admission. Keep `LLM_FREELLM_ENABLED=false` and remove withdrawn approvals on the next approved boot.
2. **Stop completely.** Disable pending deploy/restart actions and remove traffic. Stop the old Render service/process and verify zero running instances, no queued replacement and no old version serving traffic. Allow graceful drain of requests and the cooldown settlement task. A 75-second wire deadline, up to two five-second cooldown writes and a 120-second lease bound application bookkeeping. Wait at least 120 seconds after the last possible handoff if shutdown or drain was uncertain and confirm outstanding work is gone. Time alone cannot clear a worker lock or prove an upstream cooldown ended.
3. **Investigate an uncertain 429 or crash.** Keep the ledger paused. Match any acknowledged cooldown with the recorded deadline and upstream `Retry-After`. An unconfirmed cooldown can leave a zero or older `cooldown` in Mongo even after the 120-second lease expires. Require the owner and operator to verify provider/shared-egress eligibility with approved evidence and without probe inference. If the delay is known and independently verified, only extend the retained deadline via a majority `$max` and increment `revision`. If eligibility cannot be verified, keep the pilot disabled. Never infer recovery from a restart, a TTL, a missing lease or a UTC reset. Never rotate IPs, switch accounts, add retries or use a fallback to regain capacity.
4. **Unlock offline.** After confirmed termination and incident disposition, read existing `revision`, `worker_id`, `paused` and cooldown via the isolated operator identity. Use an exact comparison on those observed owner/revision values with `paused:true` and unset only `worker_id` plus `worker_started_at`, incrementing `revision`. Require one majority-acknowledged match and reread. On no match or uncertainty stop and reconcile with the latest ledger and process state. Keep all counters, cooldown, pacing and quota leases. If an uncertain chat write left KB writer leases after shutdown, keep them intact pending a separate M-05 offline recovery. Confirm stopped writers and drained database writes and use explicit expected-lease CAS under approved operator custody. The quota operator has no KB grant. The following is schematic using values read immediately before the write.

   ```javascript
   ledger.updateOne({ _id: 'freellm-v1', paused: true, worker_id: observedOwner, revision: observedRevision },
                    { $unset: { worker_id: '', worker_started_at: '' }, $inc: { revision: 1 } },
                    { writeConcern: { w: 'majority', wtimeout: 5000 } });
   ```

5. **Replace or resume.** Start one reviewed release with the same ledger and verify its new ownership and paused state. Unpause with a separately authorized majority comparison matching the new owner and observed revision, using `$set:{paused:false}` and `$inc:{revision:1}`. Keep any remaining cooldown. Recheck exact origin, allowlist, quota settings and manifest. Automatic recovery is intentionally unavailable even for a clean restart. A host that repeatedly restarts the process stays closed pending operator review.
6. **Rollback.** Roll back the frontend only to another beta artifact with the pinned origin and compatible API. Roll back backend code only to an approved release that retains the startup lock and the existing beta boundaries. An earlier backend that lacks the lock is eligible only for offline evaluation. If no compatible rollback exists, leave the service stopped and inference disabled. Retain the beta DB, manifest, lock, ledger and release evidence per approved retention. Do not switch beta traffic to the standard app or recreate the ledger to resume. Any DNS/traffic rollback is a separately authorized platform action.

## 5. Sanitized monitoring and activation record

Use platform readiness and restart counts, the static `GET /health` status with no proxy caching, and the isolated operator's redacted checks for lock presence, paused state, existence and timing of cooldown, and aggregate UTC counters. Alert on failed readiness, unexpected process count, unconfirmed cooldown, any store reservation error and sustained upstream 429s. For an authorized account, use uncached usage to verify the configured limits and classify `account`, `deployment`, `insufficient_reserve`, `upstream`, `busy`, `disabled` or `unavailable`. A rate-limit reason and HTTP status are enough for monitoring. Do not forward request bodies, headers, cookies, account IDs, lock IDs, hashes for private inputs, DB URIs, raw exceptions or upstream payloads to logs, analytics or alert destinations. Allowlist only state categories and aggregate timing/counts, restrict operator logs, and review the platform's access logging and retention separately before activation. Runtime resume requires the human release checklist even if monitoring returns healthy.
