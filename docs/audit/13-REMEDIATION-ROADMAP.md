# 13 — Prioritized Remediation Roadmap

Each mission below is independently executable and verifiable without guesswork. Missions follow dependency order while addressing critical security, data integrity, and RAG baseline foundations immediately.

---

## Dependency Graph

```mermaid
flowchart TD
    M01["M-01: Auth, Origin & CSRF Stabilization"] --> M02["M-02: Session Revocation & Cookie-First Auth"]
    M03["M-03: DB Indexes & Data Schema Foundations"] --> M02
    M03 --> M04["M-04: Ingestion State Machine & Safe Parsing"]
    M03 --> M05["M-05: Atomic Chat Persistence & Async Offloading"]
    M06["M-06: Modular Refactor & Settings DI"] --> M04
    M06 --> M07["M-07: RAG Eval Harness & Golden Baseline"]
    M04 --> M07
    M07 --> M08["M-08: Retrieval Intelligence, Chunking & Context"]
    M08 --> M09["M-09: Grounded Citations & Prompt Isolation"]
    M05 --> M10["M-10: Resilience, Streaming, Utility LLM & Caching"]
    M09 --> M11["M-11: Frontend UX, 401 Sync & Citation UI"]
    M10 --> M11
    M01 --> M12["M-12: Supply Chain, Containers, Caddy & CI Hardening"]
    M06 --> M13["M-13: Observability, Privacy Governance & DR"]
    M03 --> M13
    M08 --> M14["M-14: Optional Personal RAG Extensions"]
```

---

## Mission Specifications

### Phase 0: Critical Security & Edge Stabilization

#### `M-01` — Origin Allowlist, Bound CSRF, OAuth Takeover Prevention & Proxy Hardening
- **Objective:** Close both Critical security vulnerabilities (`SEC-001`, `SEC-002`) and proxy spoofing (`SEC-004`).
- **Related Findings:** `SEC-001`, `SEC-002`, `SEC-004`, `SEC-005`, `SEC-006`
- **Severity & Priority:** **P0 — Critical**
- **Prerequisite Missions:** None (coordinate `M-03` unique email index immediately after/with `M-01`)
- **Expected Scope:** Replace `VERCEL_ORIGIN_REGEX` with exact explicit origins (or strict team-hash-scoped preview pattern); bind CSRF tokens to session/subject; enforce HMAC validation in Mode A & mandatory Origin/Referer checks on browser mutations; canonicalize email lowercase; block OAuth linking to unverified password accounts; verify GitHub `/user/emails` unconditionally and handle OAuth cancel gracefully; remove `--forwarded-allow-ips *` from `backend/Dockerfile`; enforce Pydantic length/password bounds; catch inner unhandled 500s inside `CORSMiddleware`.
- **Components Likely to Change:** `backend/main.py`, `backend/auth.py`, `backend/Dockerfile`, `backend/.env.example`, `frontend/src/components/AuthScreen.jsx`
- **Explicitly Out of Scope:** Multi-KB entity migration (`M-03`), RAG pipeline (`M-08`/`M-09`), UI styling.
- **Architectural Constraints:** Preserve privacy-browser compatibility (`SameSite=None; Partitioned` where needed) without weakening CSRF; no breaking change for legitimate `cyphr.cfd` / `localhost` logins.
- **Required Tests:** Adversarial unit/API tests proving `cyphr-rag-evil.vercel.app` rejection, Mode A/B CSRF rejection on forged/cross-user/missing-Origin requests, OAuth pre-account takeover block, empty password 422, unhandled 500 CORS header preservation, and `Dockerfile` check.
- **Acceptance Criteria:** All `SEC-001`, `SEC-002`, `SEC-004`, `SEC-005`, `SEC-006` acceptance criteria verified passing.
- **Regression Risks:** Strict origin/CSRF changes could break cross-origin Vercel mirror logins if `FRONTEND_URL`/`ADDITIONAL_ALLOWED_ORIGINS` aren't explicitly set.
- **Rollback Strategy:** Revert origin/CSRF middleware commit; keep exact explicit mirror URL in `ADDITIONAL_ALLOWED_ORIGINS`.
- **Relative Effort:** Medium (2–3 days)
- **Expected Benefit:** Eliminates cross-tenant takeover and cross-origin CSRF/CORS compromise.

#### `M-02` — Session Revocation & HttpOnly Cookie-First Authentication
- **Objective:** Eliminate `localStorage` JWT exposure and URL `#token=` leakage while adding server-side logout/session revocation (`SEC-003`).
- **Related Findings:** `SEC-003`
- **Severity & Priority:** **P0 — High**
- **Prerequisite Missions:** `M-01`, `M-03`
- **Expected Scope:** Add `jti` + `token_version` (or server-side `sessions` collection) checked in `get_current_user`; revoke on `POST /api/logout`; replace OAuth `/#token=` with short-lived single-use exchange code (only if cross-site fallback is enabled) and rely strictly on HttpOnly cookies for same-site deployments; reduce JWT TTL with refresh rotation.
- **Components Likely to Change:** `backend/auth.py`, `backend/main.py`, `frontend/src/App.jsx`, `frontend/src/utils/token.js`, `frontend/src/main.jsx`
- **Explicitly Out of Scope:** UI component layouts, RAG retrieval.
- **Architectural Constraints:** Single DB lookup already happens in `get_current_user`; check `token_version` / session record in the same query.
- **Required Tests:** Post-logout JWT replay returns 401; OAuth callback never puts long-lived JWT in `Location` URL.
- **Acceptance Criteria:** Logged-out tokens fail immediately with 401; `localStorage` does not hold long-lived credentials on cookie-capable browsers.
- **Regression Risks:** Privacy browsers blocking third-party cookies on cross-site Vercel mirror need single-use exchange code path tested.
- **Rollback Strategy:** Feature-flag `AUTH_REVOCATION_ENABLED` / fallback mode cleanly.
- **Relative Effort:** Medium (2 days)
- **Expected Benefit:** True session termination and XSS-resistant credential containment.

---

### Phase 1: Data Lifecycle, Integrity & Concurrency Foundations

#### `M-03` — Database Indexes, Immutable Identity, Multi-KB Schema & Migration
- **Objective:** Establish DB-enforced uniqueness/isolation invariants and version-control the Atlas `vector_index` schema (`DATA-002`, `SEC-007`).
- **Related Findings:** `DATA-002`, `SEC-007`
- **Severity & Priority:** **P1 — High**
- **Prerequisite Missions:** None
- **Expected Scope:** Configure Motor bounded timeouts; implement idempotent `ensure_indexes()` (`users.email` unique, `users.user_id` unique, `chats.chat_id` unique, compound `(user_id, created_at)` and `(user_id, kb_id, doc_id)`); introduce `user_id` + `knowledge_bases` collection (with `"Default"` KB); check in `infra/atlas/vector_index.json` + backfill migration script.
- **Components Likely to Change:** `backend/database.py`, `backend/main.py`, `backend/services.py`, new `infra/atlas/vector_index.json` + migration script
- **Explicitly Out of Scope:** Hybrid search ranking tuning (`M-08`), UI multi-KB selector polish (`M-11`).
- **Architectural Constraints:** Backfill must gracefully migrate existing `user_email`-keyed documents/chats without data loss.
- **Required Tests:** Local MongoDB integration tests verifying `DuplicateKeyError` handling and `user_id`/`kb_id` isolation.
- **Acceptance Criteria:** All unique/compound indexes exist; vector index JSON checked in; multi-KB isolation enforced in DB filters.
- **Regression Risks:** Duplicate legacy user emails in existing Atlas DB must be deduplicated prior to unique index creation.
- **Rollback Strategy:** Run reversible additive field migration (keep `user_email` temporarily alongside `user_id` during transition).
- **Relative Effort:** Medium (2–3 days)
- **Expected Benefit:** Eliminates registration races, collection scans, and cross-project document bleed.

#### `M-04` — Document Metadata Registry & Hardened Ingestion Pipeline
- **Objective:** Eliminate duplicate chunk pollution, encrypted PDF 500 crashes, slash filename deletion bugs, and event-loop PDF blocking (`ING-001`, `CON-001`, `API-001`).
- **Related Findings:** `ING-001`, `CON-001`, `API-001`
- **Severity & Priority:** **P1 — High**
- **Prerequisite Missions:** `M-03`
- **Expected Scope:** Add `documents` metadata collection (`doc_id`, `sha256`, `status`, `page_count`, `chunk_count`, `embedding_model`, `embedding_dimensions`); sanitize filenames (`basename`, safe chars); validate `%PDF-` magic bytes & `file.filename` non-null; handle `FileNotDecryptedError` -> 400; deduplicate/replace atomically via `doc_id`; delete by `doc_id`; offload `pypdf` extraction & `bcrypt` via `asyncio.to_thread()`; batch `insert_many` cleanly.
- **Components Likely to Change:** `backend/main.py`, `backend/services.py`, `backend/auth.py`, `frontend/src/components/KnowledgeBaseModal.jsx`
- **Explicitly Out of Scope:** OCR or DOCX/MD formats (`M-14`), chunking algorithm redesign (`M-08`).
- **Architectural Constraints:** Keep single-container VPS memory bounded (`<=500` docs per `insert_many` chunk).
- **Required Tests:** Encrypted PDF -> 400, uppercase `.PDF` -> 200, non-PDF bytes -> 400, slash filename sanitized & deletable by `doc_id`, duplicate upload idempotent, concurrent `/health` <100ms during 200-page PDF parse.
- **Acceptance Criteria:** Zero duplicate chunks on re-upload; encrypted PDFs fail gracefully; all deletions succeed by `doc_id`.
- **Regression Risks:** Frontend `KnowledgeBaseModal` expects `{filename}` list -> update contract cleanly to `{doc_id, filename, status, page_count}`.
- **Rollback Strategy:** Keep temporary backward-compatible filename route delegating to `doc_id` lookup.
- **Relative Effort:** Medium (2–3 days)
- **Expected Benefit:** Guarantees ingestion state integrity and responsive concurrency.

#### `M-05` — Atomic Chat Persistence, Concurrency Control & Fast Unit Test Hygiene
- **Objective:** Prevent orphaned empty chats, `/chat` race corruption, and fix the 120s real-sleep penalty & blind spots in backend/frontend tests (`DATA-001`, `TEST-001`, `API-001`).
- **Related Findings:** `DATA-001`, `TEST-001`, `API-001`
- **Severity & Priority:** **P1 — High**
- **Prerequisite Missions:** `M-03`
- **Expected Scope:** Defer Turn 1 `chats` insert until generation succeeds (or wrap cleanly); add `version` CAS guard on `/chat` `update_one`; paginate `GET /api/chats` and `GET /api/documents`; patch `asyncio.sleep` in governor tests (`verify_security.py` <5s); fix `test_39` to inspect `Dockerfile`; fix `App.test.jsx` `/api/llm/providers` mock; include `src/main.jsx` in Vitest coverage.
- **Components Likely to Change:** `backend/main.py`, `backend/verify_security.py`, `frontend/src/test/App.test.jsx`, `frontend/vite.config.js`, new `frontend/src/test/main.test.jsx`
- **Explicitly Out of Scope:** Streaming SSE (`M-10`), RAG logic (`M-08`).
- **Architectural Constraints:** Preserve `/chat` API backwards compatibility during transition.
- **Required Tests:** Turn 1 failure creates 0 orphan chats; concurrent `/chat` race test; backend unit suite runtime <10s; `src/main.jsx` coverage >85%.
- **Acceptance Criteria:** Zero orphan chats; CAS prevents concurrent message interleaving; test suite fast and free of stale mocks.
- **Regression Risks:** Low.
- **Rollback Strategy:** Standard git revert per test/route change.
- **Relative Effort:** Small–Medium (1.5 days)
- **Expected Benefit:** Reliable chat history state and 15x faster CI test feedback.

---

### Phase 2: Modular Foundations & RAG Evaluation Baseline

#### `M-06` — Modular Backend Architecture & Lifespan Settings DI
- **Objective:** Decompose `main.py` (1,144 lines) and `services.py` (490 lines) into modular packages with lifespan-initialized `Settings` (`ARCH-001`, `EMB-001` cleanup).
- **Related Findings:** `ARCH-001`, `EMB-001` (dead class removal + `validate_embedding` fix)
- **Severity & Priority:** **P2 — Medium**
- **Prerequisite Missions:** `M-04`
- **Expected Scope:** Remove duplicate dead `JinaEmbeddingProvider` (`embeddings.py:100-209`) and reject `bool`/non-finite floats in `validate_embedding`; refactor `backend/` into `core/`, `db/`, `auth/`, `ingestion/`, `rag/`, `llm/`, `api/`; replace import-time `os.getenv` crashes with validated `Settings` injected via FastAPI `app.state` / `Depends()`.
- **Components Likely to Change:** `backend/*.py` -> `backend/app/...`, `backend/verify_security.py` imports
- **Explicitly Out of Scope:** Functional RAG algorithm changes (`M-08`/`M-09`).
- **Architectural Constraints:** All existing REST paths and behavioral tests must continue passing identically.
- **Required Tests:** Clean import of every module without env vars set; full existing test suite green.
- **Acceptance Criteria:** `main.py` <200 lines; zero import-time crashes; single `JinaEmbeddingProvider` class.
- **Regression Risks:** Module rename can break mock patch paths in `verify_security.py` -> update test targets systematically.
- **Rollback Strategy:** Maintain thin re-export shims during transition or revert refactor branch cleanly.
- **Relative Effort:** Medium (2–3 days)
- **Expected Benefit:** Enables isolated testing and safe parallel development of RAG improvements.

#### `M-07` — Golden RAG Evaluation Dataset & Two-Tier Benchmark Harness
- **Objective:** Establish objective baseline metrics before changing chunking, retrieval, or prompts (`EVAL-001`).
- **Related Findings:** `EVAL-001`
- **Severity & Priority:** **P1 — High**
- **Prerequisite Missions:** `M-06` (or runnable alongside)
- **Expected Scope:** Build synthetic golden corpus + 50+ Q&A ground-truth cases across all 13 categories (`06-RAG-EVALUATION-STRATEGY.md`), Tier 1 deterministic retrieval/citation/abstention runner (`mongodb-atlas-local` or offline cosine+BM25 harness), and Tier 2 pinned LLM-judge faithfulness runner; record baseline metrics.
- **Components Likely to Change:** New `backend/tests/evals/` directory + `.github/workflows/ci.yml` (Tier 1 gate)
- **Explicitly Out of Scope:** Modifying production retrieval/prompt logic before baseline measurement.
- **Architectural Constraints:** Use strictly synthetic documents (`R04`); Tier 1 tests must incur zero paid API costs (`R05`).
- **Required Tests:** Eval runner unit tests validating Recall@K, MRR, Citation Precision, Abstention Recall math.
- **Acceptance Criteria:** Baseline evaluation scorecard generated and reproducible; CI runs Tier 1 evals automatically.
- **Regression Risks:** None (additive).
- **Rollback Strategy:** N/A (new test assets).
- **Relative Effort:** Medium (2–3 days)
- **Expected Benefit:** Quantifies every subsequent RAG improvement and prevents silent regressions.

---

### Phase 3: Retrieval Intelligence, Context Engineering & Grounded Citations

#### `M-08` — Hybrid Retrieval, Score Gating, Clean Chunking & Embedding Provenance
- **Objective:** Fix retrieval blind spots, noisy chunking, filename routing bugs, and mixed embedding spaces (`RET-001`, `RET-002`, `CHUNK-001`, `EMB-001`, `CTX-001`).
- **Related Findings:** `RET-001`, `RET-002`, `CHUNK-001`, `EMB-001`, `CTX-001`
- **Severity & Priority:** **P1 — High**
- **Prerequisite Missions:** `M-03`, `M-04`, `M-07`
- **Expected Scope:** Enforce `embedding_model` & `embedding_dimensions` in `$vectorSearch` pre-filter; read and gate `vectorSearchScore` (abstain if below threshold); implement hybrid dense + lexical/BM25 RRF retrieval; fix `match_target_document` to boundary-aware multi-doc `$in` without `follow_up_tokens` lock; fix `chunk_text` overlap guard, noisy uppercase header regex, and cross-page continuity; add model `context_window` token budgeting and strip trailing citation footers from history context.
- **Components Likely to Change:** `backend/app/rag/`, `backend/app/ingestion/`, `infra/atlas/vector_index.json`
- **Explicitly Out of Scope:** Heavy cross-encoder GPU hosting unless eval demonstrates need.
- **Architectural Constraints:** Must fit MongoDB Atlas + single-VPS footprint; compare every change against `M-07` baseline.
- **Required Tests:** Golden eval suite proving improved Recall@K, exact-ID hit rate, cross-doc comparison, non-collision on `protest`/`test.pdf`, and `overlap >= chunk_size` rejection.
- **Acceptance Criteria:** Tier 1 Recall@K >= 0.85, MRR >= 0.70, zero substring routing bugs, `$vectorSearch` enforces embedding provenance.
- **Regression Risks:** Thresholds set too high could over-abstain -> calibrate directly on golden dataset.
- **Rollback Strategy:** Config flags for score threshold & hybrid weights (`RRF_ENABLED`, `MIN_SCORE_THRESHOLD`).
- **Relative Effort:** High (4–5 days)
- **Expected Benefit:** Major leap in factual recall, multi-document accuracy, and domain generalization beyond resumes.

#### `M-09` — Deterministic Citation Verification & Prompt Injection Hardening
- **Objective:** Guarantee abstentions emit 0 citations, eliminate substring false citations, and isolate untrusted context (`CITE-001`, `CITE-002`, `SEC-009`, `GEN-001`).
- **Related Findings:** `CITE-001`, `CITE-002`, `SEC-009`, `GEN-001`
- **Severity & Priority:** **P1 — High**
- **Prerequisite Missions:** `M-08`
- **Expected Scope:** Move `<context>` and `query` out of `role: "system"` into escaped `user` blocks (`[C1]`, `[C2]`); instruct model to cite chunk IDs `[C1]` inline or return structured citations; validate cited handles deterministically against retrieved authorized chunks; suppress citations completely on abstention or zero valid handles; return structured `citations: [{doc_id, filename, page_start, chunk_id, snippet}]` in `/chat` payload; gate `reasoning_effort` by model capability.
- **Components Likely to Change:** `backend/app/rag/prompts.py`, `backend/app/rag/citations.py`, `backend/app/llm/`, `frontend/src/lib/citations.js`, `frontend/src/components/SourceList.jsx`
- **Explicitly Out of Scope:** Fine-tuning LLMs.
- **Architectural Constraints:** Maintain clean legacy fallback in `splitSources` for historical saved chats while never stripping prose `### Sources` headings.
- **Required Tests:** Adversarial `</context>` breakout tests, unanswerable 0-citation tests, substring non-citation test, frontend prose `### Sources` preservation test, golden Tier 2 Faithfulness >= 95%.
- **Acceptance Criteria:** 0% citations on abstained answers; Citation Precision >= 0.92; `system` prompt static.
- **Regression Risks:** Some small models may occasionally omit `[C#]` tags -> test prompt compliance across all enabled models in Tier 2 eval.
- **Rollback Strategy:** Configurable citation verifier mode with strict fallback.
- **Relative Effort:** Medium (2–3 days)
- **Expected Benefit:** Verifiable, trustworthy provenance on every answer.

---

### Phase 4: Resilience, Performance & Frontend Polish

#### `M-10` — Provider Resilience, SSE Streaming, Utility Model Flexibility & Caching
- **Objective:** Eliminate 600s/30s hanging requests, broken non-Groq title/condense calls, governor token leaks, and redundant embedding latency (`REL-001`, `LLM-001`, `EMB-002`).
- **Related Findings:** `REL-001`, `LLM-001`, `EMB-002`
- **Severity & Priority:** **P1 — High**
- **Prerequisite Missions:** `M-05`, `M-06`
- **Expected Scope:** Set bounded timeouts on `AsyncOpenAI` (45s read) and `Motor` (5s server selection / 15s socket); add SSE streaming `/api/chat/stream` with disconnect cancellation; make utility/title provider configurable with fallback to enabled default/active model and execute title generation concurrently; fix governor token accounting on failed requests; add in-memory bounded LRU+TTL cache for query embeddings; wrap OAuth HTTP/JSON handling safely.
- **Components Likely to Change:** `backend/app/llm/`, `backend/app/embeddings/`, `backend/app/api/routes/`, `backend/app/db/`
- **Explicitly Out of Scope:** Distributed Redis cache (unneeded at personal scale).
- **Architectural Constraints:** SSE must work cleanly through Caddy (`flush_interval -1`) and Render proxies.
- **Required Tests:** Timeout/429 injection tests, OAuth malformed JSON redirect tests, non-Groq auto-title tests, governor 422 non-leak tests, query cache hit tests.
- **Acceptance Criteria:** Bounded timeouts everywhere; streaming cancels upstream LLM call on client disconnect; works with Groq disabled.
- **Regression Risks:** Streaming changes chat response contract -> retain non-streaming fallback or clean feature flag.
- **Rollback Strategy:** Keep `/chat` JSON path alongside `/api/chat/stream`.
- **Relative Effort:** Medium–High (3–4 days)
- **Expected Benefit:** Fast TTFT, resilient failure handling, and reduced embedding spend.

#### `M-11` — Frontend UX, 401 Session Sync, CSP Cleanup & Citation Excerpts
- **Objective:** Remove the 4s artificial auth delay, fix mid-session 401 desync, harden Markdown/CSP, and add streaming + clickable citations (`UI-001`, `SEC-008`, `CITE-002`).
- **Related Findings:** `UI-001`, `SEC-008`, `CITE-002`
- **Severity & Priority:** **P2 — Medium**
- **Prerequisite Missions:** `M-09`, `M-10`
- **Expected Scope:** Remove `authDelay.js` 4s sleep (show boot spinner only after >300ms); dispatch 401 session-expired event to reset `App.jsx` user state; wire SSE streaming + Stop generation button in `ChatBox`/`Composer`; render clickable citation chips showing retrieved chunk snippet/page; block external Markdown images in `ChatMessage`; externalize `index.html` boot script to eliminate `'unsafe-inline'`; fix `ThemeSelector` ARIA/Escape; persist provider selection.
- **Components Likely to Change:** `frontend/index.html`, `frontend/vercel.json`, `frontend/src/*`
- **Explicitly Out of Scope:** Complete UI visual redesign (preserve current Ice Blue design tokens).
- **Architectural Constraints:** Maintain ESLint `--max-warnings 0` and `jsx-a11y` compliance.
- **Required Tests:** Vitest tests for fast boot, 401 logout reset, external Markdown image blocking, `ThemeSelector` Escape, streaming abort, and structured citation popover.
- **Acceptance Criteria:** Zero 4s delay; 401 returns user to `AuthScreen`; zero `'unsafe-inline'` in `script-src`; streaming cancellable.
- **Regression Risks:** Low.
- **Rollback Strategy:** Revert individual UI commits cleanly.
- **Relative Effort:** Medium (2–3 days)
- **Expected Benefit:** Instant perceived responsiveness, safer rendering, and transparent source verification.

---

### Phase 5: Supply Chain, Operations, Observability & Optional Enhancements

#### `M-12` — Supply Chain Pinning, Container Hardening, Caddy Parity & CI Upgrades
- **Objective:** Achieve reproducible, hardened builds and automated static/SCA verification (`OPS-001`, `SEC-008`).
- **Related Findings:** `OPS-001`, `SEC-008`, `SEC-004`
- **Severity & Priority:** **P1 — High**
- **Prerequisite Missions:** `M-01`, `M-11`
- **Expected Scope:** Pin Python deps with hashes/lockfile (upgrade `pypdf >= 6.21.3`, `PyJWT >= 2.14.0`, drop `passlib`, split `requirements-dev.txt`); upgrade vulnerable npm packages (`follow-redirects`/`axios`, `vitest`); run Docker containers as non-root with `HEALTHCHECK`, `cap_drop: [ALL]`, resource limits; add CSP, security headers, `/privacy` rewrites, and SSE flush to `Caddyfile`; add `ruff`, `mypy`/`pyright`, `pip-audit`, `npm audit --omit=dev`, and SHA-pinned Actions to CI.
- **Components Likely to Change:** `backend/requirements*.txt`, `backend/Dockerfile`, `frontend/Dockerfile`, `frontend/Caddyfile`, `docker-compose.yml`, `frontend/package*.json`, `.github/workflows/ci.yml`
- **Explicitly Out of Scope:** Multi-node orchestration / Kubernetes.
- **Architectural Constraints:** Preserve ARM64 + AMD64 compatibility for lightweight VPS deployment.
- **Required Tests:** Docker build + non-root `whoami` + healthcheck verification, `pip-audit`, `npm audit --omit=dev`, `ruff`, `mypy`.
- **Acceptance Criteria:** 0 high/critical prod CVEs; non-root healthy containers; Caddy/Vercel security header parity; green CI with SCA/lint.
- **Regression Risks:** Updating `vitest` major version may need minor config updates.
- **Rollback Strategy:** Tag previous working lockfiles/images.
- **Relative Effort:** Medium (2 days)
- **Expected Benefit:** Reproducible builds and strong container/supply-chain hygiene.

#### `M-13` — Structured Observability, Privacy Alignment & Disaster Recovery Tooling
- **Objective:** Enable end-to-end trace debugging, cost visibility, truthful privacy disclosures, and verified recovery (`OBS-001`, `PRIV-01`=`PRIV-001`, `DR-001`).
- **Related Findings:** `OBS-001`, `PRIV-001`, `DR-001`
- **Severity & Priority:** **P2 — Medium**
- **Prerequisite Missions:** `M-03`, `M-06`
- **Expected Scope:** Add `RequestIDMiddleware` + JSON structured logging (redacting raw user queries by default); record stage latencies, retrieval scores, and `response.usage` tokens/costs; split `/healthz` and `/readyz` (DB ping); update `privacy.html` truthfully & quarantine unverified proxy LLMs behind explicit flags; create `scripts/backup_restore.sh`, `scripts/reembed_corpus.py`, `GET /api/export`, and `DELETE /api/account`.
- **Components Likely to Change:** `backend/app/core/logging.py`, `backend/app/api/routes/system.py`, `frontend/public/privacy.html`, `backend/app/llm/registry.py`, `scripts/`
- **Explicitly Out of Scope:** Paid APM platforms (Datadog/Sentry/Grafana Cloud).
- **Architectural Constraints:** Zero external observability SaaS required; export/delete must scope strictly to authenticated `user_id`.
- **Required Tests:** Correlation ID & log redaction test; `/readyz` failure test; local `mongodump`/`mongorestore` drill; re-embedding script dry-run; export/delete ownership isolation test.
- **Acceptance Criteria:** Full query trace via `X-Request-ID` without PII exposure; verified backup/restore & re-embed drill; accurate `privacy.html`.
- **Regression Risks:** Low.
- **Rollback Strategy:** Standard script/route revert.
- **Relative Effort:** Medium (2–3 days)
- **Expected Benefit:** Operational diagnosability, privacy integrity, and zero data-loss recovery readiness.

#### `M-14` — Optional Personal RAG Extensions (Multi-Format, Local Models, OCR)
- **Objective:** Expand personal knowledge capabilities safely once enterprise foundations pass all 18 gates (`FUT-001`).
- **Related Findings:** `FUT-001`
- **Severity & Priority:** **P3 — Enhancement**
- **Prerequisite Missions:** `M-01` through `M-13` (especially `M-07`, `M-08`, `M-09`)
- **Expected Scope:** Add TXT/MD/DOCX loaders, optional local Ollama/OpenAI-compatible LLM & embedding support, optional Tesseract/PDFium OCR fallback for scanned PDFs, and benchmark optional contextual/parent-child retrieval or reranking against `M-07` golden eval.
- **Components Likely to Change:** `backend/app/ingestion/`, `backend/app/embeddings/`, `backend/app/llm/`, `frontend/` upload accept types
- **Explicitly Out of Scope:** Knowledge graphs / distributed workers unless corpus grows >1,000–10,000 docs.
- **Architectural Constraints:** Every new loader/technique must stay within single-VPS RAM/CPU limits and pass golden eval gates.
- **Required Tests:** Format-specific extraction tests, OCR bounding tests, local provider tests, golden eval regression comparison.
- **Acceptance Criteria:** Measured quality/cost benefit verified on golden dataset without degrading latency or security gates.
- **Regression Risks:** OCR CPU/RAM spikes if unthrottled -> enforce worker semaphore & page limits.
- **Rollback Strategy:** Feature-flag each loader/provider independently.
- **Relative Effort:** High (4–6 days across sub-features)
- **Expected Benefit:** Private offline capability and broader personal document coverage.
