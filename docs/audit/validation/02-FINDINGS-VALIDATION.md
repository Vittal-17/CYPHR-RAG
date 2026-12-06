# 02 — Independent Findings Validation & Reclassification (All 34 Findings)

Review outcomes used: `CONFIRMED`, `PARTIALLY_CONFIRMED`, `RECLASSIFIED`, `FALSE_POSITIVE`, `DUPLICATE`, `UNVERIFIED`, `NOT_APPLICABLE`.

---

## 1. Summary of Reclassifications

- **Total Findings:** 34 (all stable IDs preserved).
- **Outcomes:** `32 CONFIRMED`, `1 PARTIALLY_CONFIRMED` (`RET-001`), `1 RECLASSIFIED` (`OPS-001` `HIGH -> MEDIUM`).
- **Severity Changes:** `HIGH -> MEDIUM` on `OPS-001` (dev-only `vitest` CVEs and Node-only `follow-redirects` in a browser SPA do not justify `HIGH` production severity).
- **Revised Severity Totals:** `2 CRITICAL`, `13 HIGH`, `17 MEDIUM`, `1 LOW`, `1 ENHANCEMENT`.

---

## 2. Full 34-Finding Validation Matrix

| ID | Orig Sev | Rev Sev | Orig Status | Review Outcome | Dimension | Priority | Independent Evidence & Disagreement Rationale |
|---|---|---|---|---|---|---|---|
| `SEC-001` | CRITICAL | CRITICAL | CONFIRMED_DYNAMICALLY | **CONFIRMED** | Security | P0 | `main.py:160-162,225-233,384-427,466-474`; `VERCEL_ORIGIN_REGEX` allows `cyphr-rag-evil.vercel.app` OAuth `/#token=` exfiltration; CSRF Mode B unbound & skips missing `Origin`; Mode A skips HMAC verify. |
| `SEC-002` | CRITICAL | CRITICAL | CONFIRMED_DYNAMICALLY | **CONFIRMED** | Security | P0 | `main.py:533-606,728-745,819-916`; unverified `/api/register` + implicit email OAuth link enables pre-account takeover; GitHub `/user` email unverified & cancel returns 422. |
| `SEC-003` | HIGH | HIGH | CONFIRMED_DYNAMICALLY | **CONFIRMED** | Security | P1 | `token.js`, `App.jsx:78-114`, `main.py:569,604,746,917,941-953`; `localStorage` + `/#token=` JWTs and non-revocable logout. Must preserve cross-origin privacy-browser fallback (e.g. exchange code) during fix. |
| `SEC-004` | HIGH | HIGH | CONFIRMED_DYNAMICALLY | **CONFIRMED** | Security | P0 | `backend/Dockerfile:16` (`--forwarded-allow-ips *`), `main.py:42-56,235-251`; `X-Forwarded-Host` OAuth poisoning when `BACKEND_URL` unset; stale cookie breaks Bearer rate-limit key. |
| `SEC-009` | HIGH | HIGH | CONFIRMED_STATICALLY | **CONFIRMED** | Security | P1 | `services.py:366-411`; raw `<context>` & `query` in `role: "system"`. Note: moving to `user` role is necessary boundary hygiene, not a standalone prompt-injection cure. |
| `CITE-001` | HIGH | HIGH | CONFIRMED_DYNAMICALLY | **CONFIRMED** | Functional Correctness | P1 | `services.py:436-461`; `i == 0` forces citations on abstentions; un-deduplicated `chunk_words` list causes false citations (`verify_security.py:332` locks this bug in). |
| `RET-001` | HIGH | HIGH | CONFIRMED_DYNAMICALLY | **PARTIALLY_CONFIRMED** | Functional Correctness | P1 | `services.py:350-356` projects & discards `vectorSearchScore` (**confirmed**). However, treating absence of hybrid BM25/RRF/reranking as inherently defective without corpus eval is **unverified** until `M-07`. |
| `RET-002` | HIGH | HIGH | CONFIRMED_DYNAMICALLY | **CONFIRMED** | Functional Correctness | P1 | `services.py:186-235,305-312`; substring stem collisions (`"test"` in `"protest"`), 1-file `$eq` cap, broad `follow_up_tokens` lock. |
| `EMB-001` | HIGH | HIGH | CONFIRMED_DYNAMICALLY | **CONFIRMED** | Functional Correctness | P1 | `services.py:334-353` omits `embedding_model`/`dimensions` filter; `embeddings.py:100,211` duplicate `JinaEmbeddingProvider` class; `L49` accepts `bool`. |
| `ING-001` | HIGH | HIGH | CONFIRMED_DYNAMICALLY | **CONFIRMED** | Data Integrity | P1 | `main.py:967-985,1021-1046`, `services.py:44-63,100-185`; no `documents` registry/SHA-256, duplicate chunks, encrypted PDF 500, `.PDF`/magic-bytes gap, slash filenames undeletable. |
| `DATA-001` | HIGH | HIGH | CONFIRMED_DYNAMICALLY | **CONFIRMED** | Data Integrity | P1 | `main.py:1078-1136`; inserts empty chat & updates title before LLM generation (orphan chats on error); no CAS version guard on `/chat`. |
| `DATA-002` | HIGH | HIGH | CONFIRMED_STATICALLY | **CONFIRMED** | Data Integrity | P1 | `database.py:15-27`; zero `create_index` calls & no checked-in `vector_index.json`. Deployed Atlas index state remains **UNVERIFIED** (no prod DB access). |
| `REL-001` | HIGH | HIGH | CONFIRMED_DYNAMICALLY | **CONFIRMED** | Reliability | P1 | `llm_providers.py:146` (600s default), `database.py:15` (30s/None socket), `main.py:1072-1136` (no stream/cancel), OAuth JSON/HTTP errors unhandled. |
| `CON-001` | HIGH | HIGH | CONFIRMED_DYNAMICALLY | **CONFIRMED** | Reliability | P1 | `services.py:44-63,102` (sync `pypdf`), `auth.py:21-31` (sync `bcrypt`), `main.py:717` (sync `google_requests`); up to 5,000 embeddings buffered in RAM. Bounded `asyncio.to_thread` is sufficient. |
| `EVAL-001` | HIGH | HIGH | MISSING_CAPABILITY | **CONFIRMED** | Engineering Maturity | P1 | Zero RAG eval dataset/harness. Critical engineering priority, not a security vulnerability. |
| `OPS-001` | HIGH | **MEDIUM** | CONFIRMED_STATICALLY | **RECLASSIFIED** | Engineering Maturity | P2 | Unpinned `requirements.txt` (`passlib`, `pytest`), root containers, Caddy/Vercel drift confirmed. **Downgraded to MEDIUM**: 3 Critical npm CVEs (`vitest`) are dev-only; `follow-redirects` is Node-only in a browser SPA; `PyJWT` uses HS256 only. |
| `SEC-005` | MEDIUM | MEDIUM | CONFIRMED_DYNAMICALLY | **CONFIRMED** | Security | P0 | `main.py:476-493,1048-1060`; empty password/title accepted; unbounded `ChatRequest.message`. |
| `SEC-006` | MEDIUM | MEDIUM | CONFIRMED_DYNAMICALLY | **CONFIRMED** | Security | P0 | `main.py:117-123,451-474,580`; unhandled 500s (incl. corrupted bcrypt hash) hit `ServerErrorMiddleware` outside CORS/SecurityHeaders. |
| `SEC-007` | MEDIUM | MEDIUM | CONFIRMED_STATICALLY | **CONFIRMED** | Security / Architecture | P2 | `main.py` & `services.py` use mutable `user_email` foreign keys and flat single document pool without `kb_id`. |
| `SEC-008` | MEDIUM | MEDIUM | CONFIRMED_STATICALLY | **CONFIRMED** | Security | P2 | `vercel.json:8` (`'unsafe-inline'`, `*.onrender.com`), `index.html:17-35` inline script, `Caddyfile` lacks CSP, `ChatMessage.jsx` allows external Markdown images. |
| `PRIV-001` | MEDIUM | MEDIUM | CONFIRMED_STATICALLY | **CONFIRMED** | Privacy / Governance | P1 | `llm_providers.py:48-92` unverified proxy LLMs conflict with `privacy.html:178`. Should be quarantined early, not deferred to `M-13`. |
| `CHUNK-001` | MEDIUM | MEDIUM | CONFIRMED_DYNAMICALLY | **CONFIRMED** | Functional Correctness | P2 | `services.py:31-42,65-98,107-143`; noisy header regex (`HTTP 500`), page-isolated flush, char windows, infinite loop if `overlap >= chunk_size`. |
| `CTX-001` | MEDIUM | MEDIUM | CONFIRMED_STATICALLY | **CONFIRMED** | Functional Correctness | P2 | `services.py:388-411`; no per-model `context_window` budgeting; 400-char blind assistant history truncation. |
| `CITE-002` | MEDIUM | MEDIUM | CONFIRMED_DYNAMICALLY | **CONFIRMED** | Functional Correctness | P2 | `citations.js:16-65`; confirmed via Node probe that prose `### Sources` bullet lists without `(Page N)` are stripped into fake chips. |
| `LLM-001` | MEDIUM | MEDIUM | CONFIRMED_DYNAMICALLY | **CONFIRMED** | Reliability | P2 | `llm_providers.py:98-99`, `services.py:259,472`, `main.py:1103-1110`; hardcoded `TITLE_PROVIDER="groq"` fails when Groq disabled; serial Turn 1 latency. |
| `EMB-002` | MEDIUM | MEDIUM | CONFIRMED_DYNAMICALLY | **CONFIRMED** | Reliability / Cost | P2 | `embeddings.py:63-93,142,361-393`; `acquire()` records tokens before HTTP call (leaks on 422), sequential sub-batches, no query cache. |
| `API-001` | MEDIUM | MEDIUM | CONFIRMED_STATICALLY | **CONFIRMED** | Reliability | P2 | `main.py:976,991,1024`; unbounded `to_list(None)`, `/upload` & `/chat` lack `/api`, `file.filename` lacks `None` guard, in-memory `slowapi`. |
| `ARCH-001` | MEDIUM | MEDIUM | CONFIRMED_STATICALLY | **CONFIRMED** | Engineering Maturity | P2 | `main.py` (1,144 lines), `services.py` (490 lines), import-time env crashes in `database.py`, `auth.py`, `llm_providers.py`. |
| `UI-001` | MEDIUM | MEDIUM | CONFIRMED_STATICALLY | **CONFIRMED** | UX / Frontend | P2 | `authDelay.js` (4,000ms sleep), `main.jsx:143-145` (401 clears token without resetting React `user`), `ThemeSelector.jsx` lacks menu ARIA/Escape, `useProviders` drops selection. |
| `TEST-001` | MEDIUM | MEDIUM | CONFIRMED_DYNAMICALLY | **CONFIRMED** | Engineering Maturity | P1 | `verify_security.py:332,2088-2120`, `App.test.jsx:74` (`/api/models`), `vite.config.js:14` excludes `main.jsx`. |
| `OBS-001` | MEDIUM | MEDIUM | CONFIRMED_STATICALLY | **CONFIRMED** | Observability | P2 | `main.py:26,125-127`, `services.py:284` (logs raw query at INFO); no JSON logs, no `request_id`, shallow `/health`. |
| `DR-001` | MEDIUM | MEDIUM | CONFIRMED_STATICALLY | **CONFIRMED** | Reliability / Ops | P2 | No backup/restore automation, vector re-embed CLI, or `/api/export` / `DELETE /api/account`. |
| `GEN-001` | LOW | LOW | CONFIRMED_STATICALLY | **CONFIRMED** | Functional Correctness | P3 | `services.py:484` (`reasoning_effort="low"` hardcoded), `llm_providers.py:75` (`api.justwoker.icu`), free-form citations. |
| `FUT-001` | ENHANCEMENT | ENHANCEMENT | OPTIONAL_ENHANCEMENT | **CONFIRMED** | Enhancement | P3 | Optional TXT/MD/DOCX, local Ollama, OCR, and eval-gated contextual retrieval. |
