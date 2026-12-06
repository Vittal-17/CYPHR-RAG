# 08 — Performance, Scalability, and FinOps Cost Analysis (`PERF-01`, `SCALE-01`, `CACHE-01`, `COST-01`)

> **Measurement Boundary Disclosure:** All latency and memory figures below come from **local isolated synthetic benchmarks** and build tooling (zero paid external API calls were triggered per Rule R05). End-to-end cloud MongoDB Atlas, Jina API, and LLM TTFT figures are explicitly marked as **external/projected** rather than measured.

---

## 1. Measured Local Performance Observations

### 1.1 Synthetic PDF Extraction & Chunking (`perf_bench.py`)
Measured in `/tmp/cyphr_adversarial/perf_bench.py` using `pypdf 6.16.2` on Python 3.14 (`tracemalloc` active):

| Pages | Synthetic PDF Size | Extracted Chars | Chunks | `extract_text_from_pdf` (Sync!) | `chunk_text` | Total CPU | Peak Traced Mem |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 3.35 KB | 2,523 | 3 | 40.45 ms | 0.16 ms | 40.61 ms | 59.94 KB |
| 10 | 30.64 KB | 25,178 | 30 | 352.38 ms | 0.81 ms | 353.19 ms | 287.53 KB |
| 50 | 153.10 KB | 126,898 | 150 | 1,248.01 ms | 2.09 ms | 1,250.10 ms | 1,131.51 KB |
| 200 | 615.63 KB | 511,277 | 701 | **3,376.64 ms** | 7.71 ms | **3,384.35 ms** | 3,036.42 KB |

**Critical Bottleneck (`CON-001`):** `extract_text_from_pdf` executes synchronously on the FastAPI event loop thread—a single 200-page PDF stalls *all* concurrent HTTP requests for **3.38+ seconds** (and complex real PDFs up to `25 MB` can stall for 10–30+ seconds).

### 1.2 Authentication Hashing (`run_adversarial_3.py`)
- `auth.hash_password`: **622.72 ms** (sync `bcrypt` on event loop)
- `auth.verify_password`: **622.88 ms** (sync `bcrypt` on event loop; 10 concurrent logins = ~6.2s event-loop stall)

### 1.3 Frontend Boot & Bundle Footprint (`vite build`)
- **Artificial Boot/Auth Sleep (`UI-001`):** `withAuthDelay` (`authDelay.js:3`) injects a mandatory **4,000 ms** wall-clock penalty on every initial page load, login, register, and logout.
- **Production Bundle (`npx vite build`):**
  - `index.html`: `1.78 kB` (`0.75 kB` gzip)
  - CSS: `57.34 kB` (`10.27 kB` gzip)
  - JS: `453.47 kB` (`143.08 kB` gzip) — lean and well-sized for an SPA with `react-markdown` + `lucide-react` + `axios`.

---

## 2. Primary Performance Bottlenecks & Caching Gaps (`CACHE-01`)

1. **4,000 ms hardcoded `withAuthDelay`:** Dominates perceived frontend startup & sign-in latency.
2. **Synchronous Event-Loop Blocking (`CON-001`):** `pypdf`, `bcrypt`, and Google JWKS HTTP calls block all concurrent async traffic.
3. **Sequential Turn 1 Auto-Title (`LLM-001`):** `/chat` awaits `generate_auto_title` before starting `generate_chat_response`, adding an entire LLM RTT before answer generation begins.
4. **Non-Streaming `/chat` (`REL-001`):** TTFT equals full generation time; long answers risk proxy timeouts.
5. **Sequential Embedding Sub-Batches (`EMB-002`):** `embed_documents` ignores `JINA_MAX_CONCURRENCY=2` by awaiting each sub-batch sequentially.
6. **Zero Caching (`CACHE-01`):** No in-memory LRU+TTL cache exists for query embeddings (`embed_query`), `/api/documents` filename lists (`distinct("filename")`), or provider catalog metadata. Adding a simple in-process bounded LRU+TTL cache (keyed by `(provider, model, dims, normalized_query)`) cuts repeated query embedding calls and latency without needing Redis.

---

## 3. Scalability Projections & Personal-Use Infrastructure Sizing (`SCALE-01`)

Estimates below use ~15–25 chunks/document (avg 15 pages), 768 floats/chunk (~6–8 KB BSON doc per chunk including 768-dim array + ~1 KB text + metadata; HNSW index RAM adds ~3–5 KB/vector).

| Corpus Size | Est. Chunks | Est. MongoDB Data Size | Est. HNSW Index Footprint | Atlas Tier & Single-VPS Fit | Bottlenecks Expected |
|---|---:|---:|---:|---|---|
| **10 docs** | ~200 | ~1.5 MB | ~0.8 MB | Atlas M0 (512 MB) + 2 vCPU / 4 GB VPS: **Ample** | Event-loop blocking during upload |
| **100 docs** | ~2,000 | ~15 MB | ~8 MB | Atlas M0 (512 MB) + 2 vCPU / 4 GB VPS: **Fits easily** | `match_target_document` false collisions; no pagination |
| **1,000 docs** | ~20,000 | ~150 MB | ~80 MB | Atlas M0 (512 MB) **Tight** (M2/M10 or local Atlas recommended); 2 vCPU / 4 GB VPS **Adequate** | `distinct("filename")` scan without index; unpaginated `/api/documents`; M0 index/RAM ceilings |
| **10,000 docs** | ~200,000 | ~1.5 GB | ~800 MB | **Exceeds Atlas M0 (512 MB)** -> requires Atlas M10+ (2+ GB RAM) or local `mongodb-atlas-local` on **4 vCPU / 8–12 GB RAM VPS** | Dense-only retrieval precision degradation without hybrid + metadata filters; ingestion concurrency queue needed |

**Infrastructure Recommendation (`R09`, `R10`):**
- A **single-VPS profile (2 vCPU / 4 GB RAM, or 2 vCPU / 12 GB RAM)** running FastAPI (1–2 workers with `asyncio.to_thread` / 2-worker process pool for PDFs) + Caddy + MongoDB Atlas easily supports **10 to 1,000+ personal documents** with generous headroom—**without** Kubernetes, Kafka, Redis, or Elasticsearch.
- Dedicated background worker queues or self-hosted Atlas-local (`4 vCPU / 8–12 GB`) only become justified beyond ~1,000+ documents or heavy multi-user concurrency.

---

## 4. FinOps & Cost Efficiency Analysis (`COST-01`)

### 4.1 Token & Cost Amplifiers Found in Code
- **Turn 1 Extra Call:** Every new chat incurs 1 extra `generate_auto_title` call (`groq/gpt-oss-20b`), and follow-up turns incur 1 extra `condense_query_with_history` call (`max_completion_tokens=64`).
- **Context Overhead:** Adaptive top-k fetches 6 chunks (~1,500–2,000 input tokens) or 12 chunks (~3,000–4,000 input tokens) + system prompt (~250 tokens) + up to 10 history turns (~1,000 tokens) = **~2,750–5,250 input tokens/query**.
- **Duplicate Retries / Re-uploads:** `AsyncOpenAI` `max_retries=2` can triple transient error calls; duplicate PDF uploads (`ING-001`) re-embed identical files at full Jina token cost.
- **No Spending Caps / Usage Accounting:** `response.usage` (`prompt_tokens`, `completion_tokens`) is never extracted or summed per user/day.

### 4.2 Cost Estimation Formulas & Representative Usage Profiles
Because provider token pricing varies across Gemini, Groq, and third-party proxies (and free tiers carry zero dollar spend up to rate ceilings), exact costs follow:

$$\text{Monthly LLM Cost} = Q_{\text{day}} \times 30 \times \left(\frac{\bar{T}_{\text{in}}}{10^6} P_{\text{in}} + \frac{\bar{T}_{\text{out}}}{10^6} P_{\text{out}}\right) + \text{AuxCalls}$$

Assuming average RAG query = **3,500 input tokens** (`~8 chunks + history + prompt`), **400 output tokens**, plus **0.5 auxiliary calls/query** (`300 in / 40 out` for title/condense), and **200 pages/month ingested** (`~700 chunks`, `~150K Jina tokens`):

| Daily Usage Profile | Monthly Queries | Monthly LLM Input Tokens | Monthly LLM Output Tokens | Monthly Jina Tokens | Free-Tier / Low-Cost Feasibility |
|---|---:|---:|---:|---:|---|
| **Light (10 q/day)** | 300 | ~1.10M | ~0.13M | ~0.16M (incl. queries) | Easily fits Groq/Gemini free tiers & Jina 1M/10M free tokens |
| **Moderate (50 q/day)** | 1,500 | ~5.48M | ~0.63M | ~0.23M | Likely hits free-tier RPM/TPM bursts; ~\$0.50–\$2.00/mo on Flash-tier paid APIs (exact rate depends on provider) |
| **Heavy (200 q/day)** | 6,000 | ~21.9M | ~2.52M | ~0.45M | Requires paid tier / rate-limit headroom; caching & score-gated abstentions cut LLM calls ~15–25% |

*(Note: Unverified third-party proxy domains in `llm_providers.py` have unknown pricing/rate limits; explicit usage logging + soft daily user token budgets should be added before heavy usage.)*
