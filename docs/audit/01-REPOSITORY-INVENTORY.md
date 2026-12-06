# 01 — Repository Inventory & Coverage Manifest

## 1. Repository State

| Field | Value |
|---|---|
| Repository Root | `/home/vittal/Projects/CYPHR-RAG/CYPHR-RAG` |
| Active Branch | `feat/enterprise-security-dual-auth` |
| Audited Commit SHA | `8295d4e3a6bb671e3664d80ae24fd9ad33214fa9` |
| Git Working Tree Status | Clean tracked files; untracked local `brag-output/` directory and `.env` / `ragenv` artifacts ignored/external |
| Tracked Files | 72 tracked files |
| Architectural Lineage | Evolved from `VaultAI v0.1` (`a37c30c`) -> `CYPHR` with Jina v3 cutover (`265b544`) -> Dual Auth & Multi-Domain (`5106914`) -> Contextual Chunking & Memory (`140e53f`–`d7f97a8`) -> ESLint/Vitest/CI (`816432a`–`b7158f5`) -> Stateless CSRF & CHIPS Cookies (`cb56592`–`8295d4e`) |

---

## 2. Technology Stack Inventory

| Layer | Technologies Observed in Implementation |
|---|---|
| **Backend Runtime & Web** | Python 3.12 (Docker/CI) / 3.14 (local `ragenv`), FastAPI (`0.141.1`), Starlette (`1.6.0`), Uvicorn (`0.52.4`), Pydantic (`2.13.5`) |
| **Database & Vector Store** | MongoDB Atlas via async `motor` (`3.7.1`) / `pymongo` (`4.17.0`), `$vectorSearch` index (`vector_index`) |
| **Document Parsing** | `pypdf` (`6.16.2`) text extraction (`PdfReader`) |
| **Embeddings** | Jina AI HTTP REST API (`https://api.jina.ai/v1/embeddings`, `jina-embeddings-v3`, 768 dims) via `httpx` (`0.28.1`) |
| **LLM Integration** | OpenAI-compatible `AsyncOpenAI` (`openai==3.6.0`) pointing to Gemini, Groq, TokenForge, Conduit, JustWorker, TabiToken |
| **Authentication & Security** | `PyJWT` (`2.13.0`), `bcrypt` (`5.0.0`) + SHA-256 pre-hash, `google-auth` (`2.57.0`), GitHub OAuth REST, `slowapi` (`0.1.10`) |
| **Frontend Runtime & UI** | React (`18.3.1`), Vite (`5.4.21`), Tailwind CSS (`3.4.19`), `axios` (`1.20.0`), `react-markdown` (`10.1.0`), `remark-gfm` (`4.0.1`), `lucide-react`, `react-hot-toast` |
| **Deployment & Reverse Proxy** | Docker & Docker Compose, Caddy 2 (`caddy:2-alpine`), Vercel (`vercel.json`), Render (`Procfile`), GitHub Actions (`.github/workflows/ci.yml`) |
| **Testing & Linting** | Backend: `unittest` (`backend/verify_security.py`, 178 tests); Frontend: `vitest` (`2.1.9`, 86 tests) + `@testing-library/react` + ESLint (`8.57.1`) |

---

## 3. Module Inventory

### 3.1 Backend (`backend/`)
| File | Lines | Responsibilities | Key Observations |
|---|---:|---|---|
| [config.py](file:///home/vittal/Projects/CYPHR-RAG/CYPHR-RAG/backend/config.py) | 3 | Calls `dotenv.load_dotenv()` | Must be imported before env-reading modules |
| [database.py](file:///home/vittal/Projects/CYPHR-RAG/CYPHR-RAG/backend/database.py) | 27 | Creates `AsyncIOMotorClient`, collections (`documents`, `users`, `chats`), `check_db_connection()` | Import-time crash if `MONGODB_URI` missing; no timeouts; no index creation |
| [auth.py](file:///home/vittal/Projects/CYPHR-RAG/CYPHR-RAG/backend/auth.py) | 44 | Password hashing (`sha256` + `bcrypt`), JWT encode/decode | Import-time crash if `JWT_SECRET_KEY` missing; 24h stateless JWT; sync `bcrypt` |
| [embeddings.py](file:///home/vittal/Projects/CYPHR-RAG/CYPHR-RAG/backend/embeddings.py) | 422 | `EmbeddingProvider` ABC, `JinaQuotaGovernor`, `JinaEmbeddingProvider`, singleton factory | **Duplicate `JinaEmbeddingProvider` class** (`L100` shadowed by `L211`); `bool` passes numeric check |
| [llm_providers.py](file:///home/vittal/Projects/CYPHR-RAG/CYPHR-RAG/backend/llm_providers.py) | 166 | `PROVIDER_REGISTRY` (6 providers), `get_provider_client()`, `get_public_provider_catalog()` | Hardcodes `TITLE_PROVIDER="groq"`; 4 third-party proxies; default 600s timeout |
| [services.py](file:///home/vittal/Projects/CYPHR-RAG/CYPHR-RAG/backend/services.py) | 490 | PDF extraction, section header detection, `chunk_text`, ingestion, query condensation, routing, RAG prompt, citations, auto-title | Sync `pypdf` blocks event loop; citation & routing bugs; score ignored |
| [main.py](file:///home/vittal/Projects/CYPHR-RAG/CYPHR-RAG/backend/main.py) | 1144 | FastAPI app, lifespan, rate limiter, origin/cookie/CSRF/security middleware, all 20 endpoints, Pydantic models | Monolith; `VERCEL_ORIGIN_REGEX` too broad; CSRF Mode B unbound; OAuth account linking flaw |
| [verify_security.py](file:///home/vittal/Projects/CYPHR-RAG/CYPHR-RAG/backend/verify_security.py) | 3717 | 178 mocked `unittest` tests for security, CSRF, OAuth, Jina governor, providers, RAG helpers | Heavy mocking; 120s real sleeps; misses `Dockerfile` `*` |

### 3.2 Frontend (`frontend/src/`)
| Area | Files | Lines | Key Observations |
|---|---:|---:|---|
| Entry & Auth Boot | `main.jsx`, `App.jsx`, `utils/token.js`, `utils/authDelay.js` | 517 | Axios CSRF/Bearer/429 interceptors; 4s artificial `withAuthDelay`; `localStorage` token storage |
| Components | 16 JSX files (`AuthScreen`, `ChatBox`, `Sidebar`, `KnowledgeBaseModal`, `ProviderSelector`, `Modal`, etc.) | 3,157 | Clean component boundaries & a11y; `ThemeSelector` lacks menu keyboard ARIA; non-streaming UI |
| Hooks & Libs | `useDocumentUpload`, `useProviders`, `useMediaQuery`, `useTheme`, `citations.js`, `errors.js`, `focus.js`, `format.js` | 533 | `citations.js` strips prose `### Sources` headings; `useProviders` drops selection on reload |
| Styling | `index.css`, `tailwind.config.js`, `postcss.config.js`, `index.html` | 1,046 | Well-structured CSS custom property tokens; inline theme `<script>` forces CSP `'unsafe-inline'` |
| Tests | `setup.js` + 8 test files | 1,958 | 86 tests; `App.test.jsx` mocks wrong URL `/api/models`; `main.jsx` excluded from coverage |

---

## 4. Dependency Inventory

### 4.1 Backend (`backend/requirements.txt` vs local `ragenv`)
`backend/requirements.txt` contains **15 unpinned packages** (no version constraints, no hash lockfile):
- Runtime used directly: `fastapi` (`0.141.1`), `uvicorn` (`0.52.4`), `motor` (`3.7.1`), `pypdf` (`6.16.2`), `python-dotenv` (`1.2.3`), `python-multipart` (`0.0.32`), `PyJWT` (`2.13.0`), `openai` (`3.6.0`), `google-auth` (`2.57.0`), `httpx` (`0.28.1`), `slowapi` (`0.1.10`), `email-validator` (`2.3.0`).
- Installed via transitive/extra: `bcrypt` (`5.0.0` via `passlib[bcrypt]`), `starlette` (`1.6.0`), `pymongo` (`4.17.0`).
- Unused or dev-only in runtime manifest: `passlib[bcrypt]` (`1.7.4` unmaintained; code imports `bcrypt` directly), `requests` (`2.34.2` indirect), `pytest` (`9.1.1` test runner shipped in Docker image).
- Notable CVEs checked (2026-11-25): `pypdf 6.16.2` precedes `6.21.3` (CVE-2026-119206 DoS); `PyJWT 2.13.0` precedes `2.14.0` (CVE-2026-102268 PEM/HMAC confusion, mitigated only while HS256 is used).

### 4.2 Frontend (`frontend/package.json` & `package-lock.json`)
- **Production (locked):** `react@18.3.1`, `react-dom@18.3.1`, `axios@1.20.0`, `react-markdown@10.1.0`, `remark-gfm@4.0.1`, `lucide-react@0.294.0`, `react-hot-toast@2.6.0`, `clsx@2.1.1`, `tailwind-merge@3.6.0`.
- **Dev (locked):** `vite@5.4.21`, `vitest@2.1.9`, `@vitest/coverage-v8@2.1.9`, `eslint@8.57.1`, `tailwindcss@3.4.19`, `@testing-library/react@14.3.1`, `jsdom@24.1.3`.
- **`npm audit` (2026-11-25):** 1 High in production tree (`follow-redirects` 1.16.0–1.16.1 via `axios`); 13 total including devDependencies (3 Critical in `vitest`, `@vitest/coverage-v8`, `tinypool`; 3 High; 7 Moderate).

---

## 5. API Endpoint Inventory & Authorization Matrix

| Endpoint | Method | Auth Boundary | CSRF Protected | Rate Limit | DB Collections Touched |
|---|---|---|---|---|---|
| `/health` | GET | Public | N/A | None | None |
| `/api/csrf` | GET | Public | N/A | `100/minute` | None |
| `/api/register` | POST | Public | Yes (Mode A/B) | `5/hour` | `users` (R/W) |
| `/api/login` | POST | Public | Yes (Mode A/B) | `10/minute` | `users` (R) |
| `/api/auth/google/login` | GET | Public | OAuth `state` cookie | None | None |
| `/api/auth/google/callback` | GET | Public (OAuth state) | OAuth `state` check | None | `users` (R/W) |
| `/api/auth/github/login` | GET | Public | OAuth `state` cookie | None | None |
| `/api/auth/github/callback` | GET | Public (OAuth state) | OAuth `state` check | None | `users` (R/W) |
| `/api/logout` | POST | Public (clears cookie) | Yes (Mode A/B) | `100/minute` | None |
| `/api/me` | GET | `get_current_user` | N/A | `100/minute` | `users` (R) |
| `/api/llm/providers` | GET | `get_current_user` | N/A | `100/minute` | `users` (R) |
| `/api/documents` | GET | `get_current_user` | N/A | `100/minute` | `documents` (R) |
| `/api/documents/{filename}` | DELETE | `get_current_user` | Yes (Mode A/B/Bearer) | `100/minute` | `documents` (W) |
| `/api/chats` | GET | `get_current_user` | N/A | `100/minute` | `chats` (R) |
| `/api/chats/new` | POST | `get_current_user` | Yes (Mode A/B/Bearer) | `100/minute` | `chats` (W) |
| `/api/chats/{chat_id}` | GET | `get_current_user` | N/A | `100/minute` | `chats` (R) |
| `/api/chats/{chat_id}/title` | PATCH | `get_current_user` | Yes (Mode A/B/Bearer) | `100/minute` | `chats` (W) |
| `/api/chats/{chat_id}` | DELETE | `get_current_user` | Yes (Mode A/B/Bearer) | `100/minute` | `chats` (W) |
| `/upload` | POST | `get_current_user` | Yes (Mode A/B/Bearer) | `10/hour` | `documents` (W) |
| `/chat` | POST | `get_current_user` | Yes (Mode A/B/Bearer) | `20/minute` | `documents` (R), `chats` (R/W) |

---

## 6. External Integrations & Trust Boundaries

1. **MongoDB Atlas** (`MONGODB_URI`): Stores users, chats, and document chunks + embeddings; executes `$vectorSearch`.
2. **Jina AI** (`https://api.jina.ai/v1/embeddings`): Receives every document chunk and query/condensed query text.
3. **LLM Providers:** Google Gemini (`generativelanguage.googleapis.com`), Groq (`api.groq.com`), and unverified proxies (`tokenforge.ai.studio`, `conduit.ozdoev.net`, `api.justwoker.icu`, `tabitoken.com`): Receive system prompt, `<context>` chunks, conversation history, and user queries.
4. **OAuth Providers:** Google (`accounts.google.com`, `oauth2.googleapis.com`) and GitHub (`github.com`, `api.github.com`).

---

## 7. Environment Variable Inventory (Names Only — Per Rule R02)

- **Root `.env`:** `VITE_GOOGLE_CLIENT_ID`
- **Backend `.env` / `.env.example`:** `MONGODB_URI`, `MONGODB_DB_NAME`, `MONGODB_COLLECTION_NAME`, `JWT_SECRET_KEY`, `JWT_ALGORITHM`, `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET`, `MAX_PDF_SIZE_MB`, `MAX_PDF_PAGES`, `MAX_CHUNKS_PER_DOCUMENT`, `ENVIRONMENT`, `FRONTEND_URL`, `BACKEND_URL`, `COOKIE_SAMESITE`, `VERCEL_PROJECT_NAME`, `ADDITIONAL_ALLOWED_ORIGINS`, `FORWARDED_ALLOW_IPS`, `JINA_API_KEY`, `EMBEDDING_PROVIDER`, `JINA_EMBEDDING_MODEL`, `EMBEDDING_DIMENSIONS`, `EMBEDDING_BATCH_SIZE`, `EMBEDDING_TOKEN_SAFETY_MARGIN`, `EMBEDDING_MAX_RETRIES`, `JINA_SAFE_TPM`, `JINA_SAFE_RPM`, `JINA_MAX_CONCURRENCY`, `LLM_DEFAULT_PROVIDER`, `LLM_DEFAULT_MODEL`, `LLM_GEMINI_ENABLED`, `GEMINI_API_KEY`, `LLM_GROQ_ENABLED`, `GROQ_API_KEY`, `LLM_TOKENFORGE_ENABLED`, `TOKENFORGE_API_KEY`, `LLM_CONDUIT_ENABLED`, `CONDUIT_API_KEY`, `LLM_JUSTWORKER_ENABLED`, `JUSTWORKER_API_KEY`, `LLM_TABITOKEN_ENABLED`, `TABITOKEN_API_KEY`, `RATE_LIMIT_LOGIN`, `RATE_LIMIT_REGISTER`, `RATE_LIMIT_GOOGLE`, `RATE_LIMIT_UPLOAD`, `RATE_LIMIT_CHAT`, `RATE_LIMIT_GENERAL`. (Note: `RATE_LIMIT_GOOGLE` in `main.py:37` is defined and unused; `EMBEDDING_BATCH_SIZE`, `JINA_SAFE_*`, `LLM_DEFAULT_*` are used in code yet omitted from `.env.example`.)
- **Frontend `.env` / `.env.example`:** `VITE_API_BASE_URL`, `VITE_GOOGLE_CLIENT_ID` (leftover unused client-side var).

---

## 8. Coverage Manifest & Exclusions

All **68 non-binary first-party tracked source/config/test files** were read and inspected line-by-line (100% source coverage). Exclusions: `frontend/package-lock.json` (queried programmatically), PNG binaries (`favicon.png`, `logo-120x120.png`), `.env` secret files (names-only per R02), generated directories (`node_modules`, `dist`, `coverage`, `__pycache__`, `.pytest_cache`), and untracked `brag-output/`. See [coverage.json](file:///home/vittal/Projects/CYPHR-RAG/CYPHR-RAG/docs/audit/coverage.json) for machine-readable details.
