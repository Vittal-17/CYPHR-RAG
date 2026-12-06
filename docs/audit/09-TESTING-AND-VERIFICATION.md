# 09 — Testing and Verification Assessment (`TEST-01`)

## 1. Executed Baseline Verification Summary

| Check | Command | Exit Code | Duration | Measured Result |
|---|---|---:|---:|---|
| Frontend ESLint | `npm run lint` (`--max-warnings 0`) | 0 | ~2s | 0 errors, 0 warnings |
| Frontend Vitest + V8 Coverage | `npx vitest run --coverage ...` | 0 | 4.96s | 8 test files, **86 passed**; 90.5% stmts/lines, 80.81% branch, 77.41% funcs (`src/main.jsx` excluded) |
| Frontend Production Build | `npx vite build ...` | 0 | 2.95s | Built cleanly (`453.47 kB` JS / `143.08 kB` gz; `57.34 kB` CSS / `10.27 kB` gz) |
| Backend Syntax Check | `python -m py_compile backend/*.py` | 0 | <1s | Compiled cleanly |
| Backend Security & RAG Suite | `python -m unittest verify_security.py -v` | 0 | **149.571s** | **178 tests passed**, 0 skipped, 0 errors (all DB/Jina/LLM mocked; 14 `slowapi` Python 3.14 deprecation warnings) |
| Frontend Dependency Audit | `npm audit --omit=dev --json` / `npm audit --json` | 1 | ~6s | 1 High prod (`follow-redirects`); 13 total (3 Crit, 3 High, 7 Mod) |

*(Adversarial probes in `/tmp/cyphr_adversarial/` additionally confirmed 12+ functional/security defects across CSRF, OAuth, upload/delete, citations, retrieval, timeouts, and event-loop blocking.)*

---

## 2. Critical Assessment of Existing Test Quality (`R12`)

Passing `178/178` backend and `86/86` frontend tests created false confidence because:

1. **100% Mocked Database, Vector Search, and LLM Layer:**
   - Every backend RAG, auth, upload, and chat test mocks `users_collection`, `chats_collection`, `collection.aggregate`, `embed_query`, and `chat.completions.create`. Zero tests verify real MongoDB indexes, Atlas `$vectorSearch` pre-filtering syntax, or actual retrieval relevance.
2. **120 Seconds of Real Wall-Clock Sleeping in Unit Tests (`TEST-001`):**
   - `test_patch_8c_corr_test_1_oversized_batch_splits` (`verify_security.py:2088-2120`) and `test_patch_8c_corr_test_12_both_limits_applied` (`2278-2316`) exceed `safe_tpm = 100` without patching `asyncio.sleep`, causing two real 60-second sleeps inside `JinaQuotaGovernor.acquire()` on every run (`120s` out of `149.571s`).
3. **Test Blind Spots & False-Positive Assertions:**
   - `test_39_patch_7a_rate_limit_spoofing` (`verify_security.py:1012-1026`) asserts `Procfile` and `main.py` do not use `--forwarded-allow-ips="*"`, completely missing `backend/Dockerfile:16` which **does** hardcode `"--forwarded-allow-ips", "*"`!
   - `test_4_precision_citation_filtering` (`verify_security.py:310-336`) explicitly asserts `self.assertIn("- **file1.pdf** (Page 1)", answer)` even though the mock LLM response only cited `file3.pdf`—locking in the `i == 0` forced-citation defect (`CITE-001`) as expected test behavior!
   - `App.test.jsx` (`lines 74, 131, 193`) mocks `GET /api/models`, whereas `useProviders.js:31` calls `GET /api/llm/providers`—so the test falls through to the catch-all `{ data: {} }` mock!
   - `frontend/vite.config.js:14` excludes `src/main.jsx` from coverage, leaving Axios `isFirstPartyApiRequest`, CSRF retry, `429 Retry-After` parsing, Bearer attachment, and `401` handling completely untested.
4. **Missing Adversarial & Lifecycle Coverage:**
   - No tests for: encrypted PDFs (`FileNotDecryptedError`), slash filenames in upload/delete, duplicate PDF uploads, OAuth pre-account takeover, CSRF Mode B unbound/cross-user tokens, `VERCEL_ORIGIN_REGEX` rogue project names (`cyphr-rag-evil`), post-logout JWT replay, concurrent `/chat` updates, `chunk_text` invalid bounds, unhandled 500 CORS headers, or RAG abstention citation suppression.
5. **Documentation & CI Drift:**
   - `README.md:128` cites `125 tests`, `.github/workflows/ci.yml:105` cites `(168 tests)`, while actual execution runs `178 tests`.
   - Zero Python static analysis (`ruff`, `mypy`/`pyright`) or security scanners (`bandit`, `pip-audit`) run in CI.

---

## 3. Recommended Verification Strategy

| Layer | Tooling & Scope | Execution Trigger |
|---|---|---|
| **Fast Backend Unit & Security** | Split `verify_security.py` into `tests/unit/` + `tests/security/` under `pytest`; mock `asyncio.sleep` so suite runs in `<5s`; add adversarial tests for `SEC-001`..`SEC-009`, `CITE-001`, `ING-001`, `DATA-001` | Every PR & commit |
| **Database & Vector Integration** | Ephemeral `mongodb-atlas-local` (or MongoDB container) verifying unique indexes, atomic `/chat` updates, `doc_id` deletion, and real `$vectorSearch` `user_id`/`kb_id`/`embedding_model` filters | Every PR (CI job) |
| **Frontend Unit & Interceptor Tests** | Keep Vitest + Testing Library; remove `src/main.jsx` from exclude; fix `/api/llm/providers` mocks in `App.test.jsx`; test `401` logout transition & `splitSources` safety | Every PR |
| **Deterministic RAG Eval Gate (Tier 1)** | Offline golden corpus + Recall@K, MRR, Citation Precision, Abstention 0-citation assertions | Every PR |
| **Full LLM RAG Eval (Tier 2)** | Full end-to-end Faithfulness & Answer Correctness via pinned judge on golden dataset | RAG PRs / Pre-release |
| **Static Quality & SCA** | `ruff check`, `mypy`/`pyright`, `pip-audit`, `npm audit --omit=dev`, ESLint `--max-warnings 0` | Every PR |
