"""Knowledge bases API routes."""

import uuid
from app.api.schemas import CreateKBRequest, UpdateKBRequest
from app.core.context import get_runtime
from app.core.dependencies import get_current_user
from app.domains.knowledge_bases import _KB_INTERNAL_FIELDS
from database import ensure_default_kb
from datetime import datetime, timezone
from fastapi import APIRouter, Depends, HTTPException, Request
from pymongo.errors import DuplicateKeyError


async def list_knowledge_bases(request: Request, current_user: dict = Depends(get_current_user)):
    runtime = get_runtime(request)
    user_id = current_user["user_id"]
    await ensure_default_kb(user_id, kbs_col=runtime.mongo.knowledge_bases_collection)
    projection = {f: 0 for f in _KB_INTERNAL_FIELDS}
    cursor = runtime.mongo.knowledge_bases_collection.find(
        {"user_id": user_id, "status": {"$ne": "deleting"}},
        projection,
    ).sort([("is_default", -1), ("created_at", 1)])
    return await cursor.to_list(length=None)


async def create_knowledge_base(request: Request, body_req: CreateKBRequest, current_user: dict = Depends(get_current_user)):
    runtime = get_runtime(request)
    if runtime.settings.beta.enabled:
        raise HTTPException(403, "Approved beta knowledge bases are read-only.")
    user_id = current_user["user_id"]
    await ensure_default_kb(user_id, kbs_col=runtime.mongo.knowledge_bases_collection)
    clean_name = body_req.name
    name_canonical = clean_name.lower()
    existing = await runtime.mongo.knowledge_bases_collection.find_one(
        {"user_id": user_id, "$or": [{"name": clean_name}, {"name_canonical": name_canonical}]}
    )
    if existing:
        raise HTTPException(status_code=409, detail="Knowledge base with this name already exists")
    now = datetime.now(timezone.utc)
    kb_doc = {
        "kb_id": str(uuid.uuid4()),
        "user_id": user_id,
        "name": clean_name,
        "name_canonical": name_canonical,
        "is_default": False,
        "status": "active",
        "created_at": now,
        "updated_at": now,
    }
    try:
        await runtime.mongo.knowledge_bases_collection.insert_one(kb_doc)
    except DuplicateKeyError:
        raise HTTPException(status_code=409, detail="Knowledge base with this name already exists")
    return {
        "kb_id": kb_doc["kb_id"],
        "user_id": user_id,
        "name": kb_doc["name"],
        "is_default": False,
        "created_at": kb_doc["created_at"],
        "updated_at": kb_doc["updated_at"],
    }


async def get_knowledge_base(request: Request, kb_id: str, current_user: dict = Depends(get_current_user)):
    runtime = get_runtime(request)
    kb = await runtime.kbs.resolve_user_kb(current_user["user_id"], kb_id)
    return {k: v for k, v in kb.items() if k not in _KB_INTERNAL_FIELDS}


async def update_knowledge_base(request: Request, kb_id: str, body_req: UpdateKBRequest, current_user: dict = Depends(get_current_user)):
    runtime = get_runtime(request)
    if runtime.settings.beta.enabled:
        raise HTTPException(403, "Approved beta knowledge bases are read-only.")
    user_id = current_user["user_id"]
    kb = await runtime.kbs.resolve_user_kb(user_id, kb_id)
    if kb.get("is_default"):
        raise HTTPException(status_code=400, detail="Default knowledge base cannot be renamed")
    clean_name = body_req.name
    name_canonical = clean_name.lower()
    dup = await runtime.mongo.knowledge_bases_collection.find_one(
        {
            "user_id": user_id,
            "kb_id": {"$ne": kb["kb_id"]},
            "$or": [{"name": clean_name}, {"name_canonical": name_canonical}],
        }
    )
    if dup:
        raise HTTPException(status_code=409, detail="Knowledge base with this name already exists")
    try:
        res = await runtime.mongo.knowledge_bases_collection.update_one(
            {"kb_id": kb["kb_id"], "user_id": user_id, "status": {"$ne": "deleting"}},
            {"$set": {"name": clean_name, "name_canonical": name_canonical, "updated_at": datetime.now(timezone.utc)}},
        )
    except DuplicateKeyError:
        raise HTTPException(status_code=409, detail="Knowledge base with this name already exists")
    if res.matched_count == 0:
        cur = await runtime.mongo.knowledge_bases_collection.find_one({"kb_id": kb["kb_id"], "user_id": user_id})
        if cur and cur.get("status") == "deleting":
            raise HTTPException(status_code=409, detail="Knowledge base is being deleted")
        raise HTTPException(status_code=404, detail="Knowledge base not found")
    return {"kb_id": kb["kb_id"], "name": clean_name, "is_default": bool(kb.get("is_default"))}


async def delete_knowledge_base(request: Request, kb_id: str, current_user: dict = Depends(get_current_user)):
    runtime = get_runtime(request)
    if runtime.settings.beta.enabled:
        raise HTTPException(403, "Approved beta knowledge bases are read-only.")
    return await runtime.kbs.delete_knowledge_base(kb_id, current_user["user_id"])


def build_router(limit) -> APIRouter:
    router = APIRouter()
    router.get("/api/kbs")(limit("general")(list_knowledge_bases))
    router.post("/api/kbs")(limit("general")(create_knowledge_base))
    router.get("/api/kbs/{kb_id}")(limit("general")(get_knowledge_base))
    router.patch("/api/kbs/{kb_id}")(limit("general")(update_knowledge_base))
    router.delete("/api/kbs/{kb_id}")(limit("general")(delete_knowledge_base))
    return router
