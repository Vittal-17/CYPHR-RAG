# M-01 Remediation Report (`SEC-001`, `SEC-002`, `SEC-004`, `SEC-005`, `SEC-006`)

- **Branch:** `feat/enterprise-security-dual-auth`
- **Baseline Commit:** `8295d4e3a6bb671e3664d80ae24fd9ad33214fa9`
- **Verdict:** `M01_COMPLETE_AND_VERIFIED` (unit/mocked suites, real MongoDB 7.0 integration suite, and local browser cross-origin integration flow all passed)

---

## 1. Finding Closure Summary (Including Corrective Pass)

| Finding | Severity | Status | Key Changes |
|---|---|---|---|
| `SEC-001` | CRITICAL | **Closed** | Removed **all** Vercel origin regexes (`VERCEL_ORIGIN_REGEX` / `allow_origin_regex`); enforced exact configured trusted origins (`FRONTEND_URL`, `ADDITIONAL_ALLOWED_ORIGINS`, `https://cyphr.cfd`, `https://www.cyphr.cfd`, exact `https://<VERCEL_PROJECT_NAME>.vercel.app`), and excluded implicit localhost/HTTP development origins when `IS_PRODUCTION` is True. Strictly validated production `FRONTEND_URL`, `BACKEND_URL`, and `ADDITIONAL_ALLOWED_ORIGINS`. Hardened `resolve_frontend_return_url()` to accept clean origins only. Bound CSRF tokens to unique JWT `sid` (`session_id`) + `subject` + `origin` (`_csrf_binding`), preventing same-user cross-session replay; added CSRF renewal on `/api/login`, `/api/register`, and `/api/logout` (synced in `frontend/src/main.jsx`); resolved `GET /api/csrf` origin safely when `Origin`/`Referer` are omitted; enforced dual-auth cookie+Bearer CSRF checks. |
| `SEC-002` | CRITICAL | **Closed** | Canonicalized email addresses (`.strip().lower()`) across registration, login, JWT lookup, and OAuth callbacks. Set `email_verified: False` on `/api/register`. Removed residual email-only OAuth linking and provider-subject reassignment in `_find_or_create_oauth_user()`, and blocked ambiguous legacy mixed-auth accounts (`hashed_password` + OAuth provider without `ownership_verified: True`) on both `/api/login` (`403`) and OAuth callbacks. Enforced stable provider IDs (`sub` / `id`), mandatory GitHub `/user/emails` verification with `isinstance(..., list)` guard, graceful `?error=` / missing `code` redirects, `DuplicateKeyError` race handling, and bounded (`OrderedDict`, `OAUTH_STATE_MAX_ENTRIES`) single-use OAuth state bound to browser transaction nonce (`*_oauth_tx`), provider, return origin, and callback URI. |
| `SEC-004` | HIGH | **Closed** | Removed `--forwarded-allow-ips *` from `backend/Dockerfile` (defaults to `127.0.0.1` via `${FORWARDED_ALLOW_IPS:-127.0.0.1}`). Required validated `https://` `BACKEND_URL` and `FRONTEND_URL` in production (`lifespan` + `get_canonical_backend_url()`), never trusting `X-Forwarded-Host` in production. Unified auth, CSRF, and rate-limit identity resolution via `resolve_request_credentials()`, rejecting conflicting cookie vs Bearer subjects (`401`) and falling back to valid Bearer JWTs before IP in `dynamic_key_func()`. |
| `SEC-005` | MEDIUM | **Closed** | Added Pydantic `Field` bounds and whitespace validators on `RegisterRequest` (`fullname` `1..120`, `password` `8..1024`), `LoginRequest`, `GoogleAuthRequest`, `ChatRequest` (`message` `1..16000`), and `TitleRequest` (`title` `1..200`). |
| `SEC-006` | MEDIUM | **Closed** | Added `InnerErrorHandlingMiddleware` inside `CSRFMiddleware`, `SecurityHeadersMiddleware`, and `CORSMiddleware` so unhandled `500` responses retain CORS and security headers. Hardened `auth.verify_password()` and `/api/login` to catch corrupted bcrypt hashes (`ValueError`/`TypeError`) and return `401`. |

---

## 2. Database Indexes & Idempotent Migration

- **Mandatory Fail-Closed Index Enforcement (`backend/database.py`):** `ensure_m01_indexes()` runs during `lifespan` startup, pre-checking for canonical email duplicates and non-canonical legacy emails before creating `uniq_users_email` (`unique=True`) and partial unique indexes `uniq_users_oauth_google` / `uniq_users_oauth_github`. Authenticated operations require `M01_INDEX_STATUS == "ready"` (failing closed with `503` when `"uninitialized"` or `"failed"`).
- **Offline Migration (`backend/migrations/m01_identity_migration.py`):**
  - **Prerequisites:** Suspend application writes, take a full MongoDB backup/snapshot, and run `python -m migrations.m01_identity_migration --dry-run` first.
  - **Preflight & Redaction:** Detects email collisions, collisions across both legacy `(auth_provider, provider_id)` and `oauth_providers.<provider>`, ambiguous mixed-auth accounts, and `orphan_ownership_candidates` (count only; raw emails/provider IDs are redacted from CLI output).
  - **Apply (`--apply`):** Aborts (`status: "blocked_collisions"`, exit code `1`) on any collision. Preserves exact known ownership (`documents.user_email`, `chats.user_email` for migrating `users` docs) **before** updating `users.email`; never infers or transfers orphan ownership based solely on canonical email similarity. Enforces `ensure_m01_indexes()` last.

---

## 3. Verification Evidence

### Automated Checks Executed
- **Backend Unit & In-Memory Suite (`cd backend && /home/vittal/Projects/CYPHR-RAG/ragenv/bin/python -m pytest verify_security.py tests/test_m01_security.py -q --tb=short`):**
  - **Result:** `197 passed` (`178` in `backend/verify_security.py` + `19` isolated M-01 negative & migration tests in `backend/tests/test_m01_security.py`).
  - **Test Isolation:** `backend/tests/test_m01_security.py` monkeypatches `dotenv.load_dotenv` before importing backend modules so `backend/.env` cannot restore production configuration.
- **Real MongoDB 7.0 Integration Suite (`cd backend && /home/vittal/Projects/CYPHR-RAG/ragenv/bin/python -m pytest tests/test_m01_mongo_integration.py -v --tb=short`):**
  - **Result:** `7 passed` against local MongoDB 7.0.48 (`mongodb://127.0.0.1:27028/cyphr_m01_test`), verifying unique/partial indexes, concurrent `/api/register` race handling, migration `--dry-run`/`--apply`/idempotency/provenance-gated interruption recovery, destination ownership collision blocking, orphan isolation, startup collision rejection (`503`) including cross-schema provider collisions, session-bound CSRF rotation, and OAuth state replay.
- **Local Browser Same-Site Cross-Origin Integration (`http://127.0.0.1:5173` -> `http://127.0.0.1:8000`):**
  - **Result:** Verified Register -> Authenticated Chat UI -> Log out -> Sign in with zero console errors. (Note: `127.0.0.1:5173` -> `127.0.0.1:8000` is same-site cross-origin; genuinely cross-site `SameSite=None; Secure` HTTPS flows such as `vercel.app` -> `onrender.com` are not covered by local HTTP browser testing.)
- **Frontend (`cd frontend && npm run lint && npx vitest run && npm run build`):**
  - **Result:** ESLint `0` warnings/errors, `86/86` Vitest tests passed, Vite production build succeeded.
- **Formatting (`git diff --check`):** Passed with exit code `0`.

### Mocks vs. Real Integration
- **Mocked / In-Memory:** `verify_security.py` uses `unittest.mock`; `tests/test_m01_security.py` uses `InMemoryCollection`. Google/GitHub OAuth HTTP exchanges use mocked/stubbed providers.
- **Real Integration:** `tests/test_m01_mongo_integration.py` ran against real MongoDB 7.0.48 (`127.0.0.1:27028`), and the browser flow ran against live local `uvicorn` (`127.0.0.1:8000`) + `vite preview` (`127.0.0.1:5173`).

---

## 4. Rollback & Residual Risks

- **Rollback:** Code changes are revertible via `git revert`. **Do not** drop unique indexes (`uniq_users_email`, `uniq_users_oauth_*`) on a live database with writes active; restore from the pre-migration backup/snapshot if schema rollback is required.
- **Residual Risks / Operational Constraints:**
  - **Single-Worker / Replica Limitation:** `_oauth_state_store` is process-local (`--workers 1` enforced in `Dockerfile` and `lifespan`). Horizontal scaling (multiple replicas or workers) is unsupported until OAuth state is moved to a shared store (Redis/MongoDB).
  - **Historical OAuth-Linked Password Accounts & M-02 Dependency:** Accounts that had both `hashed_password` and OAuth (`auth_provider` / `oauth_providers`) without `ownership_verified: True` are quarantined (`403` on `/api/login`, OAuth, and `get_current_user()`). Before reopening production, legacy credentials/JWTs for affected accounts must be invalidated (`M-02` revocation dependency), and recovery requires out-of-band ownership verification before binding `oauth_providers.<provider>` and setting `ownership_verified: True`.
  - **Orphan Ownership:** Non-canonical `documents.user_email` / `chats.user_email` records without a matching migrating `users` document are left untouched and counted in `orphan_ownership_candidates` for manual provenance resolution.
