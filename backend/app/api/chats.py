"""Chats API routes."""

import logging
from typing import Annotated

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Query, Request
from pymongo.errors import PyMongoError

from app.api.schemas import ChatRequest, NewChatRequest, TitleRequest
from app.core.context import get_runtime
from app.core.dependencies import get_current_user
from database import VALID_ID_PATTERN
from embeddings import EmbeddingConfigurationError, EmbeddingError
from llm_providers import FREELLM_PROVIDER
from provider_privacy import ProviderPolicyError, ProviderRequestError, ProviderSelectionError


logger = logging.getLogger(__name__)


async def chat_scope(runtime, user_id, kb_id):
    kb = await runtime.kbs.resolve_user_kb(user_id, kb_id)
    return {"user_id": user_id, "kb_id": kb["kb_id"]}


async def get_chats(
    request: Request, kb_id: str | None = None, current_user: dict = Depends(get_current_user),
    limit: Annotated[int | None, Query(ge=1, le=200)] = None,
    offset: Annotated[int, Query(ge=0, le=2**31 - 1)] = 0,
):
    runtime = get_runtime(request)
    scope = await chat_scope(runtime, current_user["user_id"], kb_id)
    return await runtime.conversations.list(scope, limit=limit, offset=offset)


async def create_new_chat(
    request: Request,
    kb_id: str | None = None,
    body_req: NewChatRequest | None = Body(default=None),
    current_user: dict = Depends(get_current_user),
):
    runtime = get_runtime(request)
    body_kb_id = body_req.kb_id if body_req is not None else None
    if kb_id is not None and body_kb_id is not None and kb_id.strip() != body_kb_id.strip():
        raise HTTPException(status_code=400, detail="Conflicting kb_id parameters")
    scope = await chat_scope(runtime, current_user["user_id"], body_kb_id if body_kb_id is not None else kb_id)
    return await runtime.conversations.create(scope)


async def get_chat(request: Request, chat_id: str, kb_id: str | None = None, current_user: dict = Depends(get_current_user)):
    runtime = get_runtime(request)
    scope = await chat_scope(runtime, current_user["user_id"], kb_id)
    return await runtime.conversations.get(scope, chat_id)


async def update_chat_title(
    request: Request,
    chat_id: str,
    req: TitleRequest,
    kb_id: str | None = None,
    current_user: dict = Depends(get_current_user),
):
    runtime = get_runtime(request)
    scope = await chat_scope(runtime, current_user["user_id"], kb_id)
    await runtime.conversations.rename(scope, chat_id, req.title)
    return {"message": "Title updated successfully"}


async def delete_chat(
    request: Request,
    chat_id: str,
    kb_id: str | None = None,
    current_user: dict = Depends(get_current_user),
):
    runtime = get_runtime(request)
    scope = await chat_scope(runtime, current_user["user_id"], kb_id)
    await runtime.conversations.delete(scope, chat_id)
    return {"message": "Chat successfully deleted"}


async def chat(
    request: Request,
    body_req: ChatRequest,
    current_user: dict = Depends(get_current_user),
    idempotency_key: Annotated[str | None, Header(pattern=VALID_ID_PATTERN)] = None,
):
    runtime = get_runtime(request)

    provider = body_req.provider
    if runtime.settings.beta.enabled and provider is None and body_req.model is None:
        provider = FREELLM_PROVIDER

    def check_providers():
        # Reject blocked choices before any provider sees the prompt, including utility calls.
        if runtime.settings.beta.enabled:
            runtime.llm.resolve_provider(provider, body_req.model, beta=True)
            runtime.beta.authorize(scope, body_req.message)
        else:
            runtime.llm.resolve_provider(provider, body_req.model)
        runtime.embeddings.resolve_embedding()

    try:
        scope = await chat_scope(runtime, current_user["user_id"], body_req.kb_id)
        return await runtime.conversations.generate(
            scope, chat_id=body_req.chat_id or None, message=body_req.message, provider=provider,
            model=body_req.model, expected_version=body_req.expected_version, idempotency_key=idempotency_key,
            check_providers=check_providers,
        )
    except HTTPException:
        raise
    except ProviderSelectionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    except (ProviderPolicyError, EmbeddingConfigurationError) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None
    except ProviderRequestError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None
    except EmbeddingError:
        raise HTTPException(status_code=502, detail="The embedding request failed. Please try again.") from None
    except PyMongoError:
        logger.error("Chat database operation failed.")
        raise HTTPException(status_code=500, detail="Failed to generate response. Please try again.") from None
    except Exception:
        logger.error("Chat generation failed.")
        raise HTTPException(status_code=500, detail="Failed to generate response. Please try again.") from None


def build_router(limit) -> APIRouter:
    router = APIRouter()
    router.get("/api/chats")(limit("general")(get_chats))
    router.post("/api/chats/new")(limit("general")(create_new_chat))
    router.get("/api/chats/{chat_id}")(limit("general")(get_chat))
    router.patch("/api/chats/{chat_id}/title")(limit("general")(update_chat_title))
    router.delete("/api/chats/{chat_id}")(limit("general")(delete_chat))
    router.post("/chat")(limit("chat")(chat))
    return router
