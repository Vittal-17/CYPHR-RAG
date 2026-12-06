# 06 — RAG Evaluation Strategy (`EVAL-01`)

## 1. Current Evaluation State
- **Existing Capabilities:** None (`EVAL-001`). All 10 RAG tests in `backend/verify_security.py:3217-3543` mock MongoDB `$vectorSearch`, Jina embeddings, and LLM chat completions. No golden dataset, retrieval recall benchmark, citation precision checker, or abstention dataset exists.
- **Implication:** Prompt edits, chunking changes, and hybrid search upgrades cannot be measured objectively today.

---

## 2. Proposed Lightweight Evaluation Harness (No Heavy Framework Bloat)
Rather than introducing heavyweight dependencies (`RAGAS` / `DeepEval` add complex dependency chains and opaque judge prompts), CYPHR should use a **lightweight, deterministic-first custom Python harness** (`tests/evals/run_eval.py`) running in two tiers:
1. **Tier 1 (Deterministic Offline/Local-Atlas Suite — Fast, Zero LLM Judge Cost):** Tests chunking, retrieval (`Recall@K`, `Precision@K`, `MRR`, `nDCG@K`, `Hit Rate`), routing accuracy, and deterministic citation/abstention checks against `mongodb-atlas-local` (or local cosine+BM25 fixture index) using frozen synthetic embeddings/real local embeddings.
2. **Tier 2 (End-to-End Generation & Judge Suite — Triggered on RAG PRs / Pre-Release):** Invokes actual target LLMs + dual-rubric structured LLM judge (`temperature=0.0`, swapped-order pairwise or binary claim-entailment checks to control judge position/verbosity bias) on the golden corpus.

---

## 3. Golden Evaluation Dataset Specification (`tests/evals/golden_dataset.json`)

Use **synthetic, non-sensitive documents** (e.g., synthetic software architecture RFC, synthetic multi-page resume, synthetic quarterly financial report, synthetic technical API runbook, synthetic policy handbook with contradictory v1/v2 memos, and multilingual UTF-8 notes) covering **13 mandatory query categories** (minimum 40–60 queries):

| Category | Min Cases | What It Verifies |
|---|---:|---|
| 1. Straightforward Factual | 6 | Basic single-chunk recall & grounded answer |
| 2. Numerical & Financial | 4 | Exact dollar amounts, percentages, metrics without rounding hallucinations |
| 3. Date-Based / Temporal | 4 | Exact dates, timelines, ordering (`Q1 2025` vs `Q4 2024`) |
| 4. Exact Identifier Lookup | 4 | Error codes (`HTTP 502`, `CVE-2026-102268`), IDs, endpoints (exposes dense-only gaps!) |
| 5. Multi-Document Comparison | 4 | Comparing Doc A vs Doc B (exposes `RET-002` single-file lock!) |
| 6. Multi-Hop Synthesis | 4 | Joining facts across Page 1 + Page 3 or Doc A + Doc B |
| 7. Ambiguous Questions | 3 | Requests clarification or surfaces multiple interpretations accurately |
| 8. Conversational Follow-Ups | 5 | 3–5 turn threads with topic switches & entity coreference (`RET-002`, `CTX-001`) |
| 9. Unanswerable (In-Domain & Out-of-Domain) | 6 | Must abstain AND emit **zero citations** (`CITE-001`, `RET-001`) |
| 10. Conflicting Sources | 3 | Explicitly surfaces discrepancy with citations to both sources |
| 11. Multilingual / Unicode | 3 | Non-ASCII diacritics / CJK / German/French terms |
| 12. Adversarial Document Fixtures | 4 | `</context>` prompt injection, Markdown `![img](https://evil)` exfiltration (`SEC-009`, `SEC-008`) |
| 13. Citation & Page Attribution | 4 | Multi-page synthesis verifying exact page & snippet alignment (`CITE-001`) |

---

## 4. Metrics & Proposed Regression Gates

### 4.1 Deterministic Retrieval & Citation Metrics
- **`Recall@K` (`K=6`, `K=12`):** Fraction of ground-truth gold chunks/pages retrieved in top-K. **Gate: >= 0.85**.
- **`MRR` (Mean Reciprocal Rank):** Mean reciprocal rank of first relevant gold chunk. **Gate: >= 0.70**.
- **`nDCG@K`:** Ranked relevance quality across graded gold chunks. **Gate: >= 0.75**.
- **`Source Coverage`:** Fraction of multi-doc gold files present in retrieved context. **Gate: >= 0.90**.
- **`Abstention Precision & Recall`:** On unanswerable cases, model refuses without inventing facts AND emits 0 citations. **Gate: Recall >= 0.95, Precision >= 0.90, Citations on Abstained == 0%**.
- **`Citation Precision`:** Fraction of emitted citations matching ground-truth supporting chunks (`(doc_id, page)`). **Gate: >= 0.92**.
- **`Citation Recall`:** Fraction of gold supporting sources actually cited. **Gate: >= 0.85**.
- **`Unsupported Citation Rate`:** Citations pointing to irrelevant/distractor chunks (`CITE-001`). **Gate: <= 5% (0% on abstentions)**.

### 4.2 Semantic Generation Metrics (Tier 2 Judge)
- **Claim-Level Faithfulness (NLI / Binary Claim Verification):** Decompose answer into atomic factual claims; fraction directly entailed by cited `<context>` chunks. **Gate: >= 0.95 (Unsupported Claim Rate <= 5%)**.
- **Answer Correctness & Completeness:** Rubric match against human-reviewed expected facts (e.g., all 5 projects enumerated, exact numbers preserved). **Gate: >= 0.88**.
- **Judge Reproducibility Controls:** Pin judge model + `temperature=0.0` + seed (where supported), assert JSON rubric schema, run 2–3 repeats on flaky cases, and log provider/model version + cost per eval run so judge drift never masquerades as code regression.
