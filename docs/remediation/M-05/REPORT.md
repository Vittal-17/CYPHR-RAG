# M-05 conversation integrity

Branch `feat/enterprise-rag-modernization`, base `c4d0093`. This mission covers the conversation persistence, list pagination and test-hygiene work in the validated roadmap. Chat routes resolve the authenticated user and KB, then delegate storage and optimistic concurrency to `ConversationService`. The existing retrieval service still generates responses and formats citations. Authentication, session binding, CSRF, provider selection and document visibility use their existing checks.

## Atomic writes and ordering

- First-turn `POST /chat` inserts one complete conversation only after generation succeeds. `POST /api/chats/new` still creates an explicitly requested empty conversation.
- Existing conversations use a conditional MongoDB update on `user_id`, `kb_id`, `chat_id`, live status and the version that was used to generate the response. The update atomically appends the user and assistant messages, advances the version, and persists any generated title and idempotency receipt.
- New conversations start at version 0 and a successful turn advances it by 1. Manual title edits advance the same version, so a concurrent turn cannot overwrite a manual title or silently commit against the old version. A committed pair appears in user-then-assistant order in the message array, with stable IDs and sequential zero-based positions. The assistant message includes the full response with its existing citation text.
- Only the short commit phase holds the existing durable KB write lease. A KB deleted during generation prevents the commit. An already-running write follows the existing KB drain and compensation protocol. Appends and title edits are scoped updates without upsert, so late writers cannot recreate a deleted chat.
- Deleting an unkeyed conversation removes the row. For a keyed conversation, a single update removes its title, transcript, citations and receipt payload hashes and leaves scoped identity, deletion time and the key hashes. This prevents a delayed first-turn replay from creating another chat. KB deletion sweeps these tombstones along with other chats.

## Client contract and retry

| Request or result | Behavior |
| --- | --- |
| Existing client with no new fields | Existing routes and payload fields are accepted. The server still checks the version it read before generation. Chat reads, explicit creation and successful turn responses add `version`. New stored messages add `id` and `sequence`. |
| `expected_version` | Optional nonnegative JSON integer within JavaScript's safe range on `POST /chat`. For the first turn, pass 0 or omit it. A mismatch or a lost conditional-update race returns HTTP 409. Fetch the current conversation before resubmitting against its new version. The server never automatically regenerates a stale turn. |
| `Idempotency-Key` | Optional case-sensitive header using 1–128 ASCII letters, digits, hyphens or underscores, starting with a letter or digit. The same key can be used independently by another user or in another KB. Within one user and KB, it identifies one successful request across all conversations, including first turns. |
| Replay | Send the same key and original message, chat selection, provider, model and version fields. An exact replay returns the original committed response, title, chat ID and version without invoking a provider. Reuse with a different payload or after the conversation was deleted returns 409. Concurrent matching requests can both generate while only one commits. The browser supplies a fresh key for each send in contexts supporting `crypto.randomUUID`. |
| Failure or cancellation | Generation failures and cancellation before persistence leave no new turn or receipt. A cancellation or lost acknowledgement at the write boundary can leave either the whole turn or no turn. Retry the exact keyed request to recover a committed result or attempt the write again if it did not commit. Older unkeyed callers should inspect existing history before retrying an ambiguous failure. An existing chat deleted before commit returns 404. |
| List pagination | `GET /api/chats` and `GET /api/documents` accept optional `limit` (1–200) and `offset` (nonnegative). A nonzero offset without a limit selects 50 results. A request with no pagination options keeps the original array response. Paged chats sort by newest creation time then chat ID. Documents sort by filename then document ID and keep the existing READY and legacy visibility rules. |

Receipts are stored in the same MongoDB document as the conversation. Majority writes persist the turn and receipt together. Majority reads resolve replays using the saved assistant message. Receipts and deleted-key tombstones have no automatic expiry while their KB exists. The MongoDB BSON document size limit still applies to each conversation.

## Migration and recovery

After M-03, take a database backup and stop and drain writers before applying. Use the existing MongoDB configuration and run from `backend/`.

```bash
python -m migrations.m05_conversation_versions --dry-run
python -m migrations.m05_conversation_versions --apply --writers-stopped --writes-drained
python -m migrations.m05_conversation_versions --dry-run
```

Review `pending` and `unsupported` before apply. The migration checks nonnegative integer versions and array-shaped histories, creates the scoped unique receipt index, and adds version 0 only to live legacy chats with no version. It preserves message order, IDs, ownership, citations and any already-versioned records. A missing version is also read as 0 for compatibility before backfill. Applying again after an interruption is safe with writers stopped and operations drained. A clean post-apply check reports zero pending and unsupported records.

When a chat write or compensation has an uncertain outcome, the corresponding KB lease remains in place. Reconcile the exact scoped record and receipt using majority reads. Recover a stranded lease using the M-03 expected-owner procedure only after writers are stopped and database operations have drained. For a KB already marked deleting, finish the existing KB deletion retry after lease recovery. Keep M-05 writers and readers together after serving M-05 traffic, since an older writer can bypass version checks and an older reader can expose tombstones. A rollback after traffic requires restoring the corresponding pre-M-05 snapshot with the prior code.

## Local verification

| Check | Evidence |
| --- | --- |
| Targeted backend | 43 modular tests passed, covering M-05, M-03 MongoDB/Atlas and the M-06 contract. The 17 focused legacy tests and all five timing regressions passed. |
| Full backend | 180 modular and 178 legacy tests passed with no skips. Real local MongoDB 7.0 and Atlas Local covered concurrent generation, stale versions, scoped idempotency, cancellation, uncertain writes, deletion, live and legacy pagination, migration, and storage and replay of a real READY-only vector citation. The legacy suite took 9.35 seconds after replacing real waits with asserted governor and retry timing. The proxy trust regression checks the default in the Dockerfile. |
| Frontend | 114 tests passed across ten Vitest files. Coverage of `src/main.jsx` reached 100% of lines, branches, functions and statements. The App mock uses the actual provider endpoint. ESLint and the Vite build passed. |
| Chromium | The M-05 flow passed password signup, first turn and follow-up, keyed replay without a second commit, rename, history and citation display after reload, deletion and rejected replay after deletion. The M-04 document flow also passed upload, duplicate replay, same-name deletion, reload and reupload. |
| Migration CLI | A disposable local database reported one pending legacy chat in dry run, one update during apply, and a clean second dry run. The original document, including citations, compared equal after removing the added version. |
| Patch | `git diff HEAD --check` passed. The complete patch applied with strict whitespace checks to a clean archive of `c4d0093`. Each patched file matched the workspace byte for byte. |

The full suites passed 472 tests, covering all 461 baseline tests and 11 new tests. These are fresh M-05 results from local CachyOS. The M-05 Chromium regression uses the installed Chromium and Vite, owned loopback servers, real local MongoDB and synthetic provider responses. Run from `backend/` with `python -m tests.e2e_browser.run_m05_chromium`. The previous cross-site HTTPS browser matrix remains historical. No production, cloud or paid provider verification was used.

## Patch inventory

`M-05.patch` includes the changes below. It excludes `docs/audit/` and patch and diff artifacts.

### Tracked modifications (14)

- `backend/app/api/chats.py`
- `backend/app/api/documents.py`
- `backend/app/api/schemas.py`
- `backend/app/core/lifecycle.py`
- `backend/app/domains/document_registry.py`
- `backend/database.py`
- `backend/tests/e2e_browser/run_m04_chromium.py`
- `backend/tests/test_m03_mongo_integration.py`
- `backend/tests/test_m06_architecture.py`
- `backend/verify_security.py`
- `frontend/src/components/ChatBox.jsx`
- `frontend/src/test/App.test.jsx`
- `frontend/src/test/ChatBox.test.jsx`
- `frontend/vite.config.js`

### New files (6)

- `backend/app/domains/conversations.py`
- `backend/migrations/m05_conversation_versions.py`
- `backend/tests/e2e_browser/run_m05_chromium.py`
- `backend/tests/test_m05_conversations.py`
- `docs/remediation/M-05/REPORT.md`
- `frontend/src/test/main.test.jsx`
