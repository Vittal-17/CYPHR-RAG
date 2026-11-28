"""Providers API routes."""

from app.core.dependencies import get_current_user
from app.core.http import set_no_store_headers
from embeddings import EmbeddingConfigurationError
from fastapi import APIRouter, Depends, Request, Response
from app.core.context import get_runtime


async def get_llm_providers(request: Request, response: Response, current_user: dict = Depends(get_current_user)):
    runtime = get_runtime(request)
    set_no_store_headers(response)
    try:
        runtime.embeddings.resolve_embedding()
    except EmbeddingConfigurationError:
        return {"providers": [], "default_provider": None, "default_model": None}
    return runtime.llm.get_public_provider_catalog()


def build_router(limit) -> APIRouter:
    router = APIRouter()
    router.get("/api/llm/providers")(limit("general")(get_llm_providers))
    return router
