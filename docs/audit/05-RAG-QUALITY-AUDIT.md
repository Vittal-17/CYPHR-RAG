# 05 — RAG Quality Audit

This report audits CYPHR's end-to-end RAG pipeline (`ING-01`, `CHUNK-01`, `EMB-01`, `VEC-01`, `RET-01`, `CTX-01`, `GEN-01`, `CITE-01`) against the conceptual reference RAG pipeline.

---

## 1. Conceptual Reference Pipeline Comparison

| Pipeline Stage | Current CYPHR Status | Audit Gap |
|---|---|---|
| **Document Ingestion** | | |
| Auth & Upload Guard | Implemented (`get_current_user`, 25MB limit) | Missing `None` filename guard, magic bytes (`%PDF-`), case-insensitive `.PDF` (`ING-001`) |
| Document Registration & Dedup | **Missing** | No `documents` collection, no SHA-256 hash, duplicate uploads insert duplicate chunks (`ING-001`) |
| Extraction & Normalization | Partial (`pypdf` per-page) | Sync blocking (3.38s/200p), crashes 500 on encrypted PDF, no OCR/tables/Unicode norm (`ING-001`, `CON-001`) |
| Structure & Chunking | Partial (Uppercase regex + 1000-char) | Noisy header regex (`HTTP 500`), page-isolated splits, no token counting, overlap infinite loop (`CHUNK-001`) |
| Embedding & Persistence | Strong client (`JinaEmbeddingProvider`) | Duplicate class shadow, `bool` validation gap, governor token leak on error (`EMB-001`, `EMB-002`) |
| Index Readiness Check | **Missing** | No `vector_index` check or model/dimension filter (`EMB-001`, `DATA-002`) |
| **Query & Generation** | | |
| Scope & Query Rewriting | Heuristic (`match_target_document`, `condense_query_with_history`) | Substring stem bugs, 1-doc lock, affinity trap, hardcoded Groq fails if disabled (`RET-002`, `LLM-001`) |
| Dense + Hybrid + Reranking | Dense `$vectorSearch` only | **Ignores `vectorSearchScore`**, no lexical/BM25 hybrid search, no reranker (`RET-001`) |
| Context Engineering | Concatenation + 400-char history slice | No token budgeting per model, `</context>` breakout risk (`CTX-001`, `SEC-009`) |
| Grounded Generation & Citations | Anti-sycophancy prompt + `### Sources` heuristic | **Forced `i==0` citation on abstention**, raw list substring false citations (`CITE-001`, `CITE-002`) |

---

## 2. Document Ingestion (`ING-01`)

- **Confirmed Bugs (`ING-001`):**
  1. **Encrypted PDFs crash with 500:** `extract_text_from_pdf` (`services.py:44-63`) wraps only `PdfReader(...)` in `try/except`, leaving `len(reader.pages)` and `page.extract_text()` unguarded. Dynamically tested encrypted PDF raised `pypdf.errors.FileNotDecryptedError` -> HTTP 500.
  2. **Duplicate uploads pollute retrieval:** No `documents` metadata collection or content hash exists. Uploading `doc.pdf` twice creates 2x chunks with identical `filename`, `page`, and `chunk_index`, causing top-k vector results to return redundant copies of the same chunk.
  3. **Filename handling flaws:** `file.filename.endswith('.pdf')` (`main.py:1024`) rejects `.PDF`, crashes on `None`, omits `%PDF-` magic-byte checks, and allows `sub/dir.pdf` (200 OK) which becomes permanently undeletable via `DELETE /api/documents/{filename}` (404 Not Found).
  4. **Memory buffering:** `main.py:1027-1031` buffers up to 25 MB PDF bytes and `services.py:147-181` holds all up to 5,000 chunk embeddings (`~15-30+ MB` Python dicts) in RAM before a single `insert_many`.
  5. **Format coverage:** Only text-extractable PDFs work; scanned/image PDFs return 400 (`no extractable text`), and DOCX/TXT/MD/HTML are unsupported (`FUT-001`).

---

## 3. Chunking Intelligence (`CHUNK-01`)

- **Implementation (`services.py:31-143`):**
  - Splits per page (`for page_info in pages_data:`), detects section headers via `detect_section_header()`, chunks each block via `chunk_text(block_text, chunk_size=1000, overlap=200)`, and prepends `[Section: {active_section}]\n`.
- **Verified Weaknesses:**
  1. **False-positive section headers:** `^[A-Z0-9\s&/\-_—]{3,40}$` matches `"HTTP 500"`, `"API KEY"`, `"Q1 2025"`, `"US-CERT"`, `"NOTE 1"` (confirmed dynamically). Every match flushes the current chunk mid-paragraph and overwrites `active_section` across subsequent text.
  2. **Page-boundary fragmentation:** `current_block_lines` is flushed at the end of every page (`services.py:132-142`), severing multi-page paragraphs, tables, and lists with zero cross-page overlap.
  3. **Character vs. token sizing:** 1,000 characters varies from ~150 to ~350+ tokens depending on code, numbers, or multilingual Unicode text; non-Latin scripts shrink effective semantic coverage.
  4. **Infinite loop risk (`services.py:96`):** `start += chunk_size - overlap` has no guard checking `overlap < chunk_size`; calling `chunk_text(..., chunk_size=100, overlap=200)` loops infinitely.
  5. **Table destruction:** `pypdf` extracts tables as unstructured whitespace/newlines, which `chunk_text` splits mid-row without preserving column headers.

---

## 4. Embedding Architecture (`EMB-01`)

- **Verified Strengths:** `JinaEmbeddingProvider` sends `task="retrieval.query"` for queries and `task="retrieval.passage"` for chunks (`jina-embeddings-v3`), enforces `EMBEDDING_DIMENSIONS` (`768`), checks `math.isfinite`, validates batch response indices against duplicates/out-of-bounds/count mismatches, and bounds TPM/RPM with `JinaQuotaGovernor`.
- **Confirmed Defects (`EMB-001`, `EMB-002`):**
  1. **Shadowed duplicate class (`embeddings.py:100-303`):** `class JinaEmbeddingProvider` is defined twice; lines 100–209 are dead/overwritten code containing abstract/stub methods inside the concrete class.
  2. **`bool` passes numeric check (`embeddings.py:49`):** `isinstance(True, (int, float))` is `True` (confirmed dynamically).
  3. **Missing model provenance filter:** Chunks store `embedding_provider`, `embedding_model`, and `embedding_dimensions`, yet `$vectorSearch` (`services.py:308-353`) never filters by them—switching embedding models silently mixes incompatible vector spaces.
  4. **Governor & caching flaws:** Failed HTTP 422/401 requests leave phantom tokens in `quota_governor.history` (172 tokens confirmed dynamically); `embed_documents` iterates `sub_batches` sequentially despite `JINA_MAX_CONCURRENCY=2`; zero query/document embedding caching exists.

---

## 5. Vector Search & Retrieval Intelligence (`VEC-01`, `RET-01`, `RET-02`)

- **Ignored Similarity Scores (`RET-001`):** `services.py:350` projects `"score": {"$meta": "vectorSearchScore"}`, yet `score` is never inspected. Irrelevant chunks (e.g., `score=0.12` tested dynamically) enter `<context>` unchecked.
- **Dense-Only Blind Spots (`RET-001`):** Relying exclusively on 768-dim dense embeddings degrades recall for exact invoice numbers, CVEs, acronyms, error codes, proper nouns, and exact dates where Atlas `$search` (BM25) + Reciprocal Rank Fusion (RRF) excels. No cross-encoder reranking or MMR diversity exists.
- **Document Router Bugs (`RET-002`):** `match_target_document()` (`services.py:186-235`) creates three failure modes confirmed dynamically:
  - **Substring stem collision:** `"Explain the protest movement"` matches `test.pdf` (`"test" in "protest"`); `"What is my biology grade?"` matches `bio.pdf`.
  - **Cross-document blindness:** `"Compare resume.pdf and handbook.pdf"` returns only `"resume.pdf"`, hiding `handbook.pdf` from `$vectorSearch`.
  - **Conversational affinity lock:** Generic `follow_up_tokens` (`"projects"`, `"skills"`, `"experience"`) lock `"Tell me about my projects"` onto whichever file was mentioned in the previous turn (`handbook.pdf`), missing `resume.pdf`.
- **Query Condensation Limitations (`services.py:238-289`):** Condenses only up to the last 3 history messages truncated to 250 chars and fails if Groq is disabled (`LLM-001`).

---

## 6. Context Engineering (`CTX-01`)

- **Zero Token Budgeting:** `ModelDefinition` (`llm_providers.py:9-12`) stores only `id` and `name`—no `context_window` or `max_output_tokens`. `generate_chat_response` passes up to 12 chunks (`~12k chars`) + 10 history turns + system prompt blindly.
- **Crude History Truncation (`services.py:403-407`):** Slices assistant replies at `400` chars and user turns at `500` chars, truncating lists/facts needed for multi-turn follow-ups.
- **Duplicate Query & Boundary Mixing (`SEC-009`):** `query` is inserted inside both the `system` prompt (`line 384`) and the final `user` turn (`line 411`).

---

## 7. Generation Faithfulness & Citation Integrity (`GEN-01`, `CITE-01`, `CITE-002`)

- **Forced `i == 0` Citation on Abstention (`CITE-001`):** `services.py:454` sets `is_utilized = (i == 0) or (filename in answer) or (overlap >= 2)`. Even when the LLM correctly replies *"I do not have enough information..."*, CYPHR unconditionally attaches `results[0]` under `### 📚 Sources:` (confirmed dynamically).
- **Substring List Overlap Bug (`CITE-001`):** `chunk_words` (`services.py:449-453`) is a `list` (not `set`), and `w in answer_lower` performs unanchored substring checks. Two occurrences of `"data"` in an unrelated chunk match `"metadata"` once in the answer (`overlap == 2`), producing fabricated citations (confirmed dynamically).
- **Unverified LLM Inline Claims (`GEN-01`, `CITE-001`):** The LLM is never instructed to emit verifiable chunk IDs (`[C1]`, `[C2]`) and the backend performs zero deterministic verification between claims, cited pages, and source excerpts.
- **Frontend `splitSources()` False Positives (`CITE-002`):** `frontend/src/lib/citations.js:19` makes `(Page N)` optional (`?`), stripping any legitimate LLM-generated `### Sources` bullet list into fake document chips in `SourceList`.
