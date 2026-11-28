# M-06 backend modularization

## Scope

- Branch `feat/enterprise-rag-modernization`, base `105c853`.
- The validated roadmap puts M-06 ahead of M-04. The starting regression baseline in the M-03 report was 328 backend and 111 frontend tests.
- The ASGI application uses six routers and 27 operations across 23 paths. `backend/main.py` went from 2,572 to 65 lines. The standalone `services.py` entry points delegate to the extracted ingestion and retrieval services.
- The baseline already had a single `JinaEmbeddingProvider`. Shared vector validation now rejects booleans and non-finite values as specified by M-06.

## Responsibilities and dependency directions

| Module | Responsibilities |
| --- | --- |
| `main.py` | Compose FastAPI, include the routers, register middleware and handlers, and retain the local Uvicorn and offline KB recovery entry points. |
| `app/core/lifecycle.py` | Load validated settings and assemble request security, identity, KB operations, MongoDB, ingestion, retrieval, and provider clients. Check connectivity and mandatory indexes before serving. Close owned resources on shutdown or startup failure. |
| `app/api/` | Define HTTP endpoints for system and CSRF, authentication and OAuth, provider catalog, knowledge bases, documents and upload, and chats. `schemas.py` owns the request models. |
| `app/core/security.py`, `middleware.py`, `dependencies.py`, `rate_limits.py` | Share cookie and Bearer credential resolution across authentication, CSRF, and throttling. Apply origin, cookie, CSRF, session-binding and response-header rules. |
| `app/domains/identity.py` | Own the worker's OAuth state and persisted session and exchange operations. Resolve OAuth identities by immutable provider subject and enforce index readiness. |
| `app/domains/knowledge_bases.py` | Scope KBs to their owner, coordinate write and delete leases, preserve retryable tombstones, and provide offline expected-owner recovery. |
| `app/domains/ingestion.py`, `retrieval.py` | Parse and chunk PDFs, preserve embedding provenance, write scoped chunks, and perform scoped Atlas retrieval and LLM calls. Existing chunking, prompts, retrieval parameters and citations carry through the split. |
| `database.py`, `config.py` | Own collections, MongoDB options and index verification. Centralize environment parsing, production validation and standalone migration defaults. |
| `auth.py`, `embeddings.py`, `llm_providers.py`, `provider_privacy.py` | Implement password and JWT primitives, Jina quota handling, model selection and provider transports. The app owns the provider caches and keeps approval, key, and destination enforcement on the request path. |

The permitted direction is composition → routers and lifespan → shared request helpers and domain services → database, configuration, signing primitives and provider adapters. Domain services receive their dependencies at construction. Routers and middleware get the configured runtime from `app.state`. Domain services may share security primitives. Lower-level adapters do not import the application or its routers, and no app module imports `main`. The standalone migration, recovery and service entry points lazily acquire resources outside the ASGI lifespan. Maintenance mode, additional trusted origins, provider approvals and provider credentials retain their existing point-of-use environment lookups.

## Preserved contracts

- The 13 GET, 9 POST, 2 PATCH and 3 DELETE operations match the pre-refactor capture by path, method and endpoint name. The full OpenAPI document is identical, including the 12 component schemas and multipart upload definition. The original endpoint groups retain every relative ordering that can affect dispatch.
- Middleware runs outside-in as CORS → security headers → CSRF and session binding → inner error handling. Cookie and Bearer conflicts, session revocation, bound-CSRF checks, error redaction and the fallback and exchange exceptions keep their original behavior.
- The shared password-session issuance path retains the response fields, cookie flags, rotation behavior and proof binding for registration and sign-in. Provider validation still precedes any chat utility call.
- Resource scoping uses immutable `user_id` and `kb_id`. The file and chat paths keep the same lease, compensation and uncertain-write handling. The existing offline KB recovery import remains available from `main`.
- Docker, Procfile and direct-Python Uvicorn options remain compatible. M-01 and M-03 migrations obtain their default collections on invocation. The Atlas index definition remains compatible.

## M-06R1 correction

`services.extract_text_from_pdf` loads the standalone environment on a call that omits `max_pages`. The wrapper forwards explicit limits directly to the parser. Imports remain side-effect-free, and app ingestion still passes the page limit captured at lifespan startup.

A clean subprocess constructs a two-page PDF and uses a synthetic `.env` with `MAX_PDF_PAGES=1`. The test verifies that an explicit limit of two reaches text validation without loading the environment, and that the first call using the default rejects the PDF at the configured limit. Before the correction, the default call reached text validation and failed the new assertion. After the correction, all 12 targeted architecture and configuration tests passed.

The initial sandboxed architecture run timed out after four tests. The rerun with local socket access and loopback-only networking completed in 4.83 seconds. The full modular and integration backend suite passed all 162 tests in 36.93 seconds with real local MongoDB and Atlas Local.

The legacy security and RAG suite passed all 178 tests in 138.69 seconds. In total, 340 backend tests passed with no skips. The 111 frontend tests and browser checks below were verified during the original M-06 run. The revision did not rerun them.

`git diff HEAD --check` passed. The complete revision patch applied with strict whitespace checking to a clean `105c853` archive, and all 42 applied files matched the workspace byte for byte.

## Original M-06 verification (historical for M-06R1)

| Check | Result |
| --- | --- |
| Backend modular and integration regression | 161 passed, comprising 150 existing tests and 11 M-06 tests. No skips. Real local MongoDB 7.0 on loopback port 27028 and Atlas Local 7.0 on loopback port 27029 exercised the existing migration, restart, ownership, lease-recovery and vector-search cases. |
| Legacy security and RAG regression | 178 passed. No skips. |
| Frontend regression | 111 passed across 9 Vitest files. ESLint and the Vite production build passed. |
| API and lifespan | Compared with the baseline route inventory and OpenAPI capture. Verified import with an empty application environment, dependency directions and acyclicity, per-app resource ownership, and cleanup on clean shutdown and failed startup. |
| Deployment and migrations | Verified `main:app` in a real Uvicorn process restart, the direct Python launch arguments, the offline recovery import, and the Dockerfile and Procfile targets. M-01 and M-03 dry-run and apply, both M-03 pre-traffic rollback modes, and Atlas vector-index validation passed. |
| Existing Chromium browser harness | The local Vite app and synthetic OAuth endpoints passed Google and GitHub sign-in, cookie reload and logout/reload under the existing browser traffic allowlist. |
| Supplemental Chromium cross-site HTTPS check | Using the same local HTTPS stub, an ephemeral CA and an isolated Chromium profile with third-party-cookie phaseout, verified partitioned HttpOnly access cookies, CSRF cookie partitioning and rotation, cookie persistence after reload, stale-binding rejection, rejected stale-CSRF writes, a scoped chat write and logout. |
| Whitespace and export | `git diff HEAD --check` passed. The complete patch applied with strict whitespace checking to a clean `105c853` archive. Each patched file matched the workspace byte for byte. |

**Combined regression total** — 450 passed, including all 439 baseline tests.

The stock Chromium/Firefox Playwright HTTPS matrix was unavailable locally. The existing virtual environment lacks Python Playwright and its browser cache, and Firefox is absent. The earlier M-02 and M-03 reports document historical matrix runs. The fresh Chromium CDP checks above are the browser evidence for M-06.

## Changed-file inventory

The complete `M-06R1.patch` includes the 42 paths below. It excludes `docs/audit/` and patch or diff artifacts. HEAD remains at `105c853` on `feat/enterprise-rag-modernization`.

### Tracked modifications (20)

- `backend/auth.py`
- `backend/config.py`
- `backend/database.py`
- `backend/embeddings.py`
- `backend/llm_providers.py`
- `backend/main.py`
- `backend/migrations/m01_identity_migration.py`
- `backend/migrations/m03_identity_migration.py`
- `backend/provider_privacy.py`
- `backend/services.py`
- `backend/tests/e2e_browser/cross_site_stub_server.py`
- `backend/tests/e2e_browser/stub_server.py`
- `backend/tests/test_m01_mongo_integration.py`
- `backend/tests/test_m01_security.py`
- `backend/tests/test_m02_mongo_integration.py`
- `backend/tests/test_m02b_provider_logging.py`
- `backend/tests/test_m02b_provider_privacy.py`
- `backend/tests/test_m03_mongo_integration.py`
- `backend/tests/test_m03_unit.py`
- `backend/verify_security.py`

### New files (22)

- `backend/app/api/authentication.py`
- `backend/app/api/chats.py`
- `backend/app/api/documents.py`
- `backend/app/api/knowledge_bases.py`
- `backend/app/api/providers.py`
- `backend/app/api/schemas.py`
- `backend/app/api/system.py`
- `backend/app/core/context.py`
- `backend/app/core/dependencies.py`
- `backend/app/core/http.py`
- `backend/app/core/lifecycle.py`
- `backend/app/core/middleware.py`
- `backend/app/core/rate_limits.py`
- `backend/app/core/security.py`
- `backend/app/domains/identity.py`
- `backend/app/domains/ingestion.py`
- `backend/app/domains/knowledge_bases.py`
- `backend/app/domains/retrieval.py`
- `backend/tests/__init__.py`
- `backend/tests/app_support.py`
- `backend/tests/test_m06_architecture.py`
- `docs/remediation/M-06/REPORT.md`
