# 14 — Engineering Decisions & Architectural Trade-Offs

## 1. Existing Architectural Decisions Worth Preserving

1. **Single Modular FastAPI + React SPA + MongoDB Atlas Stack (`README.md`, `docker-compose.yml`):** Ideal for a personal-use RAG application—low hosting cost, unified vector + operational store, and low operational overhead compared to maintaining separate vector DBs + message brokers.
2. **Pre-Filtered Multi-Tenant `$vectorSearch` (`backend/services.py:334-344`):** Filtering `user_email` (moving to `user_id` + `kb_id`) directly inside MongoDB Atlas `$vectorSearch` avoids post-filter recall loss and prevents cross-tenant candidates from entering Python memory.
3. **`EmbeddingProvider` ABC + Rolling-Window `JinaQuotaGovernor` (`backend/embeddings.py`):** Clean abstraction isolating Jina v3 asymmetric LoRA adapters (`retrieval.query` / `retrieval.passage`), dimension/NaN checks, and `Retry-After`-aware TPM/RPM throttling outside the HTTP semaphore.
4. **Dynamic Server-Side LLM Provider Registry (`backend/llm_providers.py`):** Centralizing provider base URLs and API keys server-side keeps credentials completely out of browser bundles and supports seamless model switching.
5. **Frontend Engineering Discipline (`frontend/`):** Tailwind CSS custom-property token architecture, strict ESLint (`--max-warnings 0` + `jsx-a11y`), accessible focus-trapped `Modal`, `ChatMessage` memoization, and `ChatBox` conversation-switch race handling (`inFlightRef` + `AbortController`).
6. **Login Timing-Enumeration Mitigation (`backend/main.py:581-584`):** Running a dummy `bcrypt` check when an email is absent mitigates user enumeration via response-time analysis (once offloaded via `asyncio.to_thread`).

---

## 2. Existing Decisions Requiring Reconsideration

| Decision | Current Choice | Why It Fails | Recommended Replacement |
|---|---|---|---|
| Vercel Regex CORS/CSRF Allowlist | `VERCEL_ORIGIN_REGEX` matches `cyphr-rag-*.vercel.app` | Any public Vercel user can create `cyphr-rag-evil.vercel.app` and pass CORS/CSRF/OAuth redirects (`SEC-001`) | Exact allowlisted origin URLs (or strict team-slug-scoped preview regex) |
| Stateless Dual Auth (`#token=` + `localStorage` + Unbound CSRF) | Store 24h JWT in `localStorage` & URL fragment; unbound Mode B CSRF | Exposes long-lived JWT to XSS (`'unsafe-inline'` CSP) and lacks logout revocation (`SEC-001`, `SEC-003`) | HttpOnly cookies + server-side session/token revocation (`jti`/`token_version`); short-lived one-time code exchange if mirror fallback kept |
| Implicit Email OAuth Merging | Match OAuth email directly against unverified password accounts | Enables pre-account takeover (`SEC-002`) | Require verified email (`email_verified=True`) + explicit linking; verify GitHub `/user/emails` |
| Implicit Chunk-Only Document Modeling | No `documents` table; keyed by raw filename | Duplicate uploads pollute top-k; slash filenames undeletable (`ING-001`) | Dedicated `documents` collection keyed by `doc_id` + SHA-256 + lifecycle status |
| Heuristic `i==0` Citation & Single-File Router | Always cite `results[0]`; lock `$vectorSearch` to 1 heuristic filename | Forces false citations on abstention (`CITE-001`); breaks multi-doc comparisons & collides substrings (`RET-002`) | Calibrated score gating + hybrid dense/BM25 RRF + verified `[C#]` chunk-ID citations + multi-doc `$in` |
| 4-Second Artificial Boot/Auth Delay | Hardcoded `setTimeout(resolve, 4000)` in `authDelay.js` | Punishes every refresh, login, and logout by +4,000 ms (`UI-001`) | Remove artificial delay; render spinner only if request exceeds ~300ms |
| Unverified Third-Party LLM Proxies | `tokenforge.ai.studio`, `conduit.ozdoev.net`, `api.justwoker.icu`, `tabitoken.com` | Unverified retention/training posture conflicts with `privacy.html` (`PRIV-001`) | Quarantine behind opt-in experimental flag with UI privacy notice; prefer vetted official APIs + local Ollama |

---

## 3. Proposed New Decisions

1. **ADR-NEW-01: Two-Tier Custom RAG Evaluation Harness Before RAG Optimization (`M-07`):** Avoid heavyweight RAGAS/DeepEval dependencies; use a deterministic Tier 1 offline/Atlas-local retrieval & citation benchmark plus a pinned-judge Tier 2 suite.
2. **ADR-NEW-02: Hybrid Dense + Lexical Search via MongoDB Atlas (`M-08`):** Combine `$vectorSearch` with MongoDB `$search` / `$text` BM25 merged in Python via Reciprocal Rank Fusion (RRF), avoiding Elasticsearch/Qdrant operational sprawl (`R09`, `R10`).
3. **ADR-NEW-03: Bounded In-Process Async Concurrency + Query LRU Cache (`M-04`, `M-10`):** Use `asyncio.to_thread()` (or a 2-worker `ProcessPoolExecutor` for large PDFs) + in-memory `cachetools`/dict LRU+TTL cache rather than Celery/Redis for personal-scale workloads.
4. **ADR-NEW-04: Structured JSON Citations Contract (`M-09`, `M-11`):** Return `{response, citations: [{doc_id, filename, page_start, chunk_id, snippet}]}` directly from backend SSE/JSON APIs rather than scraping Markdown headings on the client.

---

## 4. Explicitly Rejected Overengineering (`R09`, `R10`)

The following technologies were evaluated and **explicitly rejected** for CYPHR's personal-use scope:
- **Kubernetes / Helm / Service Mesh:** Unjustified operational complexity vs. Docker Compose + Caddy (or Render + Vercel) on a 2 vCPU / 4 GB VPS.
- **Kafka / RabbitMQ / Celery Cluster:** Unnecessary for 10–200 queries/day and sporadic PDF uploads; `asyncio.to_thread` + MongoDB state machine suffices with zero extra broker processes.
- **Dedicated Elasticsearch / OpenSearch / Qdrant / Milvus Cluster:** MongoDB Atlas already hosts operational data, text search, and HNSW `$vectorSearch` in a single managed engine.
- **Redis Cache / Distributed Rate Limiter (Currently):** Single-worker FastAPI deployment works with in-process LRU+TTL caching and `slowapi` `MemoryStorage`; Redis becomes justified only if horizontally scaling workers.
- **Knowledge Graph (GraphRAG) / Multi-Agent Orchestration Loops:** High latency, 5–10x LLM token cost amplification, and complex failure modes not justified for personal PDFs until simpler hybrid retrieval + reranking plateaus on the golden eval.
- **Commercial APM Suites (Datadog / New Relic):** Structured JSON stdout logs + correlation IDs + DB-persisted token/latency metrics provide full query traceability at zero SaaS cost.
