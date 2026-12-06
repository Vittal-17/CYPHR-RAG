# 04 — RAG Correctness & Target Architecture Review

---

## 1. RAG Correctness Separation: Deterministic Defects vs. Unmeasured Hypotheses

| Issue | Classification | Independent Verification |
|---|---|---|
| Forced `i == 0` citation on abstentions (`CITE-001`) | **Deterministic Defect** | `services.py:454` unconditionally cites `results[0]`, even on `"I do not have enough information..."`. |
| Duplicate-substring overlap (`CITE-001`) | **Deterministic Defect** | `services.py:449-453` uses a non-deduplicated list of 4+ char words (`"data"` x2 matches `"metadata"`). |
| Prose `### Sources` stripped by `splitSources` (`CITE-002`) | **Deterministic Defect** | Verified via Node probe on `frontend/src/lib/citations.js`. |
| `$vectorSearch` score discarded (`RET-001`) | **Deterministic Defect** | `services.py:350` projects `vectorSearchScore` and never reads/thresholds it. |
| Substring/1-doc/affinity router bugs (`RET-002`) | **Deterministic Defect** | `services.py:186-235` matches `"test"` in `"protest"`, caps at 1 file, and locks follow-ups via `follow_up_tokens`. |
| Missing `embedding_model` filter & duplicate class (`EMB-001`) | **Deterministic Defect** | `services.py:334-344` omits model/dim filter; `embeddings.py:100,211` defines `JinaEmbeddingProvider` twice; `validate_embedding` accepts `bool`. |
| Noisy header regex & `overlap >= chunk_size` loop (`CHUNK-001`) | **Deterministic Defect** | Verified `"HTTP 500"`, `"API KEY"`, `"Q1 2025"` match `detect_section_header`; `chunk_text` lacks `overlap < chunk_size` guard. |
| Dense-only retrieval vs. Hybrid BM25/RRF/Reranking (`RET-001`) | **Unmeasured Corpus Hypothesis** | Dense-only retrieval is **not** inherently defective without corpus metrics. Hybrid BM25/RRF, reranking, and semantic chunking must be gated by `M-07` golden eval baselines (`Recall@K`, `MRR`, exact-ID hit rate) and acceptance criteria rather than adopted blindly. |
| System-role `<context>` prompt injection (`SEC-009`) | **Boundary Defect** | Moving retrieved text to `role: "user"` improves instruction hierarchy, **not** a complete prompt-injection defense on its own. |
| Citation ID `[C#]` validation (`M-09`) | **Partial Guarantee** | Deterministic `[C#]` validation proves valid source handles and 0 citations on abstention, **not** claim-level faithfulness (which requires Tier 2 NLI/entailment checks). |

---

## 2. Target Architecture Review (`11-TARGET-ARCHITECTURE.md`)

- **Preserved Stack:** Single modular FastAPI app + React 18 SPA + Caddy + MongoDB Atlas (`or mongodb-atlas-local`) is **appropriately scoped** for a personal/single-VPS RAG system. Rejecting Kubernetes, Kafka, Celery, Redis, and Elasticsearch is sound.
- **Bounded Async Processing (`CON-001`):** Offloading `pypdf`, `bcrypt`, and `google_requests` to `asyncio.to_thread()` under a bounded semaphore (plus chunked `insert_many` <=500 docs) is sufficient; an external queue system is unnecessary at personal scale.
- **Auth Deployment Topology Challenge (`M-01` / `M-02`):**
  - CYPHR currently supports **both** (1) same-origin Caddy (`cyphr.cfd` with `SameSite=Lax`) and (2) cross-origin Vercel + Render (`SameSite=None; Partitioned` + `localStorage` Bearer fallback).
  - Removing `localStorage` and `/#token=` in `M-02` **must not** silently break privacy-browser logins on cross-origin Vercel+Render. If cross-origin Vercel+Render remains supported, `M-02` must use a short-lived, single-use OAuth exchange code (exchanged via `POST` for an HttpOnly cookie, or an in-memory short-lived token only when cross-site cookies are blocked).
- **Privacy Quarantine (`PRIV-001`):** Unverified third-party proxy LLMs (`tokenforge.ai.studio`, `conduit.ozdoev.net`, `api.justwoker.icu`, `tabitoken.com`) should be disabled/quarantined behind explicit opt-in config flags and `privacy.html` corrected immediately rather than waiting for `M-13`.
