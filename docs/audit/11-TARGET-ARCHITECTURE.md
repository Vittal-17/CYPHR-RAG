# 11 — Recommended Target Architecture

## 1. Design Philosophy (`R09`, `R10`)

CYPHR is a **personal, privacy-conscious, enterprise-quality RAG application**. Its target architecture preserves the existing clean **single modular FastAPI application + React SPA + Caddy + MongoDB Atlas (or `mongodb-atlas-local`)** deployment footprint—eliminating security bypasses, retrieval blind spots, citation fabrication, and concurrency stalls **without** introducing Kubernetes, Kafka, Redis, Elasticsearch, or distributed microservices.

---

## 2. Target Component & Data Flow Diagram

```mermaid
flowchart LR
    User["User Browser (React 18 SPA)"]
    Proxy["Caddy / Vercel Edge (Strict CSP + TLS + /privacy)"]

    subgraph Backend["Modular FastAPI App (Single VPS / Container)"]
        MW["Error -> CORSMiddleware -> SecurityHeaders -> RequestID -> Origin/CSRF"]
        Routes["Routers: /api/auth, /api/kbs, /api/documents, /api/chats, /api/export, /healthz, /readyz"]
        AuthCore["Auth & Session Service (HttpOnly Cookie + Short-TTL Revocable JWT / Session)"]
        Ingest["Ingestion Pipeline (to_thread PDF -> Structure Chunker -> Batch Embedder -> State Machine)"]
        RAG["Hybrid RAG Engine (Boundary Router -> Dense + BM25 RRF -> Score Gate -> Token Budgeter -> Grounded Generator -> Chunk-ID Citation Validator)"]
        Cache["In-Process Bounded LRU+TTL Cache (Query Embeddings)"]
        Obs["Structured JSON Logger + Token/Latency Telemetry"]
    end

    Atlas["MongoDB Atlas / Atlas-Local (users, sessions, knowledge_bases, documents, chunks[vector_index+text], chats)"]
    Providers["Vetted Providers: Jina v3, Gemini, Groq, Optional Local Ollama"]

    User --> Proxy --> MW --> Routes
    Routes --> AuthCore --> Atlas
    Routes --> Ingest --> Atlas
    Routes --> RAG --> Cache
    RAG --> Providers
    RAG --> Atlas
    Ingest --> Providers
    MW --> Obs
```

---

## 3. Target Module Boundaries (`ARCH-001`)

```text
backend/
  app/
    core/          # Pydantic BaseSettings (lifespan-validated), JSON logging, exceptions, security
    db/            # Motor client (bounded timeouts), ensure_indexes(), Atlas vector_index.json, repositories
    auth/          # Password hashing (to_thread), JWT/session revocation store, OAuth state & linking guards
    ingestion/     # Magic-byte/filename validator, PDF/TXT/MD extractor, token/structure chunker, state machine
    embeddings/    # EmbeddingProvider ABC, cleaned JinaEmbeddingProvider, LRU query cache, optional Ollama/local
    rag/           # Multi-doc scope resolver, Hybrid Dense+BM25 RRF, score gate, context budgeter, citation verifier
    llm/           # Capability-aware PROVIDER_REGISTRY, timeouts, SSE streaming with disconnect abort
    api/           # Modular FastAPI routers (/api/auth, /api/kbs, /api/documents, /api/chats, /api/system)
  tests/
    unit/          # Fast (<5s) isolated unit & security tests
    integration/   # Real MongoDB / Atlas-local isolation, index, lifecycle & $vectorSearch tests
    evals/         # Golden synthetic dataset + Tier 1/Tier 2 RAG evaluation harness
```

---

## 4. Target Data Model & Lifecycle Guarantees

- **Immutable Foreign Keys & Knowledge Bases (`SEC-007`):**
  - `users`: `user_id` (UUID), normalized lowercase unique `email`, `email_verified`, `hashed_password?`, `oauth_links: [{provider, provider_sub}]`, `token_version`.
  - `knowledge_bases`: `kb_id` (UUID), `user_id`, `name`, `created_at` (auto-provisions `"Default"` KB).
  - `documents`: `doc_id` (UUID), `user_id`, `kb_id`, `filename` (sanitized), `sha256`, `status` (`PENDING | PROCESSING | READY | FAILED`), `page_count`, `chunk_count`, `embedding_model`, `embedding_dimensions`, `error_code?`, `created_at`.
  - `chunks` (vector collection): `chunk_id`, `doc_id`, `user_id`, `kb_id`, `filename`, `page_start`, `page_end`, `section?`, `text`, `embedding`, `embedding_model`, `embedding_dimensions`.
  - `chats`: `chat_id`, `user_id`, `kb_id`, `title`, `version` (CAS), `messages: [{msg_id, role, content, citations?, metadata?, created_at}]`.
- **Hybrid Retrieval & Citation Pipeline:**
  1. Resolve `(user_id, kb_id)` scope + optional multi-doc explicit list (`$in`), never blind substring matching (`RET-002`).
  2. Query rewrite (only on follow-ups using active enabled utility/chat model, `LLM-001`).
  3. Parallel dense `$vectorSearch` (`filter: {user_id, kb_id, embedding_model, embedding_dimensions}`) + lexical `$search` / `$text` BM25 merged via **Reciprocal Rank Fusion (RRF)** (`RET-001`).
  4. Apply calibrated score gate; if no chunk clears minimum threshold, abstain deterministically with **0 citations** (`CITE-001`).
  5. Assemble context strictly within `(context_window - max_output_tokens)` inside `user` role with escaped chunk blocks `[C1]`, `[C2]` (`SEC-009`, `CTX-001`).
  6. Stream answer via SSE (`REL-001`, `UI-001`) citing `[C#]`; deterministically map valid `[C#]` handles to `{doc_id, filename, page_start, chunk_id, snippet}` and emit structured `citations` array (`CITE-001`, `CITE-002`).

---

## 5. Future Evolution Classification (`FUTURE-01`)

| Capability | Classification | Rationale |
|---|---|---|
| TXT / Markdown / DOCX ingestion | **High-value personal-use improvement** | Pure Python (`python-docx`, UTF-8 text), high utility for notes/specs, zero heavy infra |
| Local OpenAI-compat / Ollama LLM & embeddings | **High-value personal-use improvement** | Enables zero-cost, 100% private local processing for sensitive PDFs (`PRIV-01`) |
| Hybrid Dense + BM25 RRF retrieval | **Essential for current correctness** | Solves exact ID/date/acronym lookup failures (`RET-001`) |
| Reranking (lightweight API or local cross-encoder) | **Useful future extension** | Evaluate against golden eval post-hybrid; only adopt if Recall/MRR gain justifies latency/RAM |
| OCR for scanned PDFs (`pypdfium2` + `tesseract`) | **Useful future extension** | High utility for scanned receipts/books; isolate in bounded worker due to RAM/CPU on 2 vCPU VPS |
| Document versioning & KB export | **High-value personal-use improvement** | Prevents data lock-in and supports safe re-uploads/DR (`DR-001`) |
| Contextual retrieval (LLM chunk summaries) | **Research-oriented experimentation** | Increases ingestion LLM token cost significantly; gate behind golden eval cost/benefit |
| Knowledge graph augmentation / Agentic RAG | **Unnecessary complexity** | Over-engineered for personal document corpus; high latency/cost/failure surface (`R09`, `R10`) |

---

## 6. Migration & Hosting Constraints
- Target hardware fits **2 vCPU / 4 GB RAM VPS** (or PaaS like Render + Vercel) + MongoDB Atlas M0/M2 (`<=1,000` docs) or self-hosted `mongodb-atlas-local` on `4 vCPU / 8 GB RAM`.
- Migration requires one-time backfill script mapping `user_email -> user_id`, creating default `knowledge_bases` & `documents` metadata rows from existing chunks, and adding `kb_id`, `doc_id`, `embedding_model` filter fields to Atlas `vector_index`.
