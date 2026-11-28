"""Knowledge-base ownership and deletion coordination."""

import asyncio
import logging
import time
import uuid
from database import MongoStore, ensure_default_kb, standalone_store
from datetime import datetime, timedelta, timezone
from fastapi import HTTPException
from pymongo import ReturnDocument


logger = logging.getLogger(__name__)


_KB_INTERNAL_FIELDS = frozenset(
    {
        "_id",
        "name_canonical",
        "delete_in_flight",
        "delete_token",
        "delete_lease_expires_at",
        "delete_started_at",
        "delete_error",
        "active_write_leases",
    }
)
KB_WRITE_LEASE_SECONDS = 60
KB_DELETE_LEASE_SECONDS = 30
KB_DELETE_DRAIN_TIMEOUT_SECONDS = 5.0


def _active_lease_count(kb_doc: dict | None) -> int:
    if not isinstance(kb_doc, dict):
        return 0
    leases = kb_doc.get("active_write_leases")
    if not isinstance(leases, dict):
        return 0
    return len(leases)

async def recover_stranded_kb_locks(
    *,
    user_id: str,
    kb_id: str,
    expected_delete_token: str | None = None,
    expected_lease_ids: list[str] | None = None,
    writers_stopped_confirmed: bool = False,
    db_writes_drained_confirmed: bool = False,
    kbs_col=None,
) -> dict:
    """
    Explicit offline recovery for stranded KB writer/deletion locks after a hard crash
    or cancelled/uncertain DB write. Never clears locks based on elapsed time; requires
    confirmed stopped writers, drained DB operations, and expected-owner CAS.
    Preserves 'deleting' tombstones.
    """
    if not writers_stopped_confirmed or not db_writes_drained_confirmed:
        raise ValueError(
            "Offline KB lock recovery requires writers_stopped_confirmed=True and db_writes_drained_confirmed=True."
        )
    if not expected_delete_token and not expected_lease_ids:
        raise ValueError("Expected-owner CAS target (expected_delete_token or expected_lease_ids) is required.")

    target = kbs_col if kbs_col is not None else standalone_store().knowledge_bases_collection
    cas_filter: dict = {"kb_id": kb_id, "user_id": user_id}
    update_ops: dict = {"$set": {"updated_at": datetime.now(timezone.utc)}}
    if expected_delete_token:
        cas_filter["delete_in_flight"] = True
        cas_filter["delete_token"] = expected_delete_token
        update_ops["$set"]["delete_in_flight"] = False
    if expected_lease_ids:
        unset_map = {}
        for lid in expected_lease_ids:
            cas_filter[f"active_write_leases.{lid}"] = {"$exists": True}
            unset_map[f"active_write_leases.{lid}"] = ""
        update_ops["$unset"] = unset_map

    res = await target.update_one(cas_filter, update_ops)
    if getattr(res, "matched_count", 0) != 1:
        return {"status": "conflict_or_not_found", "kb_id": kb_id, "recovered": False}
    return {"status": "ok", "kb_id": kb_id, "recovered": True}



class KnowledgeBaseService:
    """Coordinate KB ownership checks, leases and recoverable deletion."""

    def __init__(self, mongo: MongoStore):
        self.mongo = mongo

    async def resolve_user_kb(self, user_id: str, requested_kb_id: str | None = None, *, allow_deleting: bool = False) -> dict:
        """Resolve and strictly verify ownership of a user's requested KB (or Default KB when omitted)."""
        if not isinstance(user_id, str) or not user_id.strip():
            raise HTTPException(status_code=401, detail="Not authenticated")
        clean_uid = user_id.strip()
        if requested_kb_id is None:
            return await ensure_default_kb(clean_uid, kbs_col=self.mongo.knowledge_bases_collection)
        if not isinstance(requested_kb_id, str) or not requested_kb_id.strip():
            raise HTTPException(status_code=422, detail="Knowledge base identifier must not be empty.")
        clean_kb_id = requested_kb_id.strip()
        kb = await self.mongo.knowledge_bases_collection.find_one({"kb_id": clean_kb_id, "user_id": clean_uid})
        if not kb:
            raise HTTPException(status_code=404, detail="Knowledge base not found")
        if not allow_deleting and kb.get("status") == "deleting":
            raise HTTPException(status_code=409, detail="Knowledge base is being deleted")
        return kb

    async def _acquire_kb_write_lease(self, user_id: str, kb_id: str) -> str:
        """
        Atomically acquire a write lease on an active KB so concurrent deletion
        drains or blocks writes and never leaves orphaned documents or chats.
        """
        lease_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(seconds=KB_WRITE_LEASE_SECONDS)
        claimed = await self.mongo.knowledge_bases_collection.find_one_and_update(
            {"kb_id": kb_id, "user_id": user_id, "status": {"$ne": "deleting"}},
            {"$set": {f"active_write_leases.{lease_id}": expires_at}},
            return_document=ReturnDocument.AFTER,
        )
        if not claimed:
            existing = await self.mongo.knowledge_bases_collection.find_one({"kb_id": kb_id, "user_id": user_id})
            if existing and existing.get("status") == "deleting":
                raise HTTPException(status_code=409, detail="Knowledge base is being deleted")
            raise HTTPException(status_code=404, detail="Knowledge base not found")
        return lease_id

    async def _release_kb_write_lease(self, user_id: str, kb_id: str, lease_id: str | None) -> None:
        if not lease_id:
            return
        try:
            await self.mongo.knowledge_bases_collection.update_one(
                {"kb_id": kb_id, "user_id": user_id},
                {"$unset": {f"active_write_leases.{lease_id}": ""}},
            )
        except Exception:
            logger.warning("Failed to clear KB write lease cleanly.")

    async def _assert_kb_active_for_write(self, user_id: str, kb_id: str) -> None:
        kb = await self.mongo.knowledge_bases_collection.find_one({"kb_id": kb_id, "user_id": user_id})
        if not kb:
            raise HTTPException(status_code=404, detail="Knowledge base not found")
        if kb.get("status") == "deleting":
            raise HTTPException(status_code=409, detail="Knowledge base is being deleted")

    async def delete_knowledge_base(self, kb_id: str, user_id: str):
        kb = await self.resolve_user_kb(user_id, kb_id, allow_deleting=True)
        if kb.get("is_default"):
            raise HTTPException(status_code=400, detail="Default knowledge base cannot be deleted")

        target_kb_id = kb["kb_id"]
        now = datetime.now(timezone.utc)
        delete_token = str(uuid.uuid4())
        lease_expires_at = now + timedelta(seconds=KB_DELETE_LEASE_SECONDS)

        claimed = await self.mongo.knowledge_bases_collection.find_one_and_update(
            {
                "kb_id": target_kb_id,
                "user_id": user_id,
                "is_default": {"$ne": True},
                "$or": [
                    {"status": {"$ne": "deleting"}},
                    {"delete_in_flight": {"$ne": True}},
                ],
            },
            {
                "$set": {
                    "status": "deleting",
                    "delete_in_flight": True,
                    "delete_token": delete_token,
                    "delete_lease_expires_at": lease_expires_at,
                    "delete_started_at": kb.get("delete_started_at") or now,
                    "updated_at": now,
                },
                "$unset": {"delete_error": ""},
            },
            return_document=ReturnDocument.AFTER,
        )
        if not claimed:
            current_kb = await self.mongo.knowledge_bases_collection.find_one({"kb_id": target_kb_id, "user_id": user_id})
            if not current_kb:
                raise HTTPException(status_code=404, detail="Knowledge base not found")
            if current_kb.get("is_default"):
                raise HTTPException(status_code=400, detail="Default knowledge base cannot be deleted")
            raise HTTPException(status_code=409, detail="Knowledge base deletion already in progress")

        deadline = time.monotonic() + KB_DELETE_DRAIN_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            snapshot = await self.mongo.knowledge_bases_collection.find_one({"kb_id": target_kb_id, "user_id": user_id})
            if not snapshot:
                raise HTTPException(status_code=404, detail="Knowledge base not found")
            if _active_lease_count(snapshot) == 0:
                break
            await asyncio.sleep(0.02)
        else:
            snapshot = await self.mongo.knowledge_bases_collection.find_one({"kb_id": target_kb_id, "user_id": user_id})
            if snapshot and _active_lease_count(snapshot) > 0:
                await self.mongo.knowledge_bases_collection.update_one(
                    {"kb_id": target_kb_id, "user_id": user_id, "delete_token": delete_token},
                    {
                        "$set": {
                            "delete_in_flight": False,
                            "delete_error": "Timed out waiting for in-flight KB writers to drain",
                            "updated_at": datetime.now(timezone.utc),
                        }
                    },
                )
                raise HTTPException(
                    status_code=409,
                    detail="Knowledge base has active operations in progress; retry DELETE to complete cleanup.",
                )

        try:
            await self.mongo.collection.delete_many({"user_id": user_id, "kb_id": target_kb_id})
            await self.mongo.chats_collection.delete_many({"user_id": user_id, "kb_id": target_kb_id})

            rem_docs = await self.mongo.collection.count_documents({"user_id": user_id, "kb_id": target_kb_id})
            if rem_docs > 0:
                await self.mongo.collection.delete_many({"user_id": user_id, "kb_id": target_kb_id})
                rem_docs = await self.mongo.collection.count_documents({"user_id": user_id, "kb_id": target_kb_id})
                if rem_docs > 0:
                    raise RuntimeError(f"Residual documents ({rem_docs}) remain after KB delete sweep")

            rem_chats = await self.mongo.chats_collection.count_documents({"user_id": user_id, "kb_id": target_kb_id})
            if rem_chats > 0:
                await self.mongo.chats_collection.delete_many({"user_id": user_id, "kb_id": target_kb_id})
                rem_chats = await self.mongo.chats_collection.count_documents({"user_id": user_id, "kb_id": target_kb_id})
                if rem_chats > 0:
                    raise RuntimeError(f"Residual chats ({rem_chats}) remain after KB delete sweep")

            scope = {"user_id": user_id, "kb_id": target_kb_id}
            await self.mongo.document_registry.delete_many(scope)
            if await self.mongo.document_registry.count_documents(scope):
                raise RuntimeError("Registry entries remain after KB delete sweep")

            del_filter = {"kb_id": target_kb_id, "user_id": user_id, "status": "deleting", "delete_token": delete_token}
            res = await self.mongo.knowledge_bases_collection.delete_one(del_filter)
            if res.deleted_count == 0:
                raise RuntimeError("Knowledge base tombstone missing or deletion token superseded")
            return {"message": "Knowledge base deleted successfully", "kb_id": target_kb_id}
        except HTTPException:
            raise
        except Exception:
            logger.error("Partial failure deleting KB %s; preserving tombstone for recovery.", target_kb_id)
            try:
                await self.mongo.knowledge_bases_collection.update_one(
                    {"kb_id": target_kb_id, "user_id": user_id, "delete_token": delete_token},
                    {
                        "$set": {
                            "delete_in_flight": False,
                            "delete_error": "Partial KB deletion failed; retry DELETE to complete cleanup",
                            "updated_at": datetime.now(timezone.utc),
                        }
                    },
                )
            except Exception:
                logger.warning("Unable to clear delete_in_flight flag after partial KB deletion failure.")
            raise HTTPException(
                status_code=500,
                detail="Knowledge base deletion partially failed and remains recoverable. Retry DELETE to complete cleanup.",
            ) from None
