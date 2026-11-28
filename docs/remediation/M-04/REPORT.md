# M-04 document registry and ingestion

Branch `feat/enterprise-rag-modernization`, base `af2a954`. Implements the document registry, PDF validation and asynchronous offloading described in the validated roadmap and M-04 requirements. M-04R1 validates explicitly supplied standalone document IDs and includes a reusable Chromium lifecycle regression.

## Storage and concurrency

| State | Behavior |
| --- | --- |
| `INGESTING` | A registry record reserves the SHA-256 within `(user_id, kb_id)`. Chunks are staged under the immutable document ID and the active attempt token. The upload holds its existing durable KB write lease. |
| `READY` | A conditional update on the document, scope, status and attempt publishes the document after all chunk writes and the final KB check. MongoDB records the published attempt, chunk count, page count and embedding provenance. |
| `FAILED` | A confirmed processing failure leaves no staged chunks. Retrying the same content reclaims the record with a new attempt token and the same document ID. |
| `DELETING` | The status change hides a document before its chunk sweep. An active ingestion cannot be deleted by document ID. A failed sweep can be retried. |
| `DELETED` | The tombstone reserves the old ID and frees the hash so a later upload receives a new ID. KB deletion drains write leases and sweeps chunks, chats and registry records before removing the KB. |

The separate `document_registry` collection keeps the existing `documents` chunk collection and Atlas vector index in place. Unique indexes cover global `doc_id` and scoped content hashes. New chunk IDs are deterministic within a document. Chunk writes, registry changes and KB leases use majority write concern. Uncertain writes or cancellations retain the attempt and KB lease when cancellation occurs before confirmed publication or cleanup. A successful write whose reply is lost can already be published. A replay after confirmed publication returns the existing document instead of re-embedding it.

Atlas searches retain the existing scope, provenance and ranking settings. They exclude known in-flight, failed and deleting document IDs before vector selection, then use authoritative MongoDB registry state and the published attempt to filter the selected chunks. A stale index result can be dropped, so an in-flight state change can reduce the number of returned results. Before registry cutover, only unmarked legacy chunks can use the compatibility path. After backfill and process restart, the registry is required for legacy chunks too.

## Input limits and HTTP compatibility

- The route accepts case-insensitive `.pdf` filenames, strips path components and replaces unsupported characters. Inputs are checked for PDF magic, encryption, parser errors, pages, extractable text, bytes and chunk count.
- An app admits two uploads at a time. Multipart spooling is capped at the configured file limit plus 64 KiB of form overhead and receives a 30-second read deadline. Parsing and chunk preparation run off the event loop, with two parser slots and a 5-million-character extraction ceiling. A timed-out or cancelled request cannot release its parser slot while the thread is still executing. Python cannot forcibly terminate a parser thread.
- Ingestion has a 120-second asynchronous deadline, alongside existing provider retry and transport limits. Embedding batches and MongoDB inserts are capped at 500 chunks each. The default embedding batch remains 50. Known failure after a staged batch sweeps that attempt before permitting another one. Password hashing and verification use FastAPI's bounded worker pool.
- Existing paths and methods remain. `GET /api/documents` returns published records and adds `status` and `page_count` to the existing `doc_id`, `filename` and `kb_id`. The successful upload response preserves its fields and adds `status` and `page_count`. The first accepted filename is canonical for matching content in a KB. An in-flight duplicate returns 409, and identical bytes in different KBs or users are independent.
- The frontend updates and deletes rows by document ID. The temporary filename fallback resolves an unambiguous, scoped name to an ID. Ambiguity returns 409. No existing chat or citation records are rewritten.
- Standalone callers can omit `doc_id` for automatic assignment. An explicit ID must pass the existing `is_valid_id` predicate as supplied. Invalid values raise `ValueError` before standalone initialization, registry writes or KB lease acquisition. Valid explicit IDs retain their original value.

## Offline migration and recovery

Use a backup or snapshot, complete M-03 first, and stop all API and standalone writers before applying M-04. Confirm outstanding MongoDB operations have drained. Run from the backend directory with the intended database selected through the existing configuration.

```bash
python -m migrations.m04_document_registry --dry-run
python -m migrations.m04_document_registry --apply --writers-stopped --writes-drained
python -m migrations.m04_document_registry --dry-run
```

Review the preflight counts and resolve inconsistent owners, invalid IDs, orphaned managed chunks or recoverable operations before applying. The command backfills one READY record per consistent legacy document and writes a cutover marker only after verification. It preserves chunks, embeddings, legacy filenames, IDs and chat/citation payloads. Legacy page counts reflect the highest stored page. Original PDF bytes are unavailable, so legacy records have no SHA-256 and cannot participate in content-hash deduplication. Restart M-04 readers only after the post-apply check is clean. Rerun apply after an interrupted backfill under the same stopped-and-drained conditions. Before M-04 writes, the additive metadata leaves the old chunks readable by the prior release. After M-04 traffic, keep M-04 readers during recovery or restore the pre-cutover snapshot with the corresponding code. An older reader could expose staged M-04 chunks.

For an interrupted `INGESTING` attempt, inspect the scoped registry record and the KB's active leases while writers are stopped and database operations drained. Recover the exact recorded attempt and lease before releasing its KB lock.

```bash
python -m migrations.m04_document_registry \
  --recover USER_ID KB_ID DOC_ID ATTEMPT LEASE_ID --writers-stopped --writes-drained
```

Recovery deletes only the matched unpublished attempt's chunks, confirms the sweep, marks it FAILED and releases the expected KB lease. When publication may have succeeded, check registry and chunk integrity first. If the document is READY and consistent, use the M-03 offline expected-owner procedure for a stranded lease. That procedure also covers cancellation before a registry claim was written and uncertain deletion leases. Resume a DELETING document by ID after recovering any stranded lease. If its KB is deleting, retry KB deletion after lock recovery. Never clear a lease merely because its timestamp has expired.

## Local verification

| M-04R1 check | Fresh result |
| --- | --- |
| Targeted backend | 43 passed with no skips. Before the fix, the new test reproduced acceptance of a whitespace-padded ID. After the fix, seven malformed forms were rejected by both standalone and domain entry points. The test checked the registry, indexes, chunks and complete KB record for changes and verified that no embeddings were requested. |
| Full modular backend | 171 passed with no skips. Includes real MongoDB 7.0 and Atlas Local, using synthetic providers and loopback-only verification. Covered PDF and batch limits, the event-loop health check during a paused 200-page parse, cancellation, concurrent duplicate claims and deletion, uncertain writes and recovery, migration and citation preservation, registry-gated vector retrieval, and middleware and OpenAPI contracts. |
| Full legacy backend | 178 passed with no skips. Together the backend suites passed 349 tests, including all 348 M-04 baseline backend tests and the new standalone regression. |
| Chromium | Passed against the actual frontend and local backend. The test verified password registration, uppercase PDF upload, idempotent replay, a completed HTTP 200 DELETE for the first of two same-name document IDs, completed row removal, the deleted record's tombstone and chunk sweep, the survivor's ID after reload, and reupload of the deleted bytes under a new ID. The first M-04R1 harness run exposed that the upload input unmounts during the success state. The passing retry waited for it to remount before each upload. |
| Patch | `git diff HEAD --check` passed. The patch applied with strict whitespace checks to a clean archive of `af2a954`. Every patched file matched the workspace byte for byte. |

The original M-04 run passed 348 backend and 112 frontend tests. Its frontend evidence includes the same-name ID selection unit test, ESLint and the Vite build. Its migration CLI dry run, apply and clean post-apply dry run are historical evidence, alongside the fresh migration regression in the modular suite. The broader browser matrix and frontend unit suite were outside the M-04R1 rerun. The M-01 through M-03 and M-06 reports cover earlier cross-origin authentication, provider quarantine and deployment checks. All M-04R1 verification ran on local CachyOS with synthetic provider fixtures.

Run the Chromium regression from `backend/` using the installed Python and frontend dependencies, Chromium and MongoDB on `127.0.0.1:27028`.

```bash
python -m tests.e2e_browser.run_m04_chromium
```

The harness starts owned loopback backend and Vite processes, uses synthetic credentials and embeddings, and drops its disposable database at exit. Chromium DevTools Protocol events record completed browser responses. The test verifies the exact DELETE path and counts document rows independently from the remove buttons.

## Patch inventory

`M-04R1.patch` contains the complete M-04 changes and M-04R1 corrections listed below. It excludes `docs/audit/` and all patch and diff artifacts.

### Tracked modifications (19)

- `backend/app/api/authentication.py`
- `backend/app/api/documents.py`
- `backend/app/domains/ingestion.py`
- `backend/app/domains/knowledge_bases.py`
- `backend/app/domains/retrieval.py`
- `backend/config.py`
- `backend/database.py`
- `backend/services.py`
- `backend/tests/app_support.py`
- `backend/tests/e2e_browser/run_chromium_e2e.py`
- `backend/tests/test_m01_mongo_integration.py`
- `backend/tests/test_m02b_provider_privacy.py`
- `backend/tests/test_m03_mongo_integration.py`
- `backend/tests/test_m03_unit.py`
- `backend/verify_security.py`
- `frontend/src/App.jsx`
- `frontend/src/components/KnowledgeBaseModal.jsx`
- `frontend/src/hooks/useDocumentUpload.js`
- `frontend/src/test/components.test.jsx`

### New files (5)

- `backend/app/domains/document_registry.py`
- `backend/migrations/m04_document_registry.py`
- `backend/tests/e2e_browser/run_m04_chromium.py`
- `backend/tests/test_m04_ingestion.py`
- `docs/remediation/M-04/REPORT.md`
