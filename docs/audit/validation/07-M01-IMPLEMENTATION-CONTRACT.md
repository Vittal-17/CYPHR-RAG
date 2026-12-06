# 07 — Revised `M-01` Implementation Contract

> **Status:** Ready for execution (`APPROVED_FOR_REVISED_M01`). Do **not** implement in this validation mission.

---

## 1. Exact Scope & Confirmed Findings Addressed

`M-01` resolves the immediate Critical and Edge Security defects without coupling to `M-03`'s full `user_id`/`kb_id` redesign:
- **`SEC-001` (Critical):** Broad `VERCEL_ORIGIN_REGEX`, unbound CSRF Mode B, missing `Origin` bypass, unverified Mode A HMAC.
- **`SEC-002` (Critical):** OAuth pre-account takeover via unverified `/api/register` + implicit email linking, GitHub `/user` unverified email bypass, GitHub `?error=` 422 crash, `/user/emails` non-list 500 crash, email local-part case sensitivity.
- **`SEC-004` (High):** `backend/Dockerfile` `--forwarded-allow-ips *`, `X-Forwarded-Host` OAuth `redirect_uri` poisoning when `BACKEND_URL` is unset, `dynamic_key_func` stale-cookie IP fallback.
- **`SEC-005` (Medium):** Empty password/title acceptance and unbounded `ChatRequest.message` / `RegisterRequest.fullname`.
- **`SEC-006` (Medium):** Unhandled 500s (including corrupted `bcrypt` hash `ValueError`) bypassing `CORSMiddleware` and `SecurityHeadersMiddleware`.

---

## 2. Affected Files & Functions

| File | Target Symbols / Lines | Required Change |
|---|---|---|
| `backend/main.py` | `VERCEL_ORIGIN_REGEX`, `is_origin_allowed`, `CORSMiddleware` (`L160-233, 466-474`) | Replace open wildcard `VERCEL_ORIGIN_REGEX` with exact explicit origins (`FRONTEND_URL`, `ADDITIONAL_ALLOWED_ORIGINS`, `https://cyphr.cfd`, `https://www.cyphr.cfd`, dev localhost) or strict team-scoped preview regex only when `VERCEL_TEAM_SLUG` is explicitly configured. |
| `backend/main.py` | `create_csrf_token`, `verify_csrf_token`, `CSRFMiddleware` (`L350-450`) | Require valid `Origin` (or `Referer` origin fallback) on browser state-changing requests (`POST/PUT/PATCH/DELETE` without Bearer auth); verify HMAC signature in Mode A too; bind Mode B CSRF tokens to a server-issued CSRF secret/cookie or explicit origin+nonce binding rather than anonymous `GET /api/csrf` tokens usable cross-user. |
| `backend/main.py` | `get_canonical_backend_url` (`L235-251`) | Require `BACKEND_URL` in `IS_PRODUCTION`; never trust arbitrary `X-Forwarded-Host` in production. |
| `backend/main.py` | `dynamic_key_func` (`L42-56`) | Match `get_current_user` fallback order: if cookie JWT is invalid/expired, fall back to valid Bearer JWT before falling back to IP. |
| `backend/main.py` | `RegisterRequest`, `LoginRequest`, `ChatRequest`, `TitleRequest` (`L476-493, 1048-1050`) | Add Pydantic `Field(min_length=..., max_length=...)` bounds (e.g., `password >= 8` chars on register, `title` non-empty `1..200`, `message` `1..16000`, `fullname` `1..120`). |
| `backend/main.py` | `register`, `login`, `google_callback`, `github_callback` (`L533-606, 658-940`) | Canonicalize email with `.strip().lower()` everywhere; set `email_verified: False` on `/api/register`; in OAuth callbacks, **block** implicit linking if an existing account has `hashed_password` and `email_verified` is not `True` (return safe error / require verified login); in `github_callback`, always verify via `/user/emails` (`isinstance(emails_data, list)` guard), make `code` optional (`code: str | None = None`), and handle `error` query param gracefully. |
| `backend/main.py` | `login` (`L579-585`) & inner exception handling (`L117-123`) | Catch `ValueError` on corrupted `bcrypt` hash in `/api/login` (`401`); ensure unhandled route exceptions are caught **inside** `CORSMiddleware` + `SecurityHeadersMiddleware` so 500s preserve CORS and security headers. |
| `backend/database.py` | `ensure_m01_indexes()` (called in `lifespan`) | Create idempotent unique index on `users.email` (with pre-check/safe logging if legacy duplicates exist). |
| `backend/Dockerfile` | `CMD` (`L16`) | Replace `--forwarded-allow-ips *` with `--forwarded-allow-ips "${FORWARDED_ALLOW_IPS:-127.0.0.1}"` (via shell form or entrypoint). |
| `backend/.env.example` | Config docs | Document `BACKEND_URL` (required in prod), `FORWARDED_ALLOW_IPS`, and `ADDITIONAL_ALLOWED_ORIGINS`. |

---

## 3. Security Invariants & Compatibility

1. **Invariant 1 (Origin Trust):** No third-party `*.vercel.app` subdomain can pass `is_origin_allowed()`, `CORSMiddleware`, or `resolve_frontend_return_url()`.
2. **Invariant 2 (Account Ownership):** An unverified password registration (`email_verified: False`) can **never** be silently linked to an OAuth login (`google_callback` / `github_callback`), and an attacker's `hashed_password` can never grant access to an OAuth victim's account.
3. **Invariant 3 (Proxy & Header Trust):** `X-Forwarded-Host` cannot alter OAuth `redirect_uri` in production; `Dockerfile` does not trust `*` by default.
4. **Compatibility Preserved:** `cyphr.cfd` (`SameSite=Lax`) and explicitly configured Vercel mirror origins (`SameSite=None; Secure; Partitioned`) continue to authenticate and pass CSRF without regression.

---

## 4. Explicitly Excluded Changes

- `M-02` (`localStorage` / `/#token=` removal & JWT revocation) — **excluded** (requires `M-01` first and cross-origin exchange-code design).
- `M-03` (full `user_id` / `kb_id` / `knowledge_bases` / `vector_index.json` migration) — **excluded**.
- `M-06` (`main.py`/`services.py` modular split), `M-08`/`M-09` (RAG retrieval & citations), `M-11` (frontend UX).

---

## 5. Required Verification & Deterministic Acceptance Criteria

1. **Baseline Regression (inside `ragenv`):** `verify_security.py` passes `100%`; `frontend` `npm run lint`, `npx vitest run`, and `npm run build` pass `0` errors/warnings.
2. **New Negative Tests (must fail before fix, pass after):**
   - `https://cyphr-rag-evil.vercel.app` rejected (`403` / no `Access-Control-Allow-Origin`, rejected in `return_to`).
   - `CSRFMiddleware` rejects missing `Origin`+`Referer` on browser `POST`s, rejects forged Mode A cookie/header without valid HMAC, and rejects cross-user/unauthenticated Mode B replay.
   - Pre-registered unverified `[redacted test address]` (`[redacted test address]`) blocks OAuth takeover; `github_callback?error=access_denied&state=...` redirects cleanly to `/login?error=...` (not 422); non-list `/user/emails` returns safe error redirect (not 500).
   - `BACKEND_URL` unset in `IS_PRODUCTION` fails startup or rejects `X-Forwarded-Host: evil.attacker.com`; `backend/Dockerfile` does not contain `--forwarded-allow-ips *`.
   - Empty password (`""`) on `/api/register` and empty title (`""`) on `PATCH /api/chats/{id}/title` return `422`; corrupted `hashed_password` returns `401` (not `500`); unhandled route exception returns `500` **with** CORS + security headers.
3. **Database Prerequisite & Rollback:** Before enabling `users.email` unique index on production Atlas, run a read-only duplicate-email check; `M-01` code changes are cleanly revertible via `git revert` without destructive schema drops.
