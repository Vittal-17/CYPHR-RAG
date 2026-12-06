# 15 — Audit Evidence Log

All commands below were executed on **2026-11-25** against branch `feat/enterprise-security-dual-auth` at commit `8295d4e3a6bb671e3664d80ae24fd9ad33214fa9`. Real `.env` values, credentials, and external production systems were never read, printed, or contacted (`R02`–`R05`).

---

## 1. Environment & Repository Reconnaissance

| Check | Command (Summarized) | Exit Code | Key Output / Observations |
|---|---|---:|---|
| Git root, branch, SHA, status | `git rev-parse --show-toplevel && git rev-parse --abbrev-ref HEAD && git rev-parse HEAD && git status --short` | 0 | Root `/home/vittal/Projects/CYPHR-RAG/CYPHR-RAG`; Branch `feat/enterprise-security-dual-auth`; SHA `8295d4e3a6bb671e3664d80ae24fd9ad33214fa9`; untracked `brag-output/` |
| Env variable names inventory | `grep -vE '^\s*#\|^\s*$' <file> \| cut -d= -f1` | 0 | Inventoried names only across `.env`, `backend/.env`, `frontend/.env`, `.env.example` (zero secret values exposed) |
| Python runtime & venv | `/home/vittal/Projects/CYPHR-RAG/ragenv/bin/python -m pip list` | 0 | Python `3.14.10`; `fastapi 0.141.1`, `starlette 1.6.0`, `motor 3.7.1`, `pymongo 4.17.0`, `pypdf 6.16.2`, `PyJWT 2.13.0`, `bcrypt 5.0.0`, `passlib 1.7.4`, `openai 3.6.0`, `httpx 0.28.1`, `slowapi 0.1.10`, `google-auth 2.57.0` |
| Node runtime | `node --version && npm --version` | 0 | Node `v26.13.1`, npm `12.2.3` |
| Listening ports check | `ss -tln` | 0 | Confirmed no local MongoDB running on `:27017` |

---

## 2. Baseline Verification Execution

| Check | Command | Exit Code | Duration | Exact Observed Results |
|---|---|---:|---:|---|
| Frontend ESLint | `cd frontend && npm run lint` | 0 | ~2s | `eslint . --ext js,jsx --report-unused-disable-directives --max-warnings 0` -> 0 errors, 0 warnings |
| Frontend Vitest + V8 Coverage | `cd frontend && npx vitest run --coverage --coverage.reportsDirectory=/tmp/cyphr-audit-coverage` | 0 | 4.96s | 8 test files passed, **86 tests passed**. Coverage: **90.5% Stmts**, **80.81% Branch**, **77.41% Funcs**, **90.5% Lines** (`src/main.jsx` excluded in `vite.config.js`) |
| Frontend Vite Production Build | `cd frontend && npx vite build --outDir /tmp/cyphr-audit-dist` | 0 | 2.95s | `1695 modules transformed`; `index.html` 1.78 kB (gz 0.75 kB), `index-*.css` 57.34 kB (gz 10.27 kB), `index-*.js` 453.47 kB (gz 143.08 kB) |
| Backend Python Compilation | `ragenv/bin/python -m py_compile backend/*.py` | 0 | <1s | `PY_COMPILE_OK` |
| Backend Security & RAG Unittest Suite | `cd backend && env -i ...mock_env... ragenv/bin/python -m unittest verify_security.py -v` | 0 | **149.571s** | **Ran 178 tests in 149.571s — OK** (100% mocked DB/Jina/LLMs; `test_patch_8c_corr_test_1` & `test_12` slept ~60s each due to unmocked `asyncio.sleep`; `slowapi` emitted deprecation warnings on Python 3.14) |

---

## 3. Dependency & Advisory Verification (2026-11-25)

| Check | Command / Source | Exit Code | Observed Output |
|---|---|---:|---|
| Frontend full `npm audit` | `cd frontend && npm audit --json` | 1 | **13 vulnerabilities** (3 Critical: `vitest`, `@vitest/coverage-v8`, `tinypool`; 3 High: `follow-redirects`, `vite`, `source-map-js`; 7 Moderate: `@vitest/mocker`, `esbuild`, `glob`, `minimatch`, `postcss-selector-parser`, `test-exclude`, `vite-node`) |
| Frontend prod-only `npm audit` | `cd frontend && npm audit --omit=dev --json` | 1 | **1 High vulnerability** (`follow-redirects` `1.16.0 - 1.16.1`, transitive via `axios`; advisories `GHSA-q3jh-wrc6-jgq8`, `GHSA-8r9p-f939-6h3c`, `GHSA-mrwp-f3q8-3g9p`) |
| Python & OWASP Advisory Search (`search_web`) | `pypdf`, `PyJWT`, `python-multipart`, `fastapi`, `axios 1.20.0`, OWASP Top 10 LLM 2025 | N/A | Verified OWASP Top 10 LLM 2025 (`LLM01`–`LLM10`); verified `pypdf 6.16.2` precedes CVE-2026-119206 fix (`6.21.3`), `PyJWT 2.13.0` precedes CVE-2026-102268 fix (`2.14.0`, PEM/HMAC confusion), and `axios@1.20.0` resolved the 2026 advisories |

---

## 4. Isolated Adversarial & Benchmark Probes (`/tmp/cyphr_adversarial/`)

All probes executed strictly inside `/tmp/cyphr_adversarial/` with `env -i` isolated mock configurations and mocked DB/HTTP/LLM clients (`R01`–`R05`):

1. **`run_adversarial.py` (Exit 0):**
   - `ADV-01_CSRF`: `mode_a_arbitrary_token_no_hmac_status = 200`; `mode_b_unbound_token_cross_user_status = 200`.
   - `ADV-02_OAUTH_AUTH`: `empty_password_register_status = 200` (`[redacted test address]` case preserved on local part); `github_cancel_status = 422`; `google_pre_takeover_links_password_account_status = 307` (`#token=` issued into existing password account).
   - `ADV-03_JWT_REVOCATION`: `logout_status = 200`; `post_logout_bearer_replay_status = 200`; `post_logout_cookie_replay_status = 200`.
   - `ADV-04_HOST_INJECTION`: `X-Forwarded-Host: evil.attacker.com` with `BACKEND_URL=None` -> `307` with `redirect_uri=https://evil.attacker.com/...`.
   - `ADV-05_UPLOAD_DELETE`: `uppercase_PDF_status = 400`; `encrypted_PDF_status = 500` (`pypdf.errors.FileNotDecryptedError`); `sub/dir.pdf` upload `200` -> `DELETE` both encoded & raw `404`; duplicate upload -> `2` `insert_many` calls.
   - `ADV-06_RAG_EMBED`: `forced_citation_on_abstention = true` (appended `irrelevant.pdf (Page 3)` on `"I do not have enough information..."`); `match_target_document` returned `"test.pdf"` for `"Explain the protest movement"`, `"bio.pdf"` for `"biology"`, `"resume.pdf"` only for `"Compare resume.pdf and handbook.pdf"`, and `"handbook.pdf"` for `"Tell me about my projects"`; false section headers confirmed (`"HTTP 500"`, `"API KEY"`, `"Q1 2025"`, `"US-CERT"`, `"NOTE 1"`); `embeddings.py` AST `JinaEmbeddingProvider` defined twice at lines `[100, 211]`; `validate_embedding([True]*768)` accepted booleans; disabling Groq made `generate_auto_title` return `"New Conversation"` with `ValueError` traceback and `condense_query_with_history` fall back with warning.
   - `ADV-07_CHAT_LIFECYCLE`: `RuntimeError` in `generate_chat_response` returned `500` after `chats_collection.insert_one` (1) and `update_one` (1) already executed.
2. **`run_adversarial_2.py` (Exit 0):**
   - `motor_client_timeouts`: `server_selection_timeout=30` (s), `connect_timeout=20.0`, `socket_timeout=null`.
   - `mode_b_no_origin_fresh_client_status = 200` (CSRF Mode B accepts omitted `Origin` header).
   - `unhandled_500_status = 500`, `unhandled_500_cors_header = null` (`ServerErrorMiddleware` bypasses `CORSMiddleware`).
   - `corrupted_hash_login_status = 500` (`ValueError: Invalid salt`).
   - `async_openai_defaults`: `Timeout(connect=5.0, read=600, write=600, pool=600)`, `max_retries=2`.
   - `citation_substring_duplicate_bug`: Answer `"The metadata schema uses JSON."` cited `unrelated_second.pdf (Page 9)` because `"data"` appeared twice in that chunk.
   - `rate_limit_key_with_garbage_cookie_and_valid_bearer = "ip:10.0.0.5"`.
   - `empty_chat_title_accepted_status = 200`.
   - `github_error_dict_crash_status = 500` (`AttributeError: 'str' object has no attribute 'get'`).
3. **`run_adversarial_3.py` (Exit 0 after removing infinite-loop call from `task-152`):**
   - `bcrypt_ms`: `hash_ms = 622.72`, `verify_ms = 622.88`.
   - `governor_phantom_tokens_after_422 = 172`.
   - `chunk_text("A"*500, chunk_size=100, overlap=200)` stalled infinitely until task cancellation (`task-152`), confirming missing overlap validation (`services.py:96`).
4. **`perf_bench.py` (Exit 0):**
   - Synthetic PDF extraction & chunking: 1p (`40.45ms` extract / `0.16ms` chunk / `59.94 KB`), 10p (`352.38ms` / `0.81ms` / `287.53 KB`), 50p (`1,248.01ms` / `2.09ms` / `1,131.51 KB`), 200p (`3,376.64ms` / `7.71ms` / `3,036.42 KB` peak traced mem).
5. **`test_frontend_edge.mjs` (Exit 0):**
   - Confirmed `splitSources` stripped trailing `### Sources\n- **Primary Literature**\n- **Secondary Review**` into `sources` chips with `page: null`.
6. **Vercel Regex Probe (Exit 0):**
   - Confirmed `main.is_origin_allowed("https://cyphr-rag-evil.vercel.app") == True`.
7. **Post-Audit Workspace Integrity Check (`git status --short`):**
   - Confirmed zero unauthorized edits to any tracked application files; only `docs/audit/` created.

---

## 5. Audit Limitations & Blocked Verification

- **Live MongoDB Atlas `$vectorSearch`:** Not executed (no local Atlas instance; production cluster untouched per Rules R03/R04).
- **Live Jina AI / LLM / OAuth External Calls:** Not executed (forbidden without approval per Rule R05).
- **Live Browser E2E Rendering:** Verified via Vitest `jsdom` + Vite build rather than live headless browser against live backend.
- **Python Static Tools (`ruff`, `mypy`, `pip-audit`) & Docker Image Builds:** Not installed in `ragenv` / avoided mutating Docker daemon state per Rule R01.
