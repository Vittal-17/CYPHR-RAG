# 02 — Current Architecture Reconstruction

This document reconstructs CYPHR's **actual implemented architecture** strictly from code inspection (`8295d4e3a6bb671e3664d80ae24fd9ad33214fa9`), resolving discrepancies between historical documentation and current reality.

---

## 1. Reality vs. Historical Claims

| Historical / UI Claim | Actual Current Implementation |
|---|---|
| "Knowledge bases and document management" | Single flat document pool per `user_email` (`collection.distinct("filename", {"user_email": ...})`); no `knowledge_bases` entity or `kb_id` isolation exists. |
| "HttpOnly JWT cookies + CSRF protection" | Dual auth: JWTs are stored in **both** HttpOnly cookies **and** browser `localStorage` (`cyphr_access_token` via `/api/login` JSON and OAuth `/#token=...` URL hash). CSRF falls back to stateless unbound HMAC headers when cookies are absent. |
| "Argon2/bcrypt" (`privacy.html`) | Only SHA-256 pre-hash + `bcrypt` (`auth.py:21-31`); `passlib` in `requirements.txt` is unused. |
| "Docker with safe reverse proxy" | `backend/Dockerfile` hardcodes `--forwarded-allow-ips *`; `frontend/Caddyfile` omits CSP/security headers and `/privacy` routes. |
| "Vercel + Render or Docker VPS" | Frontend runs either on Vercel (`vercel.json`) or Caddy (`Caddyfile`), talking to FastAPI (`main.py`) and external MongoDB Atlas (`$vectorSearch`), Jina AI, and OpenAI-compatible LLM providers. |

---

## 2. System Context & Deployment Topology

```mermaid
flowchart LR
    Browser["User Browser (React 18 SPA)"]
    Vercel["Vercel Static Hosting (cyphr.cfd / *.vercel.app)"]
    Caddy["Caddy 2 Container (:80 HTTP)"]
    FastAPI["FastAPI Backend (Uvicorn ASGI)"]
    Atlas["MongoDB Atlas (users, chats, documents + vector_index)"]
    Jina["Jina AI API (jina-embeddings-v3)"]
    OAuth["Google / GitHub OAuth 2.0"]
    LLMs["LLM APIs (Gemini, Groq, TokenForge, Conduit, JustWorker, TabiToken)"]

    Browser -->|"HTTPS (Prod Vercel)"| Vercel
    Browser -->|"API HTTPS + Cookies / Bearer"| FastAPI
    Browser -->|"HTTP :80 (Docker Compose)"| Caddy
    Caddy -->|"Reverse Proxy (/api/*, /chat, /upload, /health)"| FastAPI
    FastAPI -->|"Async Motor Driver"| Atlas
    FastAPI -->|"httpx AsyncClient (768-dim)"| Jina
    FastAPI -->|"AsyncOpenAI SDK"| LLMs
    Browser <-->|"OAuth Redirects"| OAuth
    FastAPI <-->|"Token Exchange & UserInfo"| OAuth
```

---

## 3. Application Containers & Backend Component Architecture

```mermaid
flowchart TD
    subgraph Backend["FastAPI Process (Single Python Worker)"]
        CORS["CORSMiddleware (Outer)"]
        SecHdr["SecurityHeadersMiddleware"]
        CSRF["CSRFMiddleware (Mode A / Mode B / Bearer)"]
        Limiter["slowapi Limiter (In-Memory)"]
        Routes["main.py Routes (20 Endpoints)"]
        Auth["auth.py (PyJWT + sync bcrypt)"]
        Services["services.py (PDF, Chunk, Route, Prompt, Cite)"]
        Emb["embeddings.py (JinaEmbeddingProvider + QuotaGovernor)"]
        LLMReg["llm_providers.py (PROVIDER_REGISTRY + AsyncOpenAI cache)"]
        DB["database.py (Motor AsyncIOMotorClient)"]
    end

    CORS --> SecHdr --> CSRF --> Limiter --> Routes
    Routes --> Auth
    Routes --> Services
    Routes --> DB
    Services --> Emb
    Services --> LLMReg
    Services --> DB
```

---

## 4. Document Ingestion & Deletion Lifecycle

```mermaid
flowchart TD
    Up["POST /upload (Multipart PDF)"] --> ExtCheck{"filename.endswith('.pdf')?"}
    ExtCheck -->|"No"| Err400["HTTP 400"]
    ExtCheck -->|"Yes"| ReadLoop["Stream 1MB chunks into RAM bytearray (<=25MB)"]
    ReadLoop -->|"Over 25MB"| Err413A["HTTP 413"]
    ReadLoop --> ParseSync["Sync pypdf.PdfReader on Event Loop"]
    ParseSync -->|"Corrupted"| Err400B["HTTP 400"]
    ParseSync -->|"Encrypted"| Crash500["Unhandled FileNotDecryptedError -> HTTP 500"]
    ParseSync -->|">200 pages"| Err413B["HTTP 413"]
    ParseSync -->|"Empty/Scanned"| Err400C["HTTP 400 (No OCR)"]
    ParseSync --> SectionChunk["Section Header Regex + 1000-char Chunking per Page"]
    SectionChunk -->|">5000 chunks"| Err413C["HTTP 413"]
    SectionChunk --> EmbedBatch["Jina embed_documents (Batch<=50, Sequential Sub-batches)"]
    EmbedBatch -->|"Fail/429"| Abort500["Abort Upload (No DB Write)"]
    EmbedBatch --> InsertAll["Single collection.insert_many(all_chunks)"]
    InsertAll --> Done["HTTP 200 (Duplicate uploads insert duplicate chunks!)"]

    Del["DELETE /api/documents/{filename}"] --> DelDB["collection.delete_many({user_email, filename})"]
    DelDB -->|"Slash filename e.g. sub/dir.pdf"| Del404["404 Route Mismatch (Undeletable)"]
    DelDB -->|"deleted_count > 0"| DelOK["HTTP 200 (Eventual Vector Index lag unverified)"]
```

---

## 5. Retrieval, Context Engineering & Generation Lifecycle

```mermaid
sequenceDiagram
    actor User
    participant FE as React ChatBox
    participant API as POST /chat
    participant DB as MongoDB Atlas
    participant Groq as Groq 20B (Hardcoded)
    participant Jina as Jina v3
    participant LLM as Selected LLM

    User->>FE: Submit question
    FE->>API: POST /chat {message, chat_id, provider, model}
    API->>DB: Insert empty chat_doc (if new chat_id) BEFORE generation
    opt chat title == "New Conversation"
        API->>Groq: generate_auto_title(message) [Blocks TTFT; fails if Groq disabled]
        API->>DB: update_one($set title)
    end
    API->>DB: collection.distinct("filename", {user_email})
    API->>API: match_target_document() -> 0 or 1 filename filter
    opt len(history) >= 2 and follow-up cues
        API->>Groq: condense_query_with_history() [Fails if Groq disabled]
    end
    API->>Jina: embed_query(search_query, task="retrieval.query")
    API->>DB: $vectorSearch (filter: user_email, optional filename; NO score threshold, NO model check)
    DB-->>API: top 6 or 12 chunks (score ignored)
    API->>API: Assemble System prompt + <context> + query + truncated history
    API->>LLM: chat.completions.create(stream=False, timeout=600s)
    LLM-->>API: Complete text answer
    API->>API: Append ### Sources (forces chunk[0] + list substring overlap>=2)
    API->>DB: update_one($push [user_msg, assistant_msg])
    API-->>FE: JSON {response, chat_id, title}
    FE->>FE: splitSources() parses trailing ### Sources -> SourceList chips
```

---

## 6. Authentication, Session & Data Isolation Boundaries

```mermaid
flowchart TD
    subgraph AuthSources["Authentication Entrypoints"]
        Reg["POST /api/register (No email verification)"]
        Login["POST /api/login (Timing-safe bcrypt)"]
        GOAuth["Google OAuth (/api/auth/google/*)"]
        GHOAuth["GitHub OAuth (/api/auth/github/*)"]
    end

    Reg --> UserLookup["users_collection ({email})"]
    Login --> UserLookup
    GOAuth -->|"Matches email implicitly!"| UserLookup
    GHOAuth -->|"Matches email implicitly!"| UserLookup

    UserLookup --> MintJWT["24h HS256 JWT (sub=email, no jti/revocation)"]
    MintJWT --> CookieOut["Set-Cookie: access_token (HttpOnly, SameSite=lax/none + Partitioned)"]
    MintJWT --> ClientOut["JSON access_token OR Redirect /#token=... -> localStorage"]

    Request["Protected Request"] --> Extract{"Cookie OR Bearer JWT"}
    Extract --> Verify["decode_access_token() + users.find_one({email})"]
    Verify --> TenantKey["current_user['email']"]
    TenantKey -->|"documents"| VectorFilter["$vectorSearch filter: {user_email: $eq}"]
    TenantKey -->|"chats"| ChatFilter["chats.find({chat_id, user_email})"]
```

---

## 7. Database Schema & Entity Relationships

```mermaid
erDiagram
    USERS {
        ObjectId _id
        string email "NO unique index!"
        string fullname
        string hashed_password "Nullable for OAuth"
        string auth_provider "Optional: google | github"
        datetime created_at "Only on /register"
    }
    CHATS {
        ObjectId _id
        string chat_id "UUID; NO unique index!"
        string user_email "Mutable FK"
        string title
        datetime created_at
        array messages "Embedded [{role, content, timestamp}]"
    }
    DOCUMENTS_CHUNKS {
        ObjectId _id
        string user_email "Mutable FK"
        string filename "Unsanitized; allows duplicates"
        int page
        int chunk_index
        string section "Optional noisy uppercase"
        string text "Prepended with [Section: X]"
        array embedding "768-dim float vector (vector_index)"
        string embedding_provider
        string embedding_model
        int embedding_dimensions
    }

    USERS ||--o{ CHATS : "owns via user_email"
    USERS ||--o{ DOCUMENTS_CHUNKS : "owns via user_email"
```

---

## 8. Failure Propagation Paths

- **MongoDB Outage:** No custom Motor timeouts -> requests stall for 30s (`serverSelectionTimeoutMS=30000`) or hang indefinitely (`socketTimeoutMS=None`). Routes without `try/except` (`/api/documents`, `/api/chats`) crash through `ServerErrorMiddleware` outside `CORSMiddleware`, returning 500 without CORS headers.
- **LLM Timeout / Failure During New Chat:** Empty `chat_doc` and generated title are already committed before LLM execution (`main.py:1091`), leaving orphaned empty threads; `AsyncOpenAI` stalls up to 600s x retries (`max_retries=2`).
- **Event Loop Saturation:** A single 200-page PDF upload parses synchronously for ~3.4s (`perf_bench.py`) and each login/register holds the event loop for ~623ms (`bcrypt`), starving concurrent `/health`, `/chat`, and `/api/me` requests on the single-worker Uvicorn process.
- **Jina 429 / Error During Ingestion:** Correctly aborts before `insert_many` (no partial chunk insertion), though failed HTTP 4xx requests leak phantom tokens into `JinaQuotaGovernor.history`.

---

## 9. Implicit Architectural Assumptions & Invariants

1. **Single-worker process assumption:** `slowapi` (`MemoryStorage`), `JinaQuotaGovernor`, and `_client_cache` all assume single-process deployment; scaling Uvicorn to `--workers > 1` breaks rate limits and embedding TPM/RPM coordination.
2. **Groq always enabled assumption:** Both `generate_auto_title` and `condense_query_with_history` assume `groq` (`openai/gpt-oss-20b`) is enabled.
3. **Atlas pre-configured externally:** Assumes MongoDB Atlas already has `vector_index` configured with `filter` fields for `user_email` and `filename`, plus 768-dim cosine similarity.
4. **25 MB / 5000 chunks fit in BSON & RAM:** Assumes all chunk vectors + text fit in process memory and a single `insert_many` round-trip.
