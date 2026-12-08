"""Scoped conversation writes and atomic generation commits."""

import hashlib
import json
import logging
import uuid
from datetime import datetime, timezone

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from app.domains.chat_answers import ChatAnswer
from llm_providers import FREELLM_MODEL, FREELLM_PROVIDER


logger = logging.getLogger(__name__)
DEFAULT_TITLE = "New Conversation"
HIDDEN_FIELDS = {"turn_receipts": 0, "deleted_at": 0}


def _digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _active(scope, chat_id=None):
    match = {**scope, "deleted_at": {"$exists": False}}
    if chat_id is not None:
        match["chat_id"] = chat_id
    return match


class ConversationService:
    def __init__(self, mongo, kbs, retrieval):
        self.mongo = mongo
        self.kbs = kbs
        self.retrieval = retrieval

    @property
    def records(self):
        return self.mongo.chats_collection

    async def list(self, scope, *, limit=None, offset=0):
        cursor = self.records.find(_active(scope), {**HIDDEN_FIELDS, "messages": 0})
        if limit is not None or offset:
            cursor = cursor.sort([("created_at", -1), ("chat_id", 1)]).skip(offset).limit(limit or 50)
        else:
            cursor = cursor.sort("created_at", -1)
        chats = await cursor.to_list(length=None)
        for chat in chats:
            chat["_id"] = str(chat["_id"])
            chat.setdefault("version", 0)
        return chats

    async def get(self, scope, chat_id):
        chat = await self.records.find_one(_active(scope, chat_id), {**HIDDEN_FIELDS, "_id": 0})
        if chat is None:
            raise HTTPException(404, "Chat not found")
        chat.setdefault("version", 0)
        return chat

    async def create(self, scope):
        new = self._new_chat(scope)
        await self._persist(scope, lambda: self.records.insert_one(new), new_id=new["chat_id"])
        return {"chat_id": new["chat_id"], "kb_id": scope["kb_id"], "title": DEFAULT_TITLE, "version": 0}

    async def rename(self, scope, chat_id, title):
        result = await self.records.update_one(_active(scope, chat_id), {"$set": {"title": title}, "$inc": {"version": 1}})
        if not result.matched_count:
            raise HTTPException(404, "Chat not found")

    async def delete(self, scope, chat_id):
        active = _active(scope, chat_id)
        removed = await self.records.delete_one({**active, "turn_receipts.key": {"$exists": False}})
        if removed.deleted_count:
            return
        # Keep only the scoped identity and key hashes so a replay cannot recreate a deleted chat.
        tombstone = await self.records.update_one(active, [{"$project": {
            "chat_id": 1, "user_id": 1, "kb_id": 1, "deleted_at": "$$NOW",
            "turn_receipts": {"$map": {"input": "$turn_receipts", "as": "receipt", "in": {"key": "$$receipt.key"}}},
        }}])
        if not tombstone.matched_count:
            raise HTTPException(404, "Chat not found")

    async def replay(self, scope, key, fingerprint):
        if key is None:
            return None
        saved = await self.records.find_one({**scope, "turn_receipts.key": key})
        if saved is None:
            return None
        if "deleted_at" in saved:
            raise HTTPException(409, "Idempotency key belongs to a deleted conversation.")
        receipt = next(receipt for receipt in saved["turn_receipts"] if receipt["key"] == key)
        if receipt["fingerprint"] != fingerprint:
            raise HTTPException(409, "Idempotency key was used for a different chat request.")
        answer = saved["messages"][receipt["assistant_index"]]
        return self._response(scope, saved["chat_id"], receipt["title"], receipt["version"], answer)

    async def generate(self, scope, *, chat_id, message, provider, model, expected_version, idempotency_key, check_providers):
        key = _digest(idempotency_key) if idempotency_key is not None else None
        fingerprint = _digest(json.dumps([chat_id, message, provider, model, expected_version], separators=(",", ":"))) if key else None
        replay = await self.replay(scope, key, fingerprint)
        if replay is not None:
            return replay

        existing = await self.get(scope, chat_id) if chat_id else self._new_chat(scope)
        version = existing["version"]
        if expected_version is not None and expected_version != version:
            raise HTTPException(409, "Conversation changed. Reload and retry with the current version.")
        check_providers()
        history = existing.get("messages", [])
        kwargs = {"provider_id": provider, "model_id": model, "structured": True}
        if history:
            kwargs["chat_history"] = history
        answer = await self.retrieval.generate_chat_response(message, scope["user_id"], scope["kb_id"], **kwargs)
        title = existing.get("title", DEFAULT_TITLE)
        if title == DEFAULT_TITLE and provider != FREELLM_PROVIDER:
            title = await self.retrieval.generate_auto_title(message) or DEFAULT_TITLE

        identifier = existing["chat_id"]
        next_version = version + 1
        timestamp = datetime.now(timezone.utc)
        turns = [
            {"role": role, "content": content, "timestamp": timestamp, "sequence": len(history) + offset,
             "id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"cyphr:chat:{identifier}:{next_version}:{role}"))}
            for offset, (role, content) in enumerate((
                ("user", message), ("assistant", answer.response if isinstance(answer, ChatAnswer) else answer),
            ))
        ]
        if isinstance(answer, ChatAnswer):
            turns[-1].update(answer.metadata())
        if provider == FREELLM_PROVIDER:
            turns[-1].update(provider=provider, model=FREELLM_MODEL)
        receipt = {"key": key, "fingerprint": fingerprint, "assistant_index": len(history) + 1,
                   "version": next_version, "title": title}
        try:
            if chat_id:
                match = _active(scope, chat_id)
                match.update({"$or": [{"version": 0}, {"version": {"$exists": False}}]} if version == 0 else {"version": version})
                push = {"messages": {"$each": turns}}
                if key is not None:
                    match["turn_receipts.key"] = {"$ne": key}
                    push["turn_receipts"] = receipt
                update = {"$inc": {"version": 1}, "$push": push}
                if title != existing.get("title", DEFAULT_TITLE):
                    update["$set"] = {"title": title}
                saved = await self._persist(scope, lambda: self.records.update_one(match, update))
                if not saved.matched_count:
                    replay = await self.replay(scope, key, fingerprint)
                    if replay is not None:
                        return replay
                    await self.get(scope, chat_id)  # Distinguish deleted from stale.
                    raise HTTPException(409, "Conversation changed. Reload and retry with the current version.")
            else:
                existing.update(title=title, version=next_version, messages=turns)
                if key is not None:
                    existing["turn_receipts"] = [receipt]
                await self._persist(scope, lambda: self.records.insert_one(existing), new_id=identifier)
        except DuplicateKeyError:
            replay = await self.replay(scope, key, fingerprint)
            if replay is not None:
                return replay
            raise
        return self._response(scope, identifier, title, next_version, turns[-1])

    @staticmethod
    def _new_chat(scope):
        return {**scope, "chat_id": str(uuid.uuid4()), "title": DEFAULT_TITLE,
                "created_at": datetime.now(timezone.utc), "version": 0, "messages": []}

    @staticmethod
    def _response(scope, chat_id, title, version, answer):
        return {"response": answer["content"], "chat_id": chat_id, "kb_id": scope["kb_id"], "title": title,
                "version": version, **{key: answer[key] for key in ("state", "citations", "error") if key in answer}}

    async def _persist(self, scope, write, *, new_id=None):
        user_id, kb_id = scope["user_id"], scope["kb_id"]
        lease = await self.kbs._acquire_kb_write_lease(user_id, kb_id)
        safe = True
        try:
            await self.kbs._assert_kb_active_for_write(user_id, kb_id)
            safe = False
            try:
                result = await write()
            except DuplicateKeyError:
                safe = True  # MongoDB rejected the atomic write.
                raise
            safe = True
            try:
                await self.kbs._assert_kb_active_for_write(user_id, kb_id)
            except HTTPException:
                if new_id is not None:
                    safe = False
                    try:
                        await self.records.delete_one({**scope, "chat_id": new_id})
                    except Exception:
                        logger.warning("Chat compensation has an uncertain outcome.")
                    else:
                        safe = True
                raise
            return result
        finally:
            if safe:
                await self.kbs._release_kb_write_lease(user_id, kb_id, lease)
