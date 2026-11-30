"""Standalone entry points retained for callers outside the ASGI application."""

import asyncio
from functools import lru_cache

from app.domains.ingestion import (
    COMMON_SECTION_HEADERS,
    DocumentStorageError,
    IngestionService,
    chunk_text,
    detect_section_header,
    extract_text_from_pdf as _extract_text_from_pdf,
)
from app.domains.retrieval import RetrievalService, match_target_document
from app.domains.knowledge_bases import KnowledgeBaseService
from config import IngestionSettings, load_environment, retrieval_min_score
from database import ensure_document_registry_indexes, is_valid_id, standalone_store
from embeddings import standalone_clients as standalone_embeddings
from llm_providers import standalone_clients as standalone_llm


def extract_text_from_pdf(pdf_bytes: bytes, max_pages: int | None = None) -> list[dict]:
    """Extract PDF text using the standalone environment when no limit is supplied."""
    if max_pages is None:
        load_environment()
    return _extract_text_from_pdf(pdf_bytes, max_pages)


def _ingestion():
    return _standalone_ingestion(standalone_store(), standalone_embeddings(), IngestionSettings.from_env())


@lru_cache(maxsize=1)
def _standalone_ingestion(mongo, embeddings, settings):
    return IngestionService(mongo, embeddings, settings)


def _retrieval():
    return RetrievalService(
        standalone_store(), standalone_embeddings(), standalone_llm(),
        standalone=True, min_score=retrieval_min_score(),
    )


async def process_and_store_document(filename, pdf_bytes, user_id, kb_id, doc_id=None, pre_insert_check=None):
    if not isinstance(user_id, str) or not user_id.strip():
        raise ValueError("Authenticated user_id is required.")
    if not isinstance(kb_id, str) or not kb_id.strip():
        raise ValueError("Authenticated kb_id is required.")
    if doc_id is not None and not is_valid_id(doc_id):
        raise ValueError("Invalid doc_id.")
    user_id, kb_id = user_id.strip(), kb_id.strip()
    ingestion = _ingestion()
    kbs = KnowledgeBaseService(ingestion.mongo)
    async with ingestion.admission:
        await ensure_document_registry_indexes(ingestion.registry.records)
        lease_id = await kbs._acquire_kb_write_lease(user_id, kb_id)

        async def check_kb():
            await kbs._assert_kb_active_for_write(user_id, kb_id)
            if pre_insert_check:
                await pre_insert_check()

        try:
            result = await ingestion.process_and_store_document(
                filename, pdf_bytes, user_id, kb_id, doc_id, check_kb, lease_id=lease_id,
            )
        except (DocumentStorageError, asyncio.CancelledError):
            raise
        except Exception:
            await kbs._release_kb_write_lease(user_id, kb_id, lease_id)
            raise
        await kbs._release_kb_write_lease(user_id, kb_id, lease_id)
        return result


async def generate_chat_response(
    query, user_id, kb_id, provider_id=None, model_id=None, chat_history=None, target_doc_id=None, *, structured=False,
):
    return await _retrieval().generate_chat_response(
        query, user_id, kb_id, provider_id, model_id, chat_history, target_doc_id, structured=structured,
    )


async def condense_query_with_history(query, chat_history=None):
    return await _retrieval().condense_query_with_history(query, chat_history)


async def generate_auto_title(query):
    return await _retrieval().generate_auto_title(query)
