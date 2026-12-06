# 03 — Independent Security Verification

All security findings were verified directly against `backend/main.py`, `backend/auth.py`, `backend/services.py`, `backend/llm_providers.py`, `backend/Dockerfile`, `frontend/src/main.jsx`, `frontend/src/App.jsx`, `frontend/src/utils/token.js`, `frontend/index.html`, `frontend/vercel.json`, `frontend/Caddyfile`, and `frontend/public/privacy.html`.

---

## 1. Critical Findings Corroboration

### `SEC-001` — Broad `VERCEL_ORIGIN_REGEX`, Unbound CSRF Mode B, Unverified Mode A (`CONFIRMED — CRITICAL`)
- **Verified Implementation (`backend/main.py:160-162, 225-233, 384-427, 466-474, 495-498`):**
  - `VERCEL_ORIGIN_REGEX` matches `^https://(cyphr-rag|cyphr-rag-[a-zA-Z0-9_\-]+)\.vercel\.app$`, which dynamically matches any third-party Vercel project named `cyphr-rag-*` (confirmed `https://cyphr-rag-evil.vercel.app` -> `True`).
  - Used in `CORSMiddleware` (`allow_credentials=True`), `is_origin_allowed()` (CSRF origin check), and `resolve_frontend_return_url()` (OAuth `return_to` redirect).
  - **Concrete Exploit Chain (Zero-Cookie Dependency):** An attacker hosting `https://cyphr-rag-evil.vercel.app` tricks an authenticated victim into visiting `/api/auth/google/login?return_to=https://cyphr-rag-evil.vercel.app`. Because `is_origin_allowed` returns `True`, Google OAuth completes and the backend redirects (`307`) to `https://cyphr-rag-evil.vercel.app/#token=<jwt>`, exfiltrating the victim's 24h JWT directly to attacker-controlled JS.
  - **CSRF Middleware Defects:**
    - If `Origin` header is omitted (`origin` is `None`), `if origin and not is_origin_allowed(origin):` is skipped (`Referer` is not checked).
    - Mode B (`else:` when `csrf_cookie` is absent and no Bearer header is sent) calls `verify_csrf_token(csrf_header)`, which only checks HMAC signature + 24h timestamp (`create_csrf_token()` is unbound to any user/session and is served unauthenticated at `GET /api/csrf`).
    - Mode A (`if csrf_cookie:`) checks `hmac.compare_digest(csrf_cookie, csrf_header)` without calling `verify_csrf_token()`.
- **Prerequisites & Mitigations:** `SameSite=Lax` on `cyphr.cfd` mitigates cross-site cookie CSRF in modern browsers, and CHIPS `Partitioned` isolates `SameSite=None` cookies per top-level site in supporting browsers, **but neither mitigates the `return_to` OAuth token exfiltration via `VERCEL_ORIGIN_REGEX`**.

### `SEC-002` — OAuth Pre-Account Takeover (`CONFIRMED — CRITICAL`)
- **Verified Implementation (`backend/main.py:533-606, 728-745, 819-916`):**
  - `POST /api/register` creates an unverified account with `hashed_password` and no `email_verified` flag (`L539-551`), and preserves email local-part case.
  - `google_callback` (`L732-740`) and `github_callback` (`L903-911`) query `users_collection.find_one({"email": email})`. When a pre-existing password account matches, neither callback checks `email_verified` nor clears `hashed_password`. Both issue a JWT for that `user` document.
  - **Realistic Impact:** An attacker who pre-registers `[redacted test address]` with a known password retains full `/api/login` access to all documents and chats uploaded by the victim after the victim signs in via Google or GitHub.
  - **Additional Confirmed Defects in `github_callback`:** `L877-880` skips `/user/emails` (and its `verified` check) whenever GitHub `/user` returns a non-null `email`; `L820` requires `code: str` so `?error=access_denied` returns `422` instead of `/login?error=...`; `L887` iterates `emails_data` assuming a list, crashing `500` (`AttributeError`) on error dict responses.

---

## 2. High & Medium Security Findings Verification

| ID | Original | Revised | Verification Summary & Nuance |
|---|---|---|---|
| `SEC-003` | HIGH | **HIGH (`CONFIRMED`)** | `localStorage` (`token.js`) + OAuth `/#token=` (`main.py:746,917`) + no server-side revocation on `/api/logout` (`L941-953`). Note: removing `localStorage`/Bearer fallback requires preserving cross-origin privacy-browser compatibility (e.g. via single-use OAuth exchange code or same-origin proxy). |
| `SEC-004` | HIGH | **HIGH (`CONFIRMED`)** | `backend/Dockerfile:16` hardcodes `--forwarded-allow-ips *`. `get_canonical_backend_url` trusts `X-Forwarded-Host` when `BACKEND_URL` is unset (`L246`). `dynamic_key_func` (`L43-56`) falls back to IP when a stale `access_token` cookie accompanies a valid Bearer JWT. |
| `SEC-009` | HIGH | **HIGH (`CONFIRMED`)** | Raw retrieved chunks (`</context>` breakout), `all_filenames`, and `query` are interpolated inside `role: "system"` (`services.py:366-411`). Moving `<context>` to `role: "user"` is necessary for instruction-hierarchy separation, **not** a complete prompt-injection cure by itself. |
| `SEC-005` | MEDIUM | **MEDIUM (`CONFIRMED`)** | `RegisterRequest.password` (`L479`), `TitleRequest.title` (`L1049`), and `ChatRequest.message` (`L489`) lack length bounds; empty `""` password and title are accepted. |
| `SEC-006` | MEDIUM | **MEDIUM (`CONFIRMED`)** | Starlette's `ServerErrorMiddleware` wraps outside `CORSMiddleware` and `SecurityHeadersMiddleware`; unhandled 500s (including `bcrypt` `ValueError` on corrupted hashes at `L580`) omit CORS and security headers. |
| `SEC-007` | MEDIUM | **MEDIUM (`CONFIRMED`)** | Flat per-user `documents`/`chats` pool keyed by mutable `user_email` with no `knowledge_bases` (`kb_id`) isolation. |
| `SEC-008` | MEDIUM | **MEDIUM (`CONFIRMED`)** | `frontend/vercel.json:8` allows `script-src 'unsafe-inline'` (driven by inline theme script in `index.html:17-35`) and `https://*.onrender.com`. `frontend/Caddyfile` sets no CSP/security headers, and `ChatMessage.jsx` renders Markdown without blocking external `![](https://...)` images. |
| `PRIV-001` | MEDIUM | **MEDIUM (`CONFIRMED`)** | `llm_providers.py:48-92` registers 4 third-party proxy endpoints (`tokenforge.ai.studio`, `conduit.ozdoev.net`, `api.justwoker.icu`, `tabitoken.com`) conflicting with `privacy.html:178` ("vetted AI inference APIs... not used to train"). |
