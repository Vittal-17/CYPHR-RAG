# 06 — Validated Remediation Dependency Graph & Roadmap

---

## 1. Reconciliation of Original Conflicts

- `00-EXECUTIVE-SUMMARY.md` §6 referenced 8 phases / `M-01`–`M-15`, conflicting with `13-REMEDIATION-ROADMAP.md` (6 phases / `M-01`–`M-14`). We adopt the **14-mission (`M-01`–`M-14`)** structure with **three dependency corrections**:
  1. **Decouple `M-01` from `M-03`'s full multi-KB redesign:** `M-01` only needs a minimal, idempotent `users.email` unique index + lowercase canonicalization + `email_verified` field (reversible, zero data loss), rather than waiting for `user_id`/`kb_id` backfill.
  2. **Decouple `M-02` from `kb_id`:** `M-02` only needs `M-01` + a minimal `users.token_version` (or `sessions` collection) and must preserve cross-origin privacy-browser support via a single-use OAuth exchange code if Vercel+Render remains supported.
  3. **Promote `PRIV-001` proxy quarantine out of `M-13`:** Quarantining unverified third-party LLM proxies and fixing `privacy.html` should happen immediately after `M-01` (or as `M-02b`) rather than waiting until Phase 5.

---

## 2. Validated Dependency Graph

```mermaid
flowchart TD
    M01["M-01 (Revised): Origin Allowlist, Bound CSRF, OAuth Takeover Guard, Proxy Hardening & users.email Unique Index"] --> M02["M-02: Session Revocation, Exchange Code & Cookie-First Auth"]
    M01 --> M02B["M-02b (Early Privacy): Quarantine Unverified LLM Proxies & Fix privacy.html"]
    M01 --> M12["M-12: Supply Chain, Non-Root Containers, Caddy CSP & CI SCA"]
    M03["M-03: Full DB Indexes, Immutable user_id/kb_id Schema & vector_index.json"] --> M04["M-04: Document Registry, Safe Parsing & to_thread Offloading"]
    M03 --> M05["M-05: Atomic Chat Persistence, CAS Guard & Fast Unit Tests"]
    M03 --> M13["M-13: Structured Observability & DR Tooling"]
    M06["M-06: Modular Backend Refactor & Lifespan Settings DI"] --> M04
    M06 --> M07["M-07: Golden RAG Eval Dataset & Two-Tier Benchmark Harness"]
    M04 --> M07
    M07 --> M08["M-08: Score Gating, Eval-Guided Hybrid Retrieval, Clean Chunking & Embedding Provenance"]
    M08 --> M09["M-09: Deterministic [C#] Citations & Prompt Boundary Isolation"]
    M05 --> M10["M-10: Bounded Timeouts, SSE Streaming, Utility LLM & Query Cache"]
    M09 --> M11["M-11: Frontend UX, 401 Reset, CSP & Clickable Citations"]
    M10 --> M11
    M11 --> M12
    M08 --> M14["M-14: Optional Extensions (TXT/MD/DOCX, Local Ollama, OCR)"]
```

---

## 3. Core Guardrails Confirmed

- Security fixes (`M-01`, `M-02`, `M-02b`) **never** wait for paid RAG semantic evaluations (`M-07`).
- Major RAG retrieval tuning (`M-08`) **must** follow `M-07` golden baselines and measure every change against explicit `Recall@K`, `MRR`, and `Abstention` targets.
- Every schema/embedding migration (`M-03`, `M-08`) must preserve existing user documents and include a documented rollback path.
