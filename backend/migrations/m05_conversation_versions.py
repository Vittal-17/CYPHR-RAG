"""Add a version to existing conversations without rewriting their history."""

import argparse
import asyncio
import json

from database import ensure_chat_turn_index, standalone_store


async def migrate_conversations(store, *, apply=False, writers_stopped=False, writes_drained=False):
    if apply and not (writers_stopped and writes_drained):
        raise ValueError("Applying M-05 requires stopped writers and drained database operations.")
    chats = store.chats_collection
    legacy = {"version": {"$exists": False}, "deleted_at": {"$exists": False}}
    unsupported = await chats.count_documents({
        "deleted_at": {"$exists": False},
        "$expr": {"$not": [{"$and": [
            {"$in": [{"$type": "$version"}, ["missing", "int", "long"]]},
            {"$gte": [{"$ifNull": ["$version", 0]}, 0]},
            {"$in": [{"$type": "$messages"}, ["missing", "array"]]},
        ]}]},
    })
    report = {"pending": await chats.count_documents(legacy), "unsupported": unsupported, "updated": 0}
    if apply and not unsupported:
        await ensure_chat_turn_index(chats)
        result = await chats.update_many(legacy, {"$set": {"version": 0}})
        report["updated"] = result.modified_count
        report["pending"] = await chats.count_documents(legacy)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    parser.add_argument("--writers-stopped", action="store_true")
    parser.add_argument("--writes-drained", action="store_true")
    args = parser.parse_args()

    async def run():
        store = standalone_store()
        try:
            report = await migrate_conversations(
                store, apply=args.apply, writers_stopped=args.writers_stopped, writes_drained=args.writes_drained,
            )
            print(json.dumps(report))
            return int(bool(report["unsupported"] or (args.apply and report["pending"])))
        finally:
            store.close()

    if args.apply and not (args.writers_stopped and args.writes_drained):
        parser.error("--apply requires --writers-stopped and --writes-drained")
    raise SystemExit(asyncio.run(run()))


if __name__ == "__main__":
    main()
