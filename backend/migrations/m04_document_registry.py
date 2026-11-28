"""Add and verify document metadata without modifying chunks or citations."""

import argparse
import asyncio
import json
from collections import Counter

from app.domains.document_registry import DELETED, DELETING, FAILED, INGESTING, READY, DocumentRegistry, now
from database import DOCUMENT_REGISTRY_MIGRATION, ensure_document_registry_indexes, is_valid_id, standalone_store

PROVENANCE = ("embedding_provider", "embedding_model", "embedding_dimensions")


async def _chunk_groups(store):
    async for group in store.collection.aggregate([
        {"$group": {
            "_id": "$doc_id", "first_owner": {"$min": "$user_id"}, "last_owner": {"$max": "$user_id"},
            "first_kb": {"$min": "$kb_id"}, "last_kb": {"$max": "$kb_id"},
            "first_filename": {"$min": "$filename"}, "last_filename": {"$max": "$filename"},
            "chunk_count": {"$sum": 1}, "page_count": {"$max": "$page"},
            "first_index": {"$min": "$chunk_index"}, "last_index": {"$max": "$chunk_index"},
            "managed_count": {"$sum": {"$cond": [{"$eq": ["$registry_managed", True]}, 1, 0]}},
            "first_attempt": {"$min": "$ingestion_attempt"}, "last_attempt": {"$max": "$ingestion_attempt"},
            **{f"{field}_{edge}": {f"${edge}": f"${field}"} for field in PROVENANCE for edge in ("min", "max")},
        }},
    ], allowDiskUse=True):
        yield group


async def _scan(store, *, backfill=False):
    counts = Counter()
    registry = store.document_registry
    invalid = await store.collection.find_one({
        "$or": [{field: {"$not": {"$type": "string", "$regex": r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$"}}}
                for field in ("doc_id", "chunk_id", "user_id", "kb_id")]
        + [{"filename": {"$not": {"$type": "string", "$regex": r"\S"}}}],
    }, {"_id": 1})
    if invalid:
        counts["invalid_chunk_identity"] += 1
        return counts

    async for group in _chunk_groups(store):
        doc_id = group["_id"]
        scope = {"user_id": group["first_owner"], "kb_id": group["first_kb"]}
        if (
            group["first_owner"] != group["last_owner"] or group["first_kb"] != group["last_kb"]
            or group["first_filename"] != group["last_filename"]
            or not await store.knowledge_bases_collection.find_one(scope, {"_id": 1})
        ):
            counts["conflicting_chunk_ownership"] += 1
            continue
        record = await registry.find_one({"doc_id": doc_id})
        chunk_count = group["chunk_count"]
        managed_count = group["managed_count"]
        if record:
            if any(record.get(key) != value for key, value in scope.items()) or record.get("filename") != group["first_filename"]:
                counts["conflicting_registry_ownership"] += 1
            elif record.get("status") == READY:
                if (
                    record.get("chunk_count") != chunk_count
                    or (managed_count != (0 if record.get("legacy") else chunk_count))
                    or (not record.get("legacy") and (
                        group["first_index"] != 0 or group["last_index"] != chunk_count - 1
                        or not is_valid_id(record.get("published_attempt"))
                        or record["published_attempt"] != group["first_attempt"]
                        or record["published_attempt"] != group["last_attempt"]
                        or not isinstance(record.get("page_count"), int)
                        or not isinstance(group["page_count"], int)
                        or record["page_count"] < group["page_count"]
                        or any(record.get(field) != group[f"{field}_min"] or record.get(field) != group[f"{field}_max"]
                               for field in PROVENANCE)
                    ))
                ):
                    counts["inconsistent_ready_document"] += 1
            elif record.get("status") not in (INGESTING, DELETING):
                counts["chunks_for_inactive_document"] += 1
            continue
        if managed_count:
            counts["unregistered_managed_chunks"] += 1
            continue

        counts["legacy_to_backfill"] += 1
        if backfill:
            payload = {
                **scope, "doc_id": doc_id, "filename": group["first_filename"], "status": READY, "legacy": True,
                "page_count": group["page_count"], "chunk_count": chunk_count, "updated_at": now(),
                **{field: group[f"{field}_min"] if group[f"{field}_min"] == group[f"{field}_max"] else None
                   for field in PROVENANCE},
            }
            await registry.update_one({"doc_id": doc_id}, {"$setOnInsert": payload}, upsert=True)

    async for record in registry.find({}, {"_id": 0}):
        scope = {field: record.get(field) for field in ("user_id", "kb_id")}
        doc_id, status = record.get("doc_id"), record.get("status")
        if (
            not is_valid_id(doc_id) or not all(is_valid_id(value) for value in scope.values())
            or status not in (READY, INGESTING, FAILED, DELETING, DELETED)
            or not await store.knowledge_bases_collection.find_one(scope, {"_id": 1})
        ):
            counts["invalid_registry_record"] += 1
        elif status == READY and not await store.collection.find_one({**scope, "doc_id": doc_id}, {"_id": 1}):
            counts["ready_without_chunks"] += 1
        elif status in (INGESTING, DELETING):
            counts["recoverable_operations"] += 1
    return counts


async def migrate_document_registry(store, *, apply=False, writers_stopped=False, writes_drained=False):
    if apply and not (writers_stopped and writes_drained):
        raise ValueError("Registry backfill requires stopped writers and drained database operations.")
    counts = await _scan(store)
    blocking = set(counts) - {"legacy_to_backfill", "recoverable_operations"}
    if blocking or (apply and counts["recoverable_operations"]):
        return {"status": "blocked", "counts": dict(counts)}
    if not apply:
        return {"status": "dry_run", "counts": dict(counts)}
    await ensure_document_registry_indexes(store.document_registry)
    await _scan(store, backfill=True)
    remaining = await _scan(store)
    if remaining:
        return {"status": "blocked", "counts": dict(remaining)}
    await store.migration_state_collection.update_one(
        {"_id": DOCUMENT_REGISTRY_MIGRATION}, {"$set": {"status": "completed", "updated_at": now()}}, upsert=True,
    )
    return {"status": "ok", "counts": dict(counts)}


async def recover_ingestion(
    store, *, user_id, kb_id, doc_id, expected_attempt, expected_lease,
    writers_stopped=False, writes_drained=False,
):
    """Discard an interrupted, unpublished attempt while the original KB lease is held."""
    if not (writers_stopped and writes_drained):
        raise ValueError("Ingestion recovery requires stopped writers and drained database operations.")
    if not all(is_valid_id(value) for value in (user_id, kb_id, doc_id, expected_attempt, expected_lease)):
        raise ValueError("Recovery requires valid document, owner, attempt and lease identifiers.")
    scope = {"user_id": user_id, "kb_id": kb_id}
    identity = {**scope, "doc_id": doc_id}
    attempt = {**identity, "status": INGESTING, "attempt": expected_attempt, "lease_id": expected_lease}
    lease_field = f"active_write_leases.{expected_lease}"
    if not await store.document_registry.find_one(attempt) or not await store.knowledge_bases_collection.find_one(
        {**scope, lease_field: {"$exists": True}}, {"_id": 1},
    ):
        return {"status": "conflict_or_not_found"}
    # A second recovery runner can only sweep the same unpublished attempt.
    await store.collection.delete_many({**identity, "ingestion_attempt": expected_attempt})
    if await store.collection.count_documents(identity):
        return {"status": "blocked"}
    await DocumentRegistry(store).transition(scope, doc_id, expected_attempt, FAILED)
    result = await store.knowledge_bases_collection.update_one(
        {**scope, lease_field: {"$exists": True}}, {"$unset": {lease_field: ""}},
    )
    return {"status": "ok" if result.matched_count == 1 else "lease_conflict"}


async def _run(args):
    store = standalone_store()
    try:
        if args.recover:
            user_id, kb_id, doc_id, attempt, lease_id = args.recover
            return await recover_ingestion(
                store, user_id=user_id, kb_id=kb_id, doc_id=doc_id, expected_attempt=attempt, expected_lease=lease_id,
                writers_stopped=args.writers_stopped, writes_drained=args.writes_drained,
            )
        return await migrate_document_registry(
            store, apply=args.apply, writers_stopped=args.writers_stopped, writes_drained=args.writes_drained,
        )
    finally:
        store.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    operation = parser.add_mutually_exclusive_group()
    operation.add_argument("--dry-run", action="store_true", help="Report discrepancies and missing legacy registry rows (default)")
    operation.add_argument("--apply", action="store_true")
    operation.add_argument("--recover", nargs=5, metavar=("USER_ID", "KB_ID", "DOC_ID", "ATTEMPT", "LEASE_ID"))
    parser.add_argument("--writers-stopped", action="store_true")
    parser.add_argument("--writes-drained", action="store_true")
    args = parser.parse_args()
    if (args.apply or args.recover) and not (args.writers_stopped and args.writes_drained):
        parser.error("confirm both --writers-stopped and --writes-drained")
    result = asyncio.run(_run(args))
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] in ("ok", "dry_run") else 1


if __name__ == "__main__":
    raise SystemExit(main())
