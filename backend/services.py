"""Standalone entry points retained for callers outside the ASGI application."""

from app.domains.ingestion import (
    COMMON_SECTION_HEADERS,
    DocumentStorageError,
    IngestionService,
    chunk_text,
    detect_section_header,
    extract_text_from_pdf as _extract_text_from_pdf,
)
from app.domains.retrieval import RetrievalService, match_target_document
from config import IngestionSettings, load_environment
from database import standalone_store
from embeddings import standalone_clients as standalone_embeddings
from llm_providers import standalone_clients as standalone_llm


def extract_text_from_pdf(pdf_bytes: bytes, max_pages: int | None = None) -> list[dict]:
    """Extract PDF text using the standalone environment when no limit is supplied."""
    if max_pages is None:
        load_environment()
    return _extract_text_from_pdf(pdf_bytes, max_pages)


def _ingestion():
    return IngestionService(standalone_store(), standalone_embeddings(), IngestionSettings.from_env())


def _retrieval():
    return RetrievalService(standalone_store(), standalone_embeddings(), standalone_llm())


async def process_and_store_document(filename, pdf_bytes, user_id, kb_id, doc_id=None, pre_insert_check=None):
    return await _ingestion().process_and_store_document(filename, pdf_bytes, user_id, kb_id, doc_id, pre_insert_check)


async def generate_chat_response(query, user_id, kb_id, provider_id=None, model_id=None, chat_history=None, target_doc_id=None):
    return await _retrieval().generate_chat_response(query, user_id, kb_id, provider_id, model_id, chat_history, target_doc_id)


async def condense_query_with_history(query, chat_history=None):
    return await _retrieval().condense_query_with_history(query, chat_history)


async def generate_auto_title(query):
    return await _retrieval().generate_auto_title(query)
