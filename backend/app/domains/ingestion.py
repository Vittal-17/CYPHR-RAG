"""PDF parsing, chunk embedding, and scoped chunk persistence."""

import asyncio
import hashlib
import io
import logging
import re
import uuid
from typing import Awaitable, Callable

from fastapi import HTTPException
from pypdf import PdfReader
from pypdf.errors import FileNotDecryptedError

from app.domains.document_registry import FAILED, READY, DocumentRegistry, DocumentStorageError, now
from config import IngestionSettings
from database import MongoStore, is_valid_id
from embeddings import EmbeddingClients, EmbeddingConfigurationError, EmbeddingQuotaError

logger = logging.getLogger(__name__)

INGESTION_TIMEOUT_SECONDS = 120
MAX_INSERT_CHUNKS = 500
MAX_EXTRACTED_CHARACTERS = 5_000_000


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

class PdfLimitError(ValueError):
    """The uploaded PDF exceeds an ingestion resource limit."""


def sanitize_pdf_filename(filename: str | None) -> str:
    basename = (filename or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    if not basename.lower().endswith(".pdf"):
        raise ValueError("Only PDF files are supported.")
    stem = re.sub(r"[^\w. -]", "_", basename[:-4]).strip(" .")[:180]
    return (stem or "document") + basename[-4:]


def extract_text_from_pdf(pdf_bytes: bytes, max_pages: int | None = None) -> list[dict]:
    """Extracts text from a PDF file page by page, preserving metadata."""
    if max_pages is None:
        max_pages = IngestionSettings.from_env().max_pdf_pages
    pages, _ = _read_pdf(pdf_bytes, max_pages)
    return pages


def _read_pdf(pdf_bytes: bytes, max_pages: int) -> tuple[list[dict], int]:
    if not pdf_bytes.startswith(b"%PDF-"):
        raise ValueError("Invalid or corrupted PDF file.")
    try:
        reader = PdfReader(io.BytesIO(pdf_bytes), strict=True)
        if reader.is_encrypted:
            raise FileNotDecryptedError("Encrypted PDF")
        page_count = len(reader.pages)
        if page_count > max_pages:
            raise PdfLimitError(f"PDF has too many pages. Maximum is {max_pages}.")

        pages_data = []
        character_count = 0
        for i, page in enumerate(reader.pages):
            page_text = page.extract_text()
            if page_text and page_text.strip():
                character_count += len(page_text)
                if character_count > MAX_EXTRACTED_CHARACTERS:
                    raise PdfLimitError("PDF contains too much extractable text.")
                pages_data.append({"page": i + 1, "text": page_text})
    except PdfLimitError:
        raise
    except FileNotDecryptedError:
        raise ValueError("Encrypted PDF files are not supported.") from None
    except Exception:
        # Only return controlled failures. Parser exceptions may include file content.
        raise ValueError("Invalid or corrupted PDF file.") from None

    if not pages_data:
        raise ValueError("PDF contains no extractable text.")
    return pages_data, page_count


def chunk_text(text: str, chunk_size: int = 1000, overlap: int = 200) -> list[str]:
    """Splits text into chunks of `chunk_size` characters with an `overlap`, respecting paragraph/sentence boundaries."""
    return list(_iter_chunks(text, chunk_size, overlap))


def _iter_chunks(text, chunk_size=1000, overlap=200):
    if chunk_size <= 0 or not 0 <= overlap < chunk_size:
        raise ValueError("Invalid chunk size or overlap.")
    start = 0
    text_len = len(text)

    while start < text_len:
        end = start + chunk_size
        if end >= text_len:
            yield text[start:]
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
            yield text[start:split_pos]
            start = max(start + 1, split_pos - overlap)
        else:
            yield text[start:end]
            start += chunk_size - overlap

def _prepare_pdf(pdf_bytes, settings):
    pages_data, page_count = _read_pdf(pdf_bytes, settings.max_pdf_pages)
    chunks = []
    active_section = None

    def append_block(lines, page):
        for chunk in _iter_chunks("\n".join(lines).strip()):
            if len(chunks) >= settings.max_chunks_per_document:
                raise PdfLimitError(f"PDF produces too many text chunks. Maximum is {settings.max_chunks_per_document}.")
            enriched = f"[Section: {active_section}]\n{chunk}" if active_section else chunk
            entry = {"page": page, "chunk_index": len(chunks), "text": enriched}
            if active_section:
                entry["section"] = active_section
            chunks.append(entry)

    for page in pages_data:
        block = []
        for line in page["text"].splitlines():
            header = detect_section_header(line)
            if header:
                append_block(block, page["page"])
                block = []
                active_section = header
            block.append(line)
        append_block(block, page["page"])
    return chunks, page_count


class IngestionService:
    def __init__(self, mongo: MongoStore, embeddings: EmbeddingClients, settings: IngestionSettings):
        self.mongo = mongo
        self.embeddings = embeddings
        self.settings = settings
        self.registry = DocumentRegistry(mongo)
        self.admission = asyncio.Semaphore(2)
        self._parsers = asyncio.Semaphore(2)
        self._parser_tasks: set[asyncio.Task] = set()

    async def _parse(self, pdf_bytes):
        await self._parsers.acquire()
        task = asyncio.create_task(asyncio.to_thread(_prepare_pdf, pdf_bytes, self.settings))
        self._parser_tasks.add(task)

        def release_parser(done):
            self._parser_tasks.discard(done)
            self._parsers.release()
            if not done.cancelled():
                done.exception()

        task.add_done_callback(release_parser)
        # A cancelled request must not free the slot until its thread actually exits.
        return await asyncio.shield(task)

    async def process_and_store_document(
        self,
        filename: str,
        pdf_bytes: bytes,
        user_id: str,
        kb_id: str,
        doc_id: str | None = None,
        pre_insert_check: Callable[[], Awaitable[None]] | None = None,
        *,
        lease_id: str | None = None,
    ) -> str:
        if not isinstance(user_id, str) or not user_id.strip():
            raise ValueError("Authenticated user_id is required.")
        if not isinstance(kb_id, str) or not kb_id.strip():
            raise ValueError("Authenticated kb_id is required.")
        if doc_id is not None and not is_valid_id(doc_id):
            raise ValueError("Invalid doc_id.")
        scope = {"user_id": user_id.strip(), "kb_id": kb_id.strip()}
        filename = sanitize_pdf_filename(filename)
        if len(pdf_bytes) > self.settings.max_pdf_size_bytes:
            raise PdfLimitError("PDF is too large.")
        if not pdf_bytes.startswith(b"%PDF-"):
            raise ValueError("Invalid or corrupted PDF file.")
        token = str(uuid.uuid4())
        record = None
        identity = None
        staged = False
        try:
            async with asyncio.timeout(INGESTION_TIMEOUT_SECONDS):
                try:
                    record, owns_attempt = await self.registry.claim(
                        scope, hashlib.sha256(pdf_bytes).hexdigest(), filename, doc_id, token, lease_id,
                    )
                except HTTPException:
                    raise
                except Exception:
                    raise DocumentStorageError("Unable to reserve document for ingestion.") from None
                if not owns_attempt:
                    if pre_insert_check:
                        await pre_insert_check()
                    return record["doc_id"]

                identity = {**scope, "doc_id": record["doc_id"]}
                chunks, page_count = await self._parse(pdf_bytes)
                if not chunks:
                    raise ValueError("PDF contains no extractable text.")
                provider = self.embeddings.get_embedding_provider()
                provenance = {
                    "embedding_provider": getattr(provider, "provider_id", "jina"),
                    "embedding_model": getattr(provider, "model_id", "jina-embeddings-v3"),
                    "embedding_dimensions": getattr(provider, "dimensions", 768),
                }
                pending = []
                created_at = now()
                batch_size = min(self.embeddings.settings.batch_size, MAX_INSERT_CHUNKS)
                for start in range(0, len(chunks), batch_size):
                    batch = chunks[start:start + batch_size]
                    vectors = await self._embed_batch(provider, batch)
                    for chunk, vector in zip(batch, vectors, strict=True):
                        pending.append({
                            **identity, **chunk, **provenance, "registry_managed": True, "ingestion_attempt": token,
                            "created_at": created_at,
                            "filename": record["filename"], "embedding": vector,
                            "chunk_id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"cyphr:{record['doc_id']}:{chunk['chunk_index']}")),
                        })
                    if len(pending) >= MAX_INSERT_CHUNKS:
                        if not staged and pre_insert_check:
                            await pre_insert_check()
                        await self._insert(pending[:MAX_INSERT_CHUNKS])
                        staged = True
                        pending = pending[MAX_INSERT_CHUNKS:]
                if pending:
                    if not staged and pre_insert_check:
                        await pre_insert_check()
                    await self._insert(pending)
                    staged = True

                if pre_insert_check:
                    await pre_insert_check()
                try:
                    await self.registry.transition(
                        scope, record["doc_id"], token, READY,
                        metadata={**provenance, "page_count": page_count, "chunk_count": len(chunks), "published_attempt": token},
                    )
                except (Exception, asyncio.CancelledError):
                    raise DocumentStorageError("Document publication could not be confirmed.") from None
                return record["doc_id"]
        except DocumentStorageError:
            raise
        except Exception as exc:
            # If the deadline cancelled the claim or a write, the result is uncertain.
            if isinstance(exc, TimeoutError) and (record is None or not identity):
                raise DocumentStorageError("Document ingestion timed out during reservation.") from None
            if identity:
                try:
                    if staged:
                        await self.mongo.collection.delete_many({**identity, "ingestion_attempt": token})
                        if await self.mongo.collection.count_documents(identity):
                            raise DocumentStorageError("Staged chunks remain after cleanup.")
                    await self.registry.transition(scope, record["doc_id"], token, FAILED)
                except Exception:
                    raise DocumentStorageError("Document cleanup could not be confirmed.") from None
            if isinstance(exc, TimeoutError):
                raise HTTPException(504, "Document ingestion timed out.") from None
            raise

    async def _insert(self, documents):
        try:
            await self.mongo.collection.insert_many(documents)
        except (Exception, asyncio.CancelledError):
            raise DocumentStorageError("Database insertion failed. Upload aborted.") from None

    @staticmethod
    async def _embed_batch(provider, batch):
        try:
            vectors = await provider.embed_documents([chunk["text"] for chunk in batch])
            if len(vectors) != len(batch):
                raise ValueError("Embedding count mismatch")
            return vectors
        except EmbeddingQuotaError:
            logger.error("Upload aborted due to quota exhaustion.")
            raise RuntimeError("Embedding quota exhausted. Please try again later.") from None
        except EmbeddingConfigurationError:
            raise
        except Exception:
            logger.warning("Upload aborted because document embedding failed.")
            raise RuntimeError("Failed to generate embeddings. Upload aborted.") from None
