"""Durable document ownership and visibility over the existing chunk store."""

import uuid
from datetime import datetime, timezone

from fastapi import HTTPException
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from database import MongoStore


INGESTING = "INGESTING"
READY = "READY"
FAILED = "FAILED"
DELETING = "DELETING"
DELETED = "DELETED"


def now():
    return datetime.now(timezone.utc)


class DocumentStorageError(RuntimeError):
    """An operation may have changed persistent state despite failing locally."""


class DocumentRegistry:
    def __init__(self, mongo: MongoStore):
        self.mongo = mongo

    @property
    def records(self):
        return self.mongo.document_registry

    async def claim(self, scope, sha256, filename, doc_id, token, lease_id):
        key = {**scope, "sha256": sha256}
        claim = {"status": INGESTING, "attempt": token, "lease_id": lease_id, "updated_at": now()}
        if doc_id and await self.mongo.collection.find_one({"doc_id": doc_id, "registry_managed": {"$ne": True}}, {"_id": 1}):
            raise HTTPException(409, "Document identifier already exists.")
        record = {**key, **claim, "doc_id": doc_id or str(uuid.uuid4()), "filename": filename, "created_at": now()}
        try:
            await self.records.insert_one(record)
            return record, True
        except DuplicateKeyError:
            existing = await self.records.find_one(key)
            if not existing or (doc_id is not None and existing["doc_id"] != doc_id):
                raise HTTPException(409, "Document identifier already exists.") from None
            if existing["status"] == READY:
                return existing, False
            if existing["status"] == FAILED:
                claimed = await self.records.find_one_and_update(
                    {**key, "doc_id": existing["doc_id"], "status": FAILED},
                    {"$set": claim}, return_document=ReturnDocument.AFTER,
                )
                if claimed:
                    return claimed, True
            raise HTTPException(409, "A matching document is being processed or deleted.") from None

    def visibility_stages(self, scope):
        # Atlas results may lag MongoDB. Check publication again after vector selection.
        published = [
            {"registry_managed": {"$ne": True}, "_registry.legacy": True, "_registry.status": READY},
            {"registry_managed": True, "_registry.status": READY,
             "ingestion_attempt": {"$type": "string"},
             "$expr": {"$in": [{"$ifNull": ["$ingestion_attempt", ""]}, "$_registry.published_attempt"]}},
        ]
        if not self.mongo.registry_cutover:
            published.append({"_registry": [], "registry_managed": {"$ne": True}})
        return [
            {"$lookup": {
                "from": self.records.name,
                "localField": "doc_id",
                "foreignField": "doc_id",
                "pipeline": [{"$match": scope}, {"$project": {"status": 1, "legacy": 1, "published_attempt": 1}}],
                "as": "_registry",
            }},
            {"$match": {"$or": published}},
        ]

    async def list_ready(self, scope, *, limit=None, offset=0):
        # Unmarked pre-cutover chunks represent already published legacy documents.
        pipeline = [
            {"$match": {**scope, "registry_managed": {"$ne": True}}},
            {"$group": {
                "_id": "$doc_id", "doc_id": {"$first": "$doc_id"}, "filename": {"$first": "$filename"},
                "kb_id": {"$first": "$kb_id"}, "page_count": {"$max": "$page"},
            }},
            *self.visibility_stages(scope),
            {"$set": {"status": READY}},
            {"$project": {"_id": 0, "_registry": 0}},
        ]
        ready = {**scope, "status": READY}
        fields = {"_id": 0, "doc_id": 1, "filename": 1, "kb_id": 1, "status": 1, "page_count": 1}
        if limit is not None or offset:
            size = limit or 50
            sort = {"filename": 1, "doc_id": 1}
            if self.mongo.registry_cutover:
                return await self.records.find(ready, fields).sort(list(sort.items())).skip(offset).limit(size).to_list(size)
            # READY records are returned directly. Union only legacy IDs without a registry record.
            unregistered = {"_registry": [], "doc_id": {"$nin": [None, ""]}, "filename": {"$nin": [None, ""]}}
            return await self.records.aggregate([
                {"$match": ready}, {"$project": fields},
                {"$unionWith": {"coll": self.mongo.collection.name, "pipeline": [
                    *pipeline[:-1], {"$match": unregistered},
                    pipeline[-1],
                ]}},
                {"$sort": sort}, {"$skip": offset}, {"$limit": size},
            ]).to_list(size)

        documents = {} if self.mongo.registry_cutover else {
            doc["doc_id"]: doc async for doc in self.mongo.collection.aggregate(pipeline)
            if doc.get("doc_id") and doc.get("filename")
        }
        async for record in self.records.find(ready, fields):
            documents[record["doc_id"]] = record
        return sorted(documents.values(), key=lambda doc: (doc["filename"], doc["doc_id"]))

    async def transition(self, scope, doc_id, token, status, *, metadata=None):
        result = await self.records.update_one(
            {**scope, "doc_id": doc_id, "attempt": token, "status": INGESTING},
            {"$set": {"status": status, "updated_at": now(), **(metadata or {})},
             "$unset": {"attempt": "", "lease_id": ""}},
        )
        if result.matched_count != 1:
            raise DocumentStorageError("Document state changed unexpectedly.")

    async def delete(self, scope, ref):
        record = await self.records.find_one({**scope, "doc_id": ref})
        if not record:
            legacy = await self.mongo.collection.find_one(
                {**scope, "doc_id": ref, "registry_managed": {"$ne": True}}, {"filename": 1, "doc_id": 1},
            )
            if legacy:
                record = await self._legacy_tombstone(scope, legacy)
        if not record:
            # Compatibility for clients sending a filename. Ambiguous names must use doc_id.
            matches = await self.records.find(
                {**scope, "filename": ref, "status": {"$in": [INGESTING, READY, DELETING]}},
            ).to_list(length=2)
            legacy_ids = await self.mongo.collection.distinct(
                "doc_id", {**scope, "filename": ref, "registry_managed": {"$ne": True}},
            )
            if len({row["doc_id"] for row in matches} | set(legacy_ids)) > 1:
                raise HTTPException(409, "Multiple documents have this filename. Use a document identifier.")
            if matches:
                record = matches[0]
            elif legacy_ids:
                record = await self._legacy_tombstone(scope, {"doc_id": legacy_ids[0], "filename": ref})
        if not record or record["status"] == DELETED:
            raise HTTPException(404, "Document not found")

        identity = {**scope, "doc_id": record["doc_id"]}
        claimed = await self.records.update_one(
            {**identity, "status": {"$in": [READY, FAILED, DELETING]}},
            {"$set": {"status": DELETING, "updated_at": now()}},
        )
        if claimed.matched_count != 1:
            raise HTTPException(409, "Document has an active ingestion or deletion.")
        await self.mongo.collection.delete_many(identity)
        if await self.mongo.collection.count_documents(identity):
            raise DocumentStorageError("Document deletion left chunks behind.")
        await self.records.update_one(
            {**identity, "status": DELETING},
            {"$set": {"status": DELETED, "updated_at": now()}, "$unset": {"sha256": ""}},
        )

    async def _legacy_tombstone(self, scope, legacy):
        record = {**scope, "doc_id": legacy["doc_id"], "filename": legacy["filename"], "status": DELETING,
                  "legacy": True, "updated_at": now()}
        try:
            await self.records.insert_one(record)
            return record
        except DuplicateKeyError:
            current = await self.records.find_one({**scope, "doc_id": legacy["doc_id"]})
            if current:
                return current
            raise HTTPException(409, "Document state changed. Retry deletion.") from None
