"""Chats API routes."""

import logging
import uuid
from app.api.schemas import ChatRequest, NewChatRequest, TitleRequest
from app.core.context import get_runtime
from app.core.dependencies import get_current_user
from datetime import datetime, timezone
from embeddings import EmbeddingConfigurationError, EmbeddingError
from fastapi import APIRouter, Body, Depends, HTTPException, Request
from provider_privacy import ProviderPolicyError, ProviderRequestError, ProviderSelectionError
from pymongo.errors import PyMongoError


logger = logging.getLogger(__name__)


async def get_chats(request: Request, kb_id: str | None = None, current_user: dict = Depends(get_current_user)):
    runtime = get_runtime(request)
    user_id = current_user["user_id"]
    kb = await runtime.kbs.resolve_user_kb(user_id, kb_id)
    cursor = runtime.mongo.chats_collection.find(
        {"user_id": user_id, "kb_id": kb["kb_id"]},
        {"messages": 0},
    ).sort("created_at", -1)
    chats = await cursor.to_list(length=None)
    for chat in chats:
        chat["_id"] = str(chat["_id"])
    return chats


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
    requested_kb_id = body_kb_id if body_kb_id is not None else kb_id

    user_id = current_user["user_id"]
    kb = await runtime.kbs.resolve_user_kb(user_id, requested_kb_id)
    target_kb_id = kb["kb_id"]
    lease_id = await runtime.kbs._acquire_kb_write_lease(user_id, target_kb_id)
    safe_to_release = False
    compensation_failed = False
    try:
        await runtime.kbs._assert_kb_active_for_write(user_id, target_kb_id)
        chat_id = str(uuid.uuid4())
        chat_doc = {
            "chat_id": chat_id,
            "user_id": user_id,
            "kb_id": target_kb_id,
            "title": "New Conversation",
            "created_at": datetime.now(timezone.utc),
            "messages": []
        }
        await runtime.mongo.chats_collection.insert_one(chat_doc)
        try:
            await runtime.kbs._assert_kb_active_for_write(user_id, target_kb_id)
        except HTTPException:
            await runtime.mongo.chats_collection.delete_one({"chat_id": chat_id, "user_id": user_id, "kb_id": target_kb_id})
            safe_to_release = True
            raise
        safe_to_release = True
        return {"chat_id": chat_id, "kb_id": target_kb_id, "title": chat_doc["title"]}
    except HTTPException:
        if not compensation_failed:
            safe_to_release = True
        raise
    finally:
        if safe_to_release:
            await runtime.kbs._release_kb_write_lease(user_id, target_kb_id, lease_id)


async def get_chat(request: Request, chat_id: str, kb_id: str | None = None, current_user: dict = Depends(get_current_user)):
    runtime = get_runtime(request)
    user_id = current_user["user_id"]
    kb = await runtime.kbs.resolve_user_kb(user_id, kb_id)
    chat = await runtime.mongo.chats_collection.find_one(
        {"chat_id": chat_id, "user_id": user_id, "kb_id": kb["kb_id"]},
        {"_id": 0},
    )
    if not chat:
        raise HTTPException(status_code=404, detail="Chat not found")
    return chat


async def update_chat_title(
    request: Request,
    chat_id: str,
    req: TitleRequest,
    kb_id: str | None = None,
    current_user: dict = Depends(get_current_user),
):
    runtime = get_runtime(request)
    user_id = current_user["user_id"]
    kb = await runtime.kbs.resolve_user_kb(user_id, kb_id)
    result = await runtime.mongo.chats_collection.update_one(
        {"chat_id": chat_id, "user_id": user_id, "kb_id": kb["kb_id"]},
        {"$set": {"title": req.title}}
    )
    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail="Chat not found")
    return {"message": "Title updated successfully"}


async def delete_chat(
    request: Request,
    chat_id: str,
    kb_id: str | None = None,
    current_user: dict = Depends(get_current_user),
):
    runtime = get_runtime(request)
    user_id = current_user["user_id"]
    kb = await runtime.kbs.resolve_user_kb(user_id, kb_id)
    result = await runtime.mongo.chats_collection.delete_one(
        {"chat_id": chat_id, "user_id": user_id, "kb_id": kb["kb_id"]}
    )
    if result.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Chat not found")
    return {"message": "Chat successfully deleted"}


async def chat(request: Request, body_req: ChatRequest, current_user: dict = Depends(get_current_user)):
    runtime = get_runtime(request)
    request = body_req
    lease_id = None
    kb_id = ""
    user_id = ""
    safe_to_release = False
    compensation_failed = False
    try:
        user_id = current_user["user_id"]
        kb = await runtime.kbs.resolve_user_kb(user_id, request.kb_id)
        kb_id = kb["kb_id"]

        chat_id = request.chat_id
        is_new_chat = not chat_id
        chat_exists = None
        if not is_new_chat:
            chat_exists = await runtime.mongo.chats_collection.find_one({"chat_id": chat_id, "user_id": user_id, "kb_id": kb_id})
            if not chat_exists:
                raise HTTPException(status_code=404, detail="Chat not found")

        # Reject blocked chat choices before any provider sees the prompt, including utility calls.
        runtime.llm.resolve_provider(request.provider, request.model)
        runtime.embeddings.resolve_embedding()

        lease_id = await runtime.kbs._acquire_kb_write_lease(user_id, kb_id)

        if is_new_chat:
            await runtime.kbs._assert_kb_active_for_write(user_id, kb_id)
            chat_id = str(uuid.uuid4())
            chat_doc = {
                "chat_id": chat_id,
                "user_id": user_id,
                "kb_id": kb_id,
                "title": "New Conversation",
                "created_at": datetime.now(timezone.utc),
                "messages": []
            }
            await runtime.mongo.chats_collection.insert_one(chat_doc)
            try:
                await runtime.kbs._assert_kb_active_for_write(user_id, kb_id)
            except HTTPException:
                try:
                    await runtime.mongo.chats_collection.delete_one({"chat_id": chat_id, "user_id": user_id, "kb_id": kb_id})
                except Exception:
                    compensation_failed = True
                    logger.warning("Failed to compensate chat %s after concurrent KB deletion.", chat_id)
                raise

        chat_kwargs = {"provider_id": request.provider, "model_id": request.model}
        if chat_exists and chat_exists.get("messages"):
            chat_kwargs["chat_history"] = chat_exists["messages"]
        answer = await runtime.retrieval.generate_chat_response(request.message, user_id, kb_id, **chat_kwargs)

        compensation_failed = False
        try:
            await runtime.kbs._assert_kb_active_for_write(user_id, kb_id)
        except HTTPException:
            if is_new_chat:
                try:
                    await runtime.mongo.chats_collection.delete_one({"chat_id": chat_id, "user_id": user_id, "kb_id": kb_id})
                except Exception:
                    compensation_failed = True
                    logger.warning("Failed to compensate chat %s after concurrent KB deletion.", chat_id)
            raise

        # Auto-title logic
        chat_title = "New Conversation"
        if not is_new_chat:
            chat_title = chat_exists.get("title", "New Conversation")

        generated_title = None
        if chat_title == "New Conversation":
            new_title = await runtime.retrieval.generate_auto_title(request.message)
            if new_title and new_title != "New Conversation":
                await runtime.mongo.chats_collection.update_one(
                    {"chat_id": chat_id, "user_id": user_id, "kb_id": kb_id},
                    {"$set": {"title": new_title}}
                )
                generated_title = new_title

        # Update chat thread
        user_msg = {"role": "user", "content": request.message, "timestamp": datetime.now(timezone.utc)}
        assistant_msg = {"role": "assistant", "content": answer, "timestamp": datetime.now(timezone.utc)}

        await runtime.mongo.chats_collection.update_one(
            {"chat_id": chat_id, "user_id": user_id, "kb_id": kb_id},
            {"$push": {"messages": {"$each": [user_msg, assistant_msg]}}}
        )

        compensation_failed = False
        try:
            await runtime.kbs._assert_kb_active_for_write(user_id, kb_id)
        except HTTPException:
            if is_new_chat:
                try:
                    await runtime.mongo.chats_collection.delete_one({"chat_id": chat_id, "user_id": user_id, "kb_id": kb_id})
                except Exception:
                    compensation_failed = True
                    logger.warning("Failed to compensate chat %s after concurrent KB deletion.", chat_id)
            raise

        response_payload = {"response": answer, "chat_id": chat_id, "kb_id": kb_id}
        if generated_title:
            response_payload["title"] = generated_title
        elif not is_new_chat:
            response_payload["title"] = chat_title
        else:
            # If it's a new chat, but title generation failed, provide the default.
            response_payload["title"] = "New Conversation"

        safe_to_release = True
        return response_payload
    except HTTPException:
        if not compensation_failed:
            safe_to_release = True
        raise
    except ProviderSelectionError as exc:
        safe_to_release = True
        raise HTTPException(status_code=400, detail=str(exc)) from None
    except (ProviderPolicyError, EmbeddingConfigurationError) as exc:
        safe_to_release = True
        raise HTTPException(status_code=503, detail=str(exc)) from None
    except ProviderRequestError as exc:
        safe_to_release = True
        raise HTTPException(status_code=502, detail=str(exc)) from None
    except EmbeddingError:
        safe_to_release = True
        raise HTTPException(status_code=502, detail="The embedding request failed. Please try again.") from None
    except PyMongoError:
        logger.error("Chat DB operation failed with uncertain outcome.")
        raise HTTPException(status_code=500, detail="Failed to generate response. Please try again.") from None
    except Exception:
        safe_to_release = True
        logger.error("Chat generation failed.")
        raise HTTPException(status_code=500, detail="Failed to generate response. Please try again.") from None
    finally:
        if lease_id and safe_to_release:
            await runtime.kbs._release_kb_write_lease(user_id, kb_id, lease_id)


def build_router(limit) -> APIRouter:
    router = APIRouter()
    router.get("/api/chats")(limit("general")(get_chats))
    router.post("/api/chats/new")(limit("general")(create_new_chat))
    router.get("/api/chats/{chat_id}")(limit("general")(get_chat))
    router.patch("/api/chats/{chat_id}/title")(limit("general")(update_chat_title))
    router.delete("/api/chats/{chat_id}")(limit("general")(delete_chat))
    router.post("/chat")(limit("chat")(chat))
    return router
