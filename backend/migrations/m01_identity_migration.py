"""Idempotent M-01 identity migration with dry-run, collision detection, and ownership preservation."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
from collections import defaultdict
from typing import Any

from database import chats_collection, collection as documents_collection, ensure_m01_indexes, users_collection

logger = logging.getLogger(__name__)


def canonicalize_email(email: str | None) -> str:
    """Return canonical lowercase trimmed email string."""
    if not isinstance(email, str):
        return ""
    return email.strip().lower()


async def run_m01_identity_migration(
    *,
    users_col: Any = None,
    docs_col: Any = None,
    chats_col: Any = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """
    Scan users for non-canonical emails and identity collisions.

    - Never merges ambiguous/colliding accounts.
    - Never infers legacy email_verified=True.
    - Preserves ownership in documents and chats when canonicalizing email casing.
    - Creates unique indexes when dry_run=False and no collisions exist.
    """
    u_col = users_col if users_col is not None else users_collection
    d_col = docs_col if docs_col is not None else documents_collection
    c_col = chats_col if chats_col is not None else chats_collection

    users = await u_col.find({}).to_list(length=None)

    email_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    provider_groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)

    for user in users:
        canon = canonicalize_email(user.get("email"))
        if canon:
            email_groups[canon].append(user)

        seen_for_user: set[tuple[str, str]] = set()
        oauth_map = user.get("oauth_providers")
        if isinstance(oauth_map, dict):
            for prov, pid in oauth_map.items():
                if isinstance(pid, str) and pid.strip():
                    seen_for_user.add((prov, pid.strip()))
        if user.get("auth_provider") in ("google", "github") and user.get("provider_id"):
            seen_for_user.add((user["auth_provider"], str(user["provider_id"]).strip()))
        for pair in seen_for_user:
            provider_groups[pair].append(user)

    email_collisions = [
        {"count": len(group), "user_ids": [str(u.get("_id")) for u in group]}
        for _, group in email_groups.items()
        if len(group) > 1
    ]
    provider_collisions = [
        {"provider": prov, "count": len(group), "user_ids": [str(u.get("_id")) for u in group]}
        for (prov, _), group in provider_groups.items()
        if len(group) > 1
    ]
    ambiguous_mixed_auth = [
        {"user_id": str(u.get("_id"))}
        for u in users
        if u.get("hashed_password")
        and (u.get("auth_provider") in ("google", "github") or isinstance(u.get("oauth_providers"), dict))
        and u.get("ownership_verified") is not True
    ]

    report: dict[str, Any] = {
        "dry_run": dry_run,
        "total_users": len(users),
        "email_collisions": email_collisions,
        "provider_collisions": provider_collisions,
        "ambiguous_mixed_auth": ambiguous_mixed_auth,
        "planned_email_updates": 0,
        "planned_provider_backfills": 0,
        "orphan_ownership_candidates": 0,
        "updated_users": 0,
        "updated_documents": 0,
        "updated_chats": 0,
        "indexes": None,
        "status": "ok",
    }

    if email_collisions or provider_collisions:
        report["status"] = "blocked_collisions"
        logger.error(
            "M-01 migration blocked: %d email collision(s), %d provider collision(s)",
            len(email_collisions),
            len(provider_collisions),
        )
        return report

    email_updates: list[tuple[Any, str, str]] = []
    provider_backfills: list[tuple[Any, str, str]] = []
    canonical_user_emails = set(email_groups.keys())

    for user in users:
        raw_email = user.get("email")
        canon = canonicalize_email(raw_email)
        if isinstance(raw_email, str) and canon and raw_email != canon:
            email_updates.append((user["_id"], raw_email, canon))

        auth_prov = user.get("auth_provider")
        prov_id = user.get("provider_id")
        oauth_map = user.get("oauth_providers")
        if (
            auth_prov in ("google", "github")
            and isinstance(prov_id, str)
            and prov_id.strip()
            and (not isinstance(oauth_map, dict) or auth_prov not in oauth_map)
        ):
            provider_backfills.append((user["_id"], auth_prov, prov_id.strip()))

    # Detect non-canonical ownership references without inferring or transferring ownership
    migrating_old_emails = {old for _, old, _ in email_updates}
    orphan_count = 0
    for col in (d_col, c_col):
        if hasattr(col, "find"):
            for item in await col.find({}).to_list(length=None):
                raw_ue = item.get("user_email")
                canon_ue = canonicalize_email(raw_ue)
                if isinstance(raw_ue, str) and canon_ue and raw_ue != canon_ue and raw_ue not in migrating_old_emails:
                    orphan_count += 1

    # Detect destination ownership collisions before any writes:
    # Block if a migrating user's canonical destination email already owns records without migration provenance.
    destination_collisions = 0
    dest_map = {canon: old_email for _, old_email, canon in email_updates}
    if dest_map:
        for col in (d_col, c_col):
            if hasattr(col, "find"):
                for item in await col.find({"user_email": {"$in": list(dest_map.keys())}}).to_list(length=None):
                    ue = item.get("user_email")
                    if ue in dest_map and item.get("m01_migrated_from") != dest_map[ue]:
                        destination_collisions += 1

    report["destination_ownership_collisions"] = destination_collisions
    if destination_collisions:
        report["status"] = "blocked_collisions"
        logger.error(
            "M-01 migration blocked: %d destination ownership collision(s) without migration provenance",
            destination_collisions,
        )
        return report
    report["planned_email_updates"] = len(email_updates)
    report["planned_provider_backfills"] = len(provider_backfills)
    report["orphan_ownership_candidates"] = orphan_count

    if dry_run:
        return report

    # Strict ordering: preserve exact known ownership in documents and chats BEFORE updating users.email
    for uid, old_email, canon in email_updates:
        doc_res = await d_col.update_many(
            {"user_email": old_email},
            {"$set": {"user_email": canon, "m01_migrated_from": old_email}},
        )
        chat_res = await c_col.update_many(
            {"user_email": old_email},
            {"$set": {"user_email": canon, "m01_migrated_from": old_email}},
        )
        report["updated_documents"] += getattr(doc_res, "modified_count", 0)
        report["updated_chats"] += getattr(chat_res, "modified_count", 0)
        await u_col.update_one({"_id": uid}, {"$set": {"email": canon}})
        report["updated_users"] += 1

    for uid, prov, pid in provider_backfills:
        await u_col.update_one({"_id": uid}, {"$set": {f"oauth_providers.{prov}": pid}})
        report["updated_users"] += 1

    # Finally enforce mandatory unique indexes after all canonicalization & ownership updates succeed
    report["indexes"] = await ensure_m01_indexes(u_col)
    return report


def _main() -> int:
    parser = argparse.ArgumentParser(description="M-01 idempotent identity migration (offline, writes suspended)")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--dry-run", action="store_true", help="Inspect collisions and planned updates without mutating DB (default)")
    group.add_argument("--apply", action="store_true", help="Apply migration changes and enforce unique indexes")
    args = parser.parse_args()
    result = asyncio.run(run_m01_identity_migration(dry_run=not args.apply))
    print(json.dumps(result, indent=2, default=str))
    return 1 if result["status"] == "blocked_collisions" else 0


if __name__ == "__main__":
    raise SystemExit(_main())
