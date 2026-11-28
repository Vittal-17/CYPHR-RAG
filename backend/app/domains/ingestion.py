"""PDF parsing, chunk embedding, and scoped chunk persistence."""

import io
import logging
import re
import uuid
from datetime import datetime, timezone
from typing import Awaitable, Callable

from pypdf import PdfReader

from config import IngestionSettings
from database import MongoStore
from embeddings import EmbeddingClients, EmbeddingConfigurationError, EmbeddingQuotaError

logger = logging.getLogger(__name__)

class DocumentStorageError(RuntimeError):
    """Raised when document chunk persistence fails with uncertain DB outcome."""


COMMON_SECTION_HEADERS = {
    "PROJECTS", "TECHNICAL SKILLS", "PROFESSIONAL SUMMARY", "WORK EXPERIENCE",
    "EXPERIENCE", "EDUCATION", "EDUCATION & TRAINING", "SKILLS", "SUMMARY",
    "CERTIFICATIONS", "PUBLICATIONS", "AWARDS", "OVERVIEW", "KEY HIGHLIGHTS",
    "EMPLOYMENT HISTORY", "ACADEMIC BACKGROUND", "CORE COMPETENCIES"
}

def detect_section_header(line: str) -> str | None:
    """Identifies structural section headers in documents and resumes."""
    stripped = line.strip().rstrip(":")
    if not stripped or len(stripped) > 50:
        return None
    upper = stripped.upper()
    if upper in COMMON_SECTION_HEADERS:
        return upper
    if re.match(r'^[A-Z0-9\s&/\-_—]{3,40}$', stripped) and any(c.isalpha() for c in stripped):
        if not stripped.startswith("PAGE ") and stripped not in {"PDF", "RESUME", "CURRICULUM VITAE"}:
            return upper
    return None

def extract_text_from_pdf(pdf_bytes: bytes, max_pages: int | None = None) -> list[dict]:
    """Extracts text from a PDF file page by page, preserving metadata."""
    if max_pages is None:
        max_pages = IngestionSettings.from_env().max_pdf_pages
    try:
        reader = PdfReader(io.BytesIO(pdf_bytes))
    except Exception:
        raise ValueError("Invalid or corrupted PDF file.")

    if len(reader.pages) > max_pages:
        raise ValueError(f"PDF has too many pages. Maximum is {max_pages}.")

    pages_data = []
    for i, page in enumerate(reader.pages):
        page_text = page.extract_text()
        if page_text and page_text.strip():
            pages_data.append({"page": i + 1, "text": page_text})

    if not pages_data:
        raise ValueError("PDF contains no extractable text.")

    return pages_data

def chunk_text(text: str, chunk_size: int = 1000, overlap: int = 200) -> list[str]:
    """Splits text into chunks of `chunk_size` characters with an `overlap`, respecting paragraph/sentence boundaries."""
    if not text:
        return []
    if len(text) <= chunk_size:
        return [text]

    chunks = []
    start = 0
    text_len = len(text)

    while start < text_len:
        end = start + chunk_size
        if end >= text_len:
            chunks.append(text[start:])
            break

        # Search for a natural split boundary within the last 150 characters of window
        search_window = text[max(start, end - 150):end]
        split_pos = -1
        for delim in ["\n\n", "\n", ". ", " "]:
            idx = search_window.rfind(delim)
            if idx != -1:
                split_pos = max(start, end - 150) + idx + (len(delim) if delim in ("\n\n", "\n", ". ") else 0)
                break

        if split_pos > start:
            chunks.append(text[start:split_pos])
            start = max(start + 1, split_pos - overlap)
        else:
            chunks.append(text[start:end])
            start += chunk_size - overlap

    return chunks

class IngestionService:
    def __init__(self, mongo: MongoStore, embeddings: EmbeddingClients, settings: IngestionSettings):
        self.mongo = mongo
        self.embeddings = embeddings
        self.settings = settings

    async def process_and_store_document(
        self,
        filename: str,
        pdf_bytes: bytes,
        user_id: str,
        kb_id: str,
        doc_id: str | None = None,
        pre_insert_check: Callable[[], Awaitable[None]] | None = None,
    ) -> str:
        """Extracts text, chunks it with section-awareness, generates embeddings, and stores in MongoDB."""
        if not isinstance(user_id, str) or not user_id.strip():
            raise ValueError("Authenticated user_id is required.")
        if not isinstance(kb_id, str) or not kb_id.strip():
            raise ValueError("Authenticated kb_id is required.")
        clean_user_id = user_id.strip()
        clean_kb_id = kb_id.strip()
        resolved_doc_id = doc_id.strip() if isinstance(doc_id, str) and doc_id.strip() else str(uuid.uuid4())

        pages_data = extract_text_from_pdf(pdf_bytes, self.settings.max_pdf_pages)

        all_chunks_info = []
        active_section = None

        for page_info in pages_data:
            page_num = page_info["page"]
            lines = page_info["text"].splitlines()
            current_block_lines = []

            for line in lines:
                header = detect_section_header(line)
                if header:
                    # Flush existing block with previous active_section
                    if current_block_lines:
                        block_text = "\n".join(current_block_lines).strip()
                        if block_text:
                            for chunk in chunk_text(block_text):
                                enriched = f"[Section: {active_section}]\n{chunk}" if active_section else chunk
                                all_chunks_info.append({
                                    "page": page_num,
                                    "chunk_index": len(all_chunks_info),
                                    "text": enriched,
                                    "section": active_section
                                })
                        current_block_lines = []
                    active_section = header
                current_block_lines.append(line)

            # Flush remaining lines at end of page
            if current_block_lines:
                block_text = "\n".join(current_block_lines).strip()
                if block_text:
                    for chunk in chunk_text(block_text):
                        enriched = f"[Section: {active_section}]\n{chunk}" if active_section else chunk
                        all_chunks_info.append({
                            "page": page_num,
                            "chunk_index": len(all_chunks_info),
                            "text": enriched,
                            "section": active_section
                        })

        if len(all_chunks_info) > self.settings.max_chunks_per_document:
            raise ValueError(f"PDF produces too many text chunks. Maximum is {self.settings.max_chunks_per_document}.")

        docs_to_insert = []
        provider = self.embeddings.get_embedding_provider()

        batch_size = self.embeddings.settings.batch_size
        for batch_start in range(0, len(all_chunks_info), batch_size):
            batch = all_chunks_info[batch_start:batch_start + batch_size]
            batch_texts = [chunk["text"] for chunk in batch]

            try:
                batch_embeddings = await provider.embed_documents(batch_texts)
            except EmbeddingQuotaError as e:
                logger.error("Upload aborted due to quota exhaustion.")
                raise Exception("Embedding quota exhausted. Please try again later.") from e
            except EmbeddingConfigurationError:
                raise
            except Exception:
                logger.warning("Upload aborted because document embedding failed.")
                raise RuntimeError("Failed to generate embeddings. Upload aborted.") from None

            now = datetime.now(timezone.utc)
            for chunk_info, emb in zip(batch, batch_embeddings):
                doc_item = {
                    "chunk_id": str(uuid.uuid4()),
                    "doc_id": resolved_doc_id,
                    "user_id": clean_user_id,
                    "kb_id": clean_kb_id,
                    "filename": filename,
                    "page": chunk_info["page"],
                    "chunk_index": chunk_info["chunk_index"],
                    "text": chunk_info["text"],
                    "embedding": emb,
                    "embedding_provider": getattr(provider, "provider_id", "jina"),
                    "embedding_model": getattr(provider, "model_id", "jina-embeddings-v3"),
                    "embedding_dimensions": getattr(provider, "dimensions", 768),
                    "created_at": now,
                }
                if chunk_info.get("section"):
                    doc_item["section"] = chunk_info["section"]
                docs_to_insert.append(doc_item)

        if docs_to_insert:
            if pre_insert_check is not None:
                await pre_insert_check()
            try:
                await self.mongo.collection.insert_many(docs_to_insert)
            except Exception:
                logger.error("Document storage failed. Upload aborted.")
                raise DocumentStorageError("Database insertion failed. Upload aborted.") from None
        return resolved_doc_id
