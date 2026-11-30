"""Providers API routes."""

from app.core.dependencies import get_current_user
from app.core.http import set_no_store_headers
from embeddings import EmbeddingConfigurationError
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from app.core.context import get_runtime


EMPTY_CATALOG = {"providers": [], "default_provider": None, "default_model": None}


async def get_llm_providers(request: Request, response: Response, current_user: dict = Depends(get_current_user)):
    runtime = get_runtime(request)
    set_no_store_headers(response)
    beta = runtime.settings.beta.enabled
    if beta and not runtime.beta.enabled_for(current_user["user_id"]):
        return EMPTY_CATALOG
    try:
        runtime.embeddings.resolve_embedding()
    except EmbeddingConfigurationError:
        return EMPTY_CATALOG
    return runtime.llm.get_public_provider_catalog(beta=True) if beta else runtime.llm.get_public_provider_catalog()


async def get_freellm_usage(request: Request, response: Response, current_user: dict = Depends(get_current_user)):
    runtime = get_runtime(request)
    set_no_store_headers(response)
    user = current_user["user_id"]
    if not runtime.settings.beta.enabled:
        return {"availability": "disabled"}
    try:
        usage = await runtime.beta.quota.usage(user)
    except HTTPException:
        return {"account_id": user, **runtime.beta.quota.configured_totals(), "availability": "unavailable"}
    usage["account_id"] = user
    if not runtime.beta.enabled_for(user):
        return {**usage, "availability": "disabled", "limit_reason": None, "retry_after_seconds": None}
    try:
        runtime.embeddings.resolve_embedding()
    except EmbeddingConfigurationError:
        return {**usage, "availability": "unavailable", "limit_reason": None, "retry_after_seconds": None}
    return usage


def build_router(limit) -> APIRouter:
    router = APIRouter()
    router.get("/api/llm/providers")(limit("general")(get_llm_providers))
    router.get("/api/llm/freellm/usage")(limit("general")(get_freellm_usage))
    return router
