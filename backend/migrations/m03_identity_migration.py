"""Idempotent, resumable M-03 identity & multi-KB migration with exclusive ownership, validator preservation, and integrity checks."""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import logging
import re
import uuid
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from database import (
    COLLECTION_NAME as DEFAULT_COLLECTION_NAME,
    VALID_ID_PATTERN,
    chats_collection,
    collection as documents_collection,
    db as default_db,
    ensure_default_kb,
    ensure_m01_indexes,
    ensure_m03_indexes,
    is_valid_id,
    knowledge_bases_collection,
    migration_state_collection,
    oauth_exchanges_collection,
    sessions_collection,
    users_collection,
)

logger = logging.getLogger(__name__)

MIGRATION_DOC_ID = "m03_identity_migration"
MAPPING_SHARD_PREFIX = f"{MIGRATION_DOC_ID}:map:"
DEFAULT_LOCK_LEASE_SECONDS = 300
INLINE_MAPPING_RECORD_LIMIT = 2000

_LEGACY_M03_SCHEMA_IDS = set()

M03_COLLECTION_SCHEMAS: dict[str, dict[str, Any]] = {
    "users": {
        "bsonType": "object",
        "required": ["user_id", "email"],
        "properties": {
            "user_id": {"bsonType": "string", "minLength": 1, "maxLength": 128, "pattern": VALID_ID_PATTERN},
            "email": {"bsonType": "string", "minLength": 1},
        },
    },
    "knowledge_bases": {
        "bsonType": "object",
        "required": ["kb_id", "user_id", "name"],
        "properties": {
            "kb_id": {"bsonType": "string", "minLength": 1, "maxLength": 128, "pattern": VALID_ID_PATTERN},
            "user_id": {"bsonType": "string", "minLength": 1, "maxLength": 128, "pattern": VALID_ID_PATTERN},
            "name": {"bsonType": "string", "minLength": 1},
        },
    },
    "sessions": {
        "bsonType": "object",
        "required": ["sid", "user_id", "expires_at"],
        "properties": {
            "sid": {"bsonType": "string", "minLength": 1, "maxLength": 128, "pattern": VALID_ID_PATTERN},
            "user_id": {"bsonType": "string", "minLength": 1, "maxLength": 128, "pattern": VALID_ID_PATTERN},
        },
    },
    "oauth_exchanges": {
        "bsonType": "object",
        "required": ["code_hash", "user_id", "expires_at"],
        "properties": {
            "code_hash": {"bsonType": "string", "minLength": 1, "maxLength": 128, "pattern": VALID_ID_PATTERN},
            "user_id": {"bsonType": "string", "minLength": 1, "maxLength": 128, "pattern": VALID_ID_PATTERN},
        },
    },
    "chats": {
        "bsonType": "object",
        "required": ["chat_id", "user_id", "kb_id"],
        "properties": {
            "chat_id": {"bsonType": "string", "minLength": 1, "maxLength": 128, "pattern": VALID_ID_PATTERN},
            "user_id": {"bsonType": "string", "minLength": 1, "maxLength": 128, "pattern": VALID_ID_PATTERN},
            "kb_id": {"bsonType": "string", "minLength": 1, "maxLength": 128, "pattern": VALID_ID_PATTERN},
        },
    },
    "chunks": {
        "bsonType": "object",
        "required": ["chunk_id", "doc_id", "user_id", "kb_id", "filename"],
        "properties": {
            "chunk_id": {"bsonType": "string", "minLength": 1, "maxLength": 128, "pattern": VALID_ID_PATTERN},
            "doc_id": {"bsonType": "string", "minLength": 1, "maxLength": 128, "pattern": VALID_ID_PATTERN},
            "user_id": {"bsonType": "string", "minLength": 1, "maxLength": 128, "pattern": VALID_ID_PATTERN},
            "kb_id": {"bsonType": "string", "minLength": 1, "maxLength": 128, "pattern": VALID_ID_PATTERN},
            "filename": {"bsonType": "string", "minLength": 1},
        },
    },
}

_M03_WRITTEN_FIELD_TYPES: dict[str, dict[str, str]] = {
    "users": {"user_id": "string", "email": "string", "m03_migrated_at": "date"},
    "knowledge_bases": {
        "kb_id": "string",
        "user_id": "string",
        "name": "string",
        "name_canonical": "string",
        "is_default": "bool",
        "status": "string",
        "created_at": "date",
        "updated_at": "date",
    },
    "sessions": {"sid": "string", "user_id": "string", "expires_at": "date", "m03_migrated_at": "date"},
    "oauth_exchanges": {"code_hash": "string", "user_id": "string", "expires_at": "date", "m03_migrated_at": "date"},
    "chats": {"chat_id": "string", "user_id": "string", "kb_id": "string", "m03_migrated_at": "date"},
    "chunks": {
        "chunk_id": "string",
        "doc_id": "string",
        "user_id": "string",
        "kb_id": "string",
        "filename": "string",
        "m03_migrated_at": "date",
    },
}

_M03_ROLLBACK_DROP_INDEXES: dict[str, tuple[str, ...]] = {
    "users": ("uniq_users_user_id",),
    "knowledge_bases": (
        "uniq_kb_id",
        "uniq_kb_user_default",
        "uniq_kb_user_name",
        "uniq_kb_user_name_canonical",
        "idx_kb_user_created",
    ),
    "sessions": ("idx_sessions_user_id",),
    "oauth_exchanges": ("idx_oauth_exchanges_user_id",),
    "chats": ("uniq_chats_chat_id", "idx_chats_user_created", "idx_chats_user_kb_created"),
    "chunks": ("uniq_chunks_chunk_id", "idx_chunks_user_kb_doc", "idx_chunks_user_kb_filename"),
}


def _is_nonempty_str(val: Any) -> bool:
    return isinstance(val, str) and bool(val.strip())


def _canonicalize_email(email: Any) -> str:
    if not isinstance(email, str):
        return ""
    return email.strip().lower()


def _stable_digest(items: list[str]) -> str:
    h = hashlib.sha256()
    for item in sorted(items):
        h.update(item.encode("utf-8"))
        h.update(b"\n")
    return h.hexdigest()


def _canon_val(val: Any) -> Any:
    if isinstance(val, bool) or val is None or isinstance(val, (int, float, str)):
        return val
    if isinstance(val, datetime):
        dt = val.replace(tzinfo=timezone.utc) if val.tzinfo is None else val.astimezone(timezone.utc)
        # Motor truncates datetimes to milliseconds in BSON
        return {"$dt_ms": int(dt.timestamp() * 1000)}
    if isinstance(val, (bytes, bytearray)):
        return {"$b64": base64.b64encode(bytes(val)).decode("ascii")}
    if isinstance(val, dict):
        return {str(k): _canon_val(v) for k, v in sorted(val.items(), key=lambda kv: str(kv[0]))}
    if isinstance(val, (list, tuple)):
        return [_canon_val(x) for x in val]
    return {"$repr": str(val)}


def _doc_nonadditive_digest(doc: dict[str, Any], excluded_fields: frozenset[str]) -> str:
    filtered = {k: _canon_val(v) for k, v in doc.items() if k not in excluded_fields}
    encoded = json.dumps(filtered, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _mappings_digest(mappings: dict[str, Any]) -> str:
    encoded = json.dumps(_canon_val(mappings), sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


async def _fetch_all(col: Any) -> list[dict[str, Any]]:
    if not hasattr(col, "find"):
        return []
    return await col.find({}).to_list(length=None)


def _compute_manifest(
    *,
    users: list[dict[str, Any]],
    kbs: list[dict[str, Any]],
    sessions: list[dict[str, Any]],
    oauth_exchanges: list[dict[str, Any]],
    chats: list[dict[str, Any]],
    chunks: list[dict[str, Any]],
) -> dict[str, Any]:
    """Compute order-independent counts, ID-set digests, and full security/content hashes."""
    user_items = [
        f"{u.get('_id')}:{_doc_nonadditive_digest(u, frozenset({'user_id', 'm03_migrated_at'}))}"
        for u in users
    ]
    kb_items = [
        f"{kb.get('_id')}:{_doc_nonadditive_digest(kb, frozenset())}"
        for kb in kbs
    ]
    session_items = [
        f"{s.get('_id')}:{_doc_nonadditive_digest(s, frozenset({'user_id', 'm03_migrated_at'}))}"
        for s in sessions
    ]
    exchange_items = [
        f"{e.get('_id')}:{_doc_nonadditive_digest(e, frozenset({'user_id', 'm03_migrated_at'}))}"
        for e in oauth_exchanges
    ]
    chat_items = [
        f"{c.get('_id')}:{_doc_nonadditive_digest(c, frozenset({'chat_id', 'user_id', 'kb_id', 'm03_migrated_at'}))}"
        for c in chats
    ]
    chunk_items = [
        f"{d.get('_id')}:{_doc_nonadditive_digest(d, frozenset({'chunk_id', 'doc_id', 'user_id', 'kb_id', 'm03_migrated_at'}))}"
        for d in chunks
    ]

    return {
        "counts": {
            "users": len(users),
            "knowledge_bases": len(kbs),
            "sessions": len(sessions),
            "oauth_exchanges": len(oauth_exchanges),
            "chats": len(chats),
            "chunks": len(chunks),
        },
        "id_set_digests": {
            "users": _stable_digest([str(u.get("_id")) for u in users]),
            "sessions": _stable_digest([str(s.get("_id")) for s in sessions]),
            "oauth_exchanges": _stable_digest([str(e.get("_id")) for e in oauth_exchanges]),
            "chats": _stable_digest([str(c.get("_id")) for c in chats]),
            "chunks": _stable_digest([str(d.get("_id")) for d in chunks]),
        },
        "content_hashes": {
            "users": _stable_digest(user_items),
            "sessions": _stable_digest(session_items),
            "oauth_exchanges": _stable_digest(exchange_items),
            "chats": _stable_digest(chat_items),
            "chunks": _stable_digest(chunk_items),
        },
        "kb_metadata_hash": _stable_digest(kb_items),
        "kb_id_set_digest": _stable_digest([str(kb.get("_id")) for kb in kbs]),
    }


def _strip_pattern(schema_node: dict[str, Any]) -> dict[str, Any]:
    out = json.loads(json.dumps(schema_node))
    props = out.get("properties")
    if isinstance(props, dict):
        for p in props.values():
            if isinstance(p, dict):
                p.pop("pattern", None)
                p.pop("maxLength", None)
    return out


def _is_m03_schema_variant(candidate: Any, target_schema: dict[str, Any]) -> bool:
    if not isinstance(candidate, dict):
        return False
    js = candidate.get("$jsonSchema")
    if not isinstance(js, dict):
        return False
    return js == target_schema or _strip_pattern(js) == _strip_pattern(target_schema)


def _extract_non_m03_validator(existing_validator: Any, target_schema: dict[str, Any]) -> Any:
    """Return prior custom validator if existing_validator already wraps M-03, else existing_validator."""
    if not existing_validator:
        return None
    if _is_m03_schema_variant(existing_validator, target_schema):
        return None
    if isinstance(existing_validator, dict) and "$and" in existing_validator and set(existing_validator.keys()) == {"$and"}:
        branches = existing_validator["$and"]
        if isinstance(branches, list):
            kept = [b for b in branches if not _is_m03_schema_variant(b, target_schema)]
            if not kept:
                return None
            if len(kept) == 1:
                return kept[0]
            return {"$and": kept}
    return existing_validator


def _check_jsonschema_conflicts(
    col_name: str,
    schema_key: str,
    js: dict[str, Any],
) -> None:
    expected_types = _M03_WRITTEN_FIELD_TYPES[schema_key]
    sample_uuid = "550e8400-e29b-41d4-a716-446655440000"

    if js.get("additionalProperties") is False:
        props = js.get("properties") if isinstance(js.get("properties"), dict) else {}
        missing_allowed = [f for f in expected_types if f not in props]
        if missing_allowed:
            raise RuntimeError(
                f"Validator conflict on collection '{col_name}': existing $jsonSchema sets additionalProperties=false "
                f"without allowing M-03 fields {missing_allowed}."
            )

    props = js.get("properties")
    if isinstance(props, dict):
        for field_name, req_type in expected_types.items():
            rule = props.get(field_name)
            if rule is None:
                continue
            if not isinstance(rule, dict):
                raise RuntimeError(
                    f"Validator conflict on collection '{col_name}': malformed rule for '{field_name}'."
                )
            btype = rule.get("bsonType")
            if btype is not None:
                allowed = [btype] if isinstance(btype, str) else list(btype) if isinstance(btype, list) else []
                if req_type not in allowed:
                    raise RuntimeError(
                        f"Validator conflict on collection '{col_name}': field '{field_name}' requires bsonType={req_type!r}, "
                        f"existing validator specifies {btype!r}."
                    )
            if rule.get("bsonType") is None and "type" in rule:
                tval = rule["type"]
                tlist = [tval] if isinstance(tval, str) else list(tval) if isinstance(tval, list) else []
                json_expected = "boolean" if req_type == "bool" else ("number" if req_type == "int" else req_type)
                if req_type != "date" and json_expected not in tlist:
                    raise RuntimeError(
                        f"Validator conflict on collection '{col_name}': incompatible type {tval!r} on '{field_name}'."
                    )
            if req_type == "string" and field_name not in ("email", "name", "name_canonical", "status"):
                min_len = rule.get("minLength")
                max_len = rule.get("maxLength")
                if isinstance(min_len, int) and min_len > len(sample_uuid):
                    raise RuntimeError(
                        f"Validator conflict on collection '{col_name}': '{field_name}'.minLength={min_len} incompatible with UUID identifiers."
                    )
                if isinstance(max_len, int) and max_len < len(sample_uuid):
                    raise RuntimeError(
                        f"Validator conflict on collection '{col_name}': '{field_name}'.maxLength={max_len} incompatible with UUID identifiers."
                    )
                pat = rule.get("pattern")
                if isinstance(pat, str):
                    try:
                        if re.search(pat, sample_uuid) is None:
                            raise RuntimeError(
                                f"Validator conflict on collection '{col_name}': pattern {pat!r} on '{field_name}' rejects UUID identifiers."
                            )
                    except re.error as exc:
                        raise RuntimeError(
                            f"Validator conflict on collection '{col_name}': invalid regex pattern on '{field_name}': {exc}"
                        ) from exc
            enum_vals = rule.get("enum")
            if isinstance(enum_vals, list):
                if field_name == "is_default" and not ({True, False} & set(enum_vals)):
                    raise RuntimeError(f"Validator conflict on collection '{col_name}': enum on 'is_default' excludes booleans.")
                elif field_name == "name_canonical" and "default" not in enum_vals:
                    raise RuntimeError(f"Validator conflict on collection '{col_name}': enum on 'name_canonical' excludes 'default'.")
                elif field_name not in ("status", "is_default", "name_canonical"):
                    raise RuntimeError(f"Validator conflict on collection '{col_name}': restrictive enum on dynamic field '{field_name}'.")


def _validate_custom_validator_compatibility(
    col_name: str,
    schema_key: str,
    custom_validator: Any,
    existing_action: str | None,
) -> None:
    if existing_action is not None and existing_action != "error":
        raise RuntimeError(
            f"Validator conflict on collection '{col_name}': existing validationAction is {existing_action!r} (expected 'error')."
        )
    if custom_validator is None:
        return
    if not isinstance(custom_validator, dict):
        raise RuntimeError(f"Validator conflict on collection '{col_name}': unsupported non-dict validator.")

    def _walk(node: Any) -> None:
        if not isinstance(node, dict):
            return
        if "$jsonSchema" in node and isinstance(node["$jsonSchema"], dict):
            _check_jsonschema_conflicts(col_name, schema_key, node["$jsonSchema"])
        for forbidden_op in ("$nor", "$not"):
            if forbidden_op in node:
                serialized = json.dumps(node[forbidden_op], sort_keys=True, default=str)
                for mf in _M03_WRITTEN_FIELD_TYPES[schema_key]:
                    if f'"{mf}"' in serialized:
                        raise RuntimeError(
                            f"Validator conflict on collection '{col_name}': {forbidden_op} rule constrains M-03 field '{mf}'."
                        )
        for key, val in node.items():
            if key in _M03_WRITTEN_FIELD_TYPES[schema_key] and isinstance(val, dict):
                if val.get("$exists") is False or val.get("$type") == "null" or val == None:  # noqa: E711
                    raise RuntimeError(
                        f"Validator conflict on collection '{col_name}': existing validator forbids M-03 field '{key}'."
                    )
            if isinstance(val, dict):
                _walk(val)
            elif isinstance(val, list):
                for item in val:
                    _walk(item)

    _walk(custom_validator)


async def inspect_collection_validators(
    db_handle: Any,
    *,
    chunks_collection_name: str = "documents",
) -> dict[str, dict[str, Any]]:
    if db_handle is None or not hasattr(db_handle, "list_collections"):
        return {}
    collection_mapping = {
        "users": "users",
        "knowledge_bases": "knowledge_bases",
        "sessions": "sessions",
        "oauth_exchanges": "oauth_exchanges",
        chunks_collection_name: "chunks",
        "chats": "chats",
    }
    info_by_name: dict[str, dict[str, Any]] = {}
    cursor = await db_handle.list_collections()
    for info in await cursor.to_list(length=None):
        name = info.get("name")
        if name in collection_mapping:
            opts = info.get("options") or {}
            info_by_name[name] = {
                "exists": True,
                "validator": opts.get("validator"),
                "validationLevel": opts.get("validationLevel"),
                "validationAction": opts.get("validationAction"),
            }
    return info_by_name


async def apply_m03_write_fence(
    db_handle: Any,
    *,
    chunks_collection_name: str = "documents",
    validation_level: str = "moderate",
) -> dict[str, Any]:
    """
    Install or tighten MongoDB $jsonSchema validators across collections while preserving
    compatible pre-existing validators or failing closed on conflicts.

    NOTE: validationLevel='moderate' only checks inserts and updates to already-valid docs;
    updates to legacy unmigrated docs are NOT blocked by 'moderate'. Operators MUST stop
    all legacy writer processes before running migration.
    """
    if db_handle is None or not hasattr(db_handle, "command") or not hasattr(db_handle, "list_collection_names"):
        return {"status": "skipped_non_mongo"}

    existing_infos = await inspect_collection_validators(db_handle, chunks_collection_name=chunks_collection_name)
    collection_mapping = {
        "users": "users",
        "knowledge_bases": "knowledge_bases",
        "sessions": "sessions",
        "oauth_exchanges": "oauth_exchanges",
        chunks_collection_name: "chunks",
        "chats": "chats",
    }

    # First pass: validate ALL existing validators BEFORE modifying any collection
    planned_mods: list[tuple[str, dict[str, Any], str, bool, bool]] = []
    for col_name, schema_key in collection_mapping.items():
        target_schema = M03_COLLECTION_SCHEMAS[schema_key]
        info = existing_infos.get(col_name)
        if not info:
            planned_mods.append((col_name, {"$jsonSchema": target_schema}, validation_level, True, False))
            continue

        cur_validator = info.get("validator")
        cur_level = info.get("validationLevel")
        cur_action = info.get("validationAction")

        custom_validator = _extract_non_m03_validator(cur_validator, target_schema)
        _validate_custom_validator_compatibility(col_name, schema_key, custom_validator, cur_action)

        # Never downgrade 'strict' back down to 'moderate'
        effective_level = "strict" if cur_level == "strict" else validation_level
        preserved = custom_validator is not None
        if custom_validator is not None:
            if isinstance(custom_validator, dict) and "$and" in custom_validator and set(custom_validator.keys()) == {"$and"}:
                final_validator: dict[str, Any] = {"$and": [*custom_validator["$and"], {"$jsonSchema": target_schema}]}
            else:
                final_validator = {"$and": [custom_validator, {"$jsonSchema": target_schema}]}
        else:
            final_validator = {"$jsonSchema": target_schema}
        planned_mods.append((col_name, final_validator, effective_level, False, preserved))

    applied: dict[str, Any] = {}
    for col_name, final_validator, effective_level, create_new, preserved in planned_mods:
        if create_new:
            await db_handle.create_collection(
                col_name,
                validator=final_validator,
                validationLevel=effective_level,
                validationAction="error",
            )
        else:
            await db_handle.command(
                {
                    "collMod": col_name,
                    "validator": final_validator,
                    "validationLevel": effective_level,
                    "validationAction": "error",
                }
            )
        applied[col_name] = {
            "level": effective_level,
            "preserved_existing_validator": preserved,
        }
    return applied


async def _update_owned_state(
    m_col: Any,
    run_token: str,
    update_fields: dict[str, Any],
    *,
    lease_seconds: int = DEFAULT_LOCK_LEASE_SECONDS,
) -> None:
    if not hasattr(m_col, "update_one"):
        return
    now = datetime.now(timezone.utc)
    payload = {
        **update_fields,
        "updated_at": now,
        "lease_expires_at": now + timedelta(seconds=lease_seconds),
    }
    res = await m_col.update_one(
        {"_id": MIGRATION_DOC_ID, "owner_token": run_token},
        {"$set": payload},
    )
    if getattr(res, "matched_count", 1) == 0:
        raise RuntimeError("Lost exclusive M-03 migration lock ownership during execution.")


async def _release_lock_on_exit(m_col: Any, run_token: str, *, error: str | None = None, mark_failed: bool = False) -> None:
    if not hasattr(m_col, "update_one"):
        return
    fields: dict[str, Any] = {
        "lock_active": False,
        "updated_at": datetime.now(timezone.utc),
    }
    if mark_failed:
        fields["status"] = "failed_integrity"
        fields["integrity_verified"] = False
    if error:
        fields["error"] = error
    try:
        await m_col.update_one(
            {"_id": MIGRATION_DOC_ID, "owner_token": run_token},
            {"$set": fields},
        )
    except Exception:
        logger.warning("Failed to release M-03 migration lock cleanly.")


async def _save_expected_mappings(
    m_col: Any,
    run_token: str,
    mappings: dict[str, Any],
    baseline_manifest: dict[str, Any],
    pre_existing_validators: dict[str, Any],
) -> None:
    total_entries = sum(len(mappings[k]) for k in ("users", "sessions", "oauth_exchanges", "chats", "chunks", "pre_existing_kbs"))
    digest = _mappings_digest(mappings)
    now = datetime.now(timezone.utc)

    if total_entries <= INLINE_MAPPING_RECORD_LIMIT:
        await _update_owned_state(
            m_col,
            run_token,
            {
                "phase": "planned",
                "started_at": now,
                "baseline": baseline_manifest,
                "expected_mappings": mappings,
                "expected_mappings_sharded": False,
                "expected_mappings_digest": digest,
                "pre_existing_validators": pre_existing_validators,
                "error": None,
            },
        )
        if hasattr(m_col, "delete_many"):
            await m_col.delete_many({"_id": {"$regex": f"^{re.escape(MAPPING_SHARD_PREFIX)}"}})
        return

    if hasattr(m_col, "delete_many"):
        await m_col.delete_many({"_id": {"$regex": f"^{re.escape(MAPPING_SHARD_PREFIX)}"}})

    shard_idx = 0
    meta_map = {"expected_default_kbs": mappings["expected_default_kbs"]}
    if hasattr(m_col, "insert_one"):
        await m_col.insert_one(
            {
                "_id": f"{MAPPING_SHARD_PREFIX}{shard_idx}",
                "migration_id": MIGRATION_DOC_ID,
                "owner_token": run_token,
                "section": "__meta__",
                "payload": meta_map,
            }
        )
        shard_idx += 1
        for section in ("users", "pre_existing_kbs", "sessions", "oauth_exchanges", "chats", "chunks"):
            items = list(mappings[section].items())
            for offset in range(0, max(1, len(items)), 1000):
                chunk_dict = dict(items[offset : offset + 1000])
                await m_col.insert_one(
                    {
                        "_id": f"{MAPPING_SHARD_PREFIX}{shard_idx}",
                        "migration_id": MIGRATION_DOC_ID,
                        "owner_token": run_token,
                        "section": section,
                        "payload": chunk_dict,
                    }
                )
                shard_idx += 1

    await _update_owned_state(
        m_col,
        run_token,
        {
            "phase": "planned",
            "started_at": now,
            "baseline": baseline_manifest,
            "expected_mappings": None,
            "expected_mappings_sharded": True,
            "expected_mappings_shards": shard_idx,
            "expected_mappings_digest": digest,
            "pre_existing_validators": pre_existing_validators,
            "error": None,
        },
    )


async def _load_expected_mappings(m_col: Any, state_doc: dict[str, Any]) -> dict[str, Any] | None:
    expected_digest = state_doc.get("expected_mappings_digest")
    if not isinstance(expected_digest, str) or not expected_digest:
        return None
    if not state_doc.get("expected_mappings_sharded"):
        mappings = state_doc.get("expected_mappings")
        if not isinstance(mappings, dict):
            return None
    else:
        if not hasattr(m_col, "find"):
            return None
        shard_docs = await m_col.find({"_id": {"$regex": f"^{re.escape(MAPPING_SHARD_PREFIX)}"}}).to_list(length=None)
        mappings = {
            "users": {},
            "pre_existing_kbs": {},
            "expected_default_kbs": {},
            "sessions": {},
            "oauth_exchanges": {},
            "chats": {},
            "chunks": {},
        }
        for sd in shard_docs:
            sec = sd.get("section")
            payload = sd.get("payload") or {}
            if sec == "__meta__":
                mappings["expected_default_kbs"] = payload.get("expected_default_kbs", {})
            elif sec in mappings and isinstance(payload, dict):
                mappings[sec].update(payload)

    if _mappings_digest(mappings) != expected_digest:
        return None
    return mappings


def _preflight_scan(
    *,
    users: list[dict[str, Any]],
    kbs: list[dict[str, Any]],
    sessions: list[dict[str, Any]],
    oauth_exchanges: list[dict[str, Any]],
    chats: list[dict[str, Any]],
    chunks: list[dict[str, Any]],
    include_quarantined: bool,
    persisted_mappings: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Perform exhaustive pre-write validation of IDs, ownership, KB metadata, security fields, and doc grouping."""
    issues: dict[str, Any] = {
        "invalid_users": 0,
        "non_canonical_emails": 0,
        "email_collisions": 0,
        "user_id_collisions": 0,
        "provider_collisions": 0,
        "ambiguous_mixed_auth": 0,
        "invalid_kbs": 0,
        "kb_id_collisions": 0,
        "duplicate_default_kbs": 0,
        "duplicate_kb_names": 0,
        "orphaned_kbs": 0,
        "duplicate_sids": 0,
        "duplicate_code_hashes": 0,
        "duplicate_chat_ids": 0,
        "duplicate_chunk_ids": 0,
        "orphaned_ownership": defaultdict(int),
        "conflicting_ownership": defaultdict(int),
        "ambiguous_document_grouping": defaultdict(int),
        "invalid_records": defaultdict(int),
    }

    email_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    user_id_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    provider_groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)

    for u in users:
        raw_email = u.get("email")
        canon = _canonicalize_email(raw_email)
        if not _is_nonempty_str(raw_email) or not canon:
            issues["invalid_users"] += 1
        else:
            if raw_email != canon:
                issues["non_canonical_emails"] += 1
            email_groups[canon].append(u)

        if "user_id" in u and u["user_id"] is not None:
            uid = u["user_id"]
            if not is_valid_id(uid):
                issues["invalid_users"] += 1
            else:
                user_id_groups[uid].append(u)

        if not _is_nonempty_str(u.get("fullname")):
            issues["invalid_users"] += 1

        seen_prov: set[tuple[str, str]] = set()
        oauth_map = u.get("oauth_providers")
        if oauth_map is not None and not isinstance(oauth_map, dict):
            issues["invalid_users"] += 1
        elif isinstance(oauth_map, dict):
            for prov, pid in oauth_map.items():
                if _is_nonempty_str(pid):
                    seen_prov.add((prov, pid.strip()))
        if u.get("auth_provider") in ("google", "github") and _is_nonempty_str(u.get("provider_id")):
            seen_prov.add((u["auth_provider"], u["provider_id"].strip()))
        for pair in seen_prov:
            provider_groups[pair].append(u)

        has_pw = bool(u.get("hashed_password"))
        has_oauth = u.get("auth_provider") in ("google", "github") or bool(oauth_map)
        if has_pw and has_oauth and u.get("ownership_verified") is not True:
            issues["ambiguous_mixed_auth"] += 1

    issues["email_collisions"] = sum(1 for g in email_groups.values() if len(g) > 1)
    issues["user_id_collisions"] = sum(1 for g in user_id_groups.values() if len(g) > 1)
    issues["provider_collisions"] = sum(1 for g in provider_groups.values() if len(g) > 1)

    user_by_mongo_id: dict[str, dict[str, Any]] = {str(u.get("_id")): u for u in users}
    user_by_exact_email: dict[str, dict[str, Any]] = {}
    for email_key, grp in email_groups.items():
        if len(grp) == 1 and grp[0].get("email") == email_key:
            user_by_exact_email[email_key] = grp[0]
    user_by_uid: dict[str, dict[str, Any]] = {}
    for uid_key, grp in user_id_groups.items():
        if len(grp) == 1:
            user_by_uid[uid_key] = grp[0]

    # Validate knowledge_bases strictly (IDs, ownership, is_default, name, name_canonical, status)
    kb_by_id: dict[str, dict[str, Any]] = {}
    kb_ids_seen: dict[str, int] = defaultdict(int)
    default_kbs_by_user: dict[str, list[dict[str, Any]]] = defaultdict(list)
    kb_names_by_user: dict[tuple[str, str], int] = defaultdict(int)
    for kb in kbs:
        kid = kb.get("kb_id")
        kuid = kb.get("user_id")
        kname = kb.get("name")
        if not (is_valid_id(kid) and is_valid_id(kuid) and _is_nonempty_str(kname) and kname == kname.strip()):
            issues["invalid_kbs"] += 1
            continue
        is_def = kb.get("is_default")
        if is_def not in (True, False):
            issues["invalid_kbs"] += 1
            continue
        name_canon = kb.get("name_canonical")
        if name_canon is not None and (not isinstance(name_canon, str) or name_canon != kname.lower()):
            issues["invalid_kbs"] += 1
            continue
        if is_def is True and kname != "Default":
            issues["invalid_kbs"] += 1
            continue
        if is_def is False and kname.lower() == "default":
            issues["invalid_kbs"] += 1
            continue
        if kb.get("status") not in (None, "active"):
            issues["invalid_kbs"] += 1
            continue

        kb_ids_seen[kid] += 1
        kb_by_id[kid] = kb
        if kuid not in user_by_uid:
            issues["orphaned_kbs"] += 1
        if is_def is True:
            default_kbs_by_user[kuid].append(kb)
        kb_names_by_user[(kuid, kname.lower())] += 1

    issues["kb_id_collisions"] = sum(1 for cnt in kb_ids_seen.values() if cnt > 1)
    issues["duplicate_default_kbs"] = sum(1 for grp in default_kbs_by_user.values() if len(grp) > 1)
    issues["duplicate_kb_names"] = sum(1 for cnt in kb_names_by_user.values() if cnt > 1)

    sid_counts: dict[str, int] = defaultdict(int)
    for s in sessions:
        sid = s.get("sid")
        if is_valid_id(sid):
            sid_counts[sid] += 1
        else:
            issues["invalid_records"]["sessions"] += 1
        if "user_id" in s and s["user_id"] is not None and not is_valid_id(s["user_id"]):
            issues["invalid_records"]["sessions"] += 1
    issues["duplicate_sids"] = sum(1 for c in sid_counts.values() if c > 1)

    hash_counts: dict[str, int] = defaultdict(int)
    for e in oauth_exchanges:
        chash = e.get("code_hash")
        if is_valid_id(chash):
            hash_counts[chash] += 1
        else:
            issues["invalid_records"]["oauth_exchanges"] += 1
        if "user_id" in e and e["user_id"] is not None and not is_valid_id(e["user_id"]):
            issues["invalid_records"]["oauth_exchanges"] += 1
    issues["duplicate_code_hashes"] = sum(1 for c in hash_counts.values() if c > 1)

    chat_id_counts: dict[str, int] = defaultdict(int)
    for c in chats:
        if "chat_id" in c and c["chat_id"] is not None:
            if is_valid_id(c["chat_id"]):
                chat_id_counts[c["chat_id"]] += 1
            else:
                issues["invalid_records"]["chats"] += 1
        if "user_id" in c and c["user_id"] is not None and not is_valid_id(c["user_id"]):
            issues["invalid_records"]["chats"] += 1
        if "kb_id" in c and c["kb_id"] is not None and not is_valid_id(c["kb_id"]):
            issues["invalid_records"]["chats"] += 1
    issues["duplicate_chat_ids"] = sum(1 for cnt in chat_id_counts.values() if cnt > 1)

    chunk_id_counts: dict[str, int] = defaultdict(int)
    for d in chunks:
        fname = d.get("filename")
        if not _is_nonempty_str(fname) or fname != fname.strip():
            issues["invalid_records"]["chunks"] += 1
        for field in ("chunk_id", "doc_id", "user_id", "kb_id"):
            if field in d and d[field] is not None and not is_valid_id(d[field]):
                issues["invalid_records"]["chunks"] += 1
        if is_valid_id(d.get("chunk_id")):
            chunk_id_counts[d["chunk_id"]] += 1
    issues["duplicate_chunk_ids"] = sum(1 for cnt in chunk_id_counts.values() if cnt > 1)

    def _check_owner(record: dict[str, Any], label: str) -> str | None:
        raw_uid = record.get("user_id")
        raw_email = record.get("user_email")
        has_uid = is_valid_id(raw_uid)
        has_email = _is_nonempty_str(raw_email)

        if not has_uid and not has_email:
            if raw_uid is None and raw_email is None:
                issues["orphaned_ownership"][label] += 1
            elif raw_email is not None and not has_email:
                issues["invalid_records"][label] += 1
            return None

        owner_from_uid = None
        if has_uid:
            owner_from_uid = user_by_uid.get(raw_uid)
            if owner_from_uid is None:
                issues["orphaned_ownership"][label] += 1
                return None

        owner_from_email = None
        if has_email:
            owner_from_email = user_by_exact_email.get(raw_email)
            if owner_from_email is None:
                issues["orphaned_ownership"][label] += 1
                return None

        if owner_from_uid is not None and owner_from_email is not None:
            if str(owner_from_uid.get("_id")) != str(owner_from_email.get("_id")):
                issues["conflicting_ownership"][label] += 1
                return None

        owner = owner_from_uid or owner_from_email
        return str(owner.get("_id")) if owner else None

    for s in sessions:
        _check_owner(s, "sessions")
    for e in oauth_exchanges:
        _check_owner(e, "oauth_exchanges")

    for c in chats:
        owner_mongo_id = _check_owner(c, "chats")
        raw_kb_id = c.get("kb_id")
        if is_valid_id(raw_kb_id):
            kb_doc = kb_by_id.get(raw_kb_id)
            if not kb_doc:
                issues["orphaned_ownership"]["chats_kb"] += 1
            elif owner_mongo_id:
                owner_user = user_by_mongo_id.get(owner_mongo_id)
                expected_uid = (owner_user or {}).get("user_id")
                if not expected_uid or kb_doc.get("user_id") != expected_uid:
                    issues["conflicting_ownership"]["chats_kb"] += 1

    # Validate chunk ownership, global doc_id consistency, and unambiguous grouping
    doc_id_contexts: dict[str, set[tuple[str, str, str]]] = defaultdict(set)
    chunks_by_group: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)

    for d in chunks:
        owner_mongo_id = _check_owner(d, "chunks")
        raw_kb_id = d.get("kb_id")
        resolved_kb_key = "__default__"
        if is_valid_id(raw_kb_id):
            resolved_kb_key = raw_kb_id
            kb_doc = kb_by_id.get(resolved_kb_key)
            if not kb_doc:
                issues["orphaned_ownership"]["chunks_kb"] += 1
            elif owner_mongo_id:
                owner_user = user_by_mongo_id.get(owner_mongo_id)
                expected_uid = (owner_user or {}).get("user_id")
                if not expected_uid or kb_doc.get("user_id") != expected_uid:
                    issues["conflicting_ownership"]["chunks_kb"] += 1

        fname = d.get("filename")
        if owner_mongo_id and _is_nonempty_str(fname) and fname == fname.strip():
            # If user had pre-existing Default KB, normalize key cleanly with explicit kb_id
            owner_user = user_by_mongo_id.get(owner_mongo_id) or {}
            owner_uid = owner_user.get("user_id")
            if resolved_kb_key == "__default__" and owner_uid and len(default_kbs_by_user.get(owner_uid, [])) == 1:
                resolved_kb_key = default_kbs_by_user[owner_uid][0]["kb_id"]

            group_key = (owner_mongo_id, resolved_kb_key, fname)
            chunks_by_group[group_key].append(d)
            if is_valid_id(d.get("doc_id")):
                doc_id_contexts[d["doc_id"]].add(group_key)

    for doc_id, contexts in doc_id_contexts.items():
        if len(contexts) > 1:
            issues["conflicting_ownership"]["chunks_doc_id"] += len(contexts)

    persisted_chunks_map = (persisted_mappings or {}).get("chunks") if isinstance(persisted_mappings, dict) else None
    for group_key, grp in chunks_by_group.items():
        if persisted_chunks_map is not None:
            # On resume/post-verify, grouping was already fixed deterministically in persisted expected_mappings
            continue

        with_doc_id = [d for d in grp if d.get("doc_id") is not None]
        without_doc_id = [d for d in grp if d.get("doc_id") is None]
        if not without_doc_id:
            continue

        existing_dids = {d["doc_id"] for d in with_doc_id if is_valid_id(d.get("doc_id"))}
        if len(existing_dids) > 1:
            issues["ambiguous_document_grouping"]["conflicting_doc_ids"] += len(existing_dids)
            continue
        if with_doc_id and without_doc_id:
            issues["ambiguous_document_grouping"]["mixed_doc_id_presence"] += 1
            continue

        # Check embedding provenance consistency within ungrouped legacy chunks
        provenances = {
            (d.get("embedding_provider"), d.get("embedding_model"), d.get("embedding_dimensions"))
            for d in without_doc_id
        }
        if len(provenances) > 1:
            issues["ambiguous_document_grouping"]["mixed_embedding_provenance"] += 1

        cidx_present = [d.get("chunk_index") is not None for d in without_doc_id]
        if any(cidx_present) and not all(cidx_present):
            issues["ambiguous_document_grouping"]["partial_chunk_index_presence"] += 1
        elif all(cidx_present):
            seen_cidx: set[Any] = set()
            for d in without_doc_id:
                ci = d.get("chunk_index")
                if not isinstance(ci, int) or isinstance(ci, bool) or ci < 0:
                    issues["ambiguous_document_grouping"]["invalid_chunk_index"] += 1
                    break
                if ci in seen_cidx:
                    issues["ambiguous_document_grouping"]["duplicate_chunk_index"] += 1
                    break
                seen_cidx.add(ci)
        elif len(without_doc_id) > 1:
            # No chunk_index present on legacy batch; require unique positive integer pages to disambiguate
            seen_pages: set[int] = set()
            for d in without_doc_id:
                pg = d.get("page")
                if not isinstance(pg, int) or isinstance(pg, bool) or pg <= 0:
                    issues["ambiguous_document_grouping"]["unindexed_missing_page"] += 1
                    break
                if pg in seen_pages:
                    issues["ambiguous_document_grouping"]["unindexed_duplicate_page"] += 1
                    break
                seen_pages.add(pg)

    orphaned_total = sum(issues["orphaned_ownership"].values()) + issues["orphaned_kbs"]
    conflicting_total = (
        sum(issues["conflicting_ownership"].values())
        + sum(issues["ambiguous_document_grouping"].values())
        + issues["email_collisions"]
        + issues["user_id_collisions"]
        + issues["provider_collisions"]
        + issues["kb_id_collisions"]
        + issues["duplicate_default_kbs"]
        + issues["duplicate_kb_names"]
        + issues["duplicate_sids"]
        + issues["duplicate_code_hashes"]
        + issues["duplicate_chat_ids"]
        + issues["duplicate_chunk_ids"]
    )
    invalid_total = (
        issues["invalid_users"]
        + issues["non_canonical_emails"]
        + issues["invalid_kbs"]
        + sum(issues["invalid_records"].values())
    )
    ambiguous_blocked = issues["ambiguous_mixed_auth"] if not include_quarantined else 0

    issues["orphaned_ownership"] = dict(issues["orphaned_ownership"])
    issues["conflicting_ownership"] = dict(issues["conflicting_ownership"])
    issues["ambiguous_document_grouping"] = dict(issues["ambiguous_document_grouping"])
    issues["invalid_records"] = dict(issues["invalid_records"])

    status = "ok"
    if orphaned_total > 0:
        status = "blocked_orphaned_ownership"
    elif conflicting_total > 0:
        status = "blocked_conflicting_ownership"
    elif ambiguous_blocked > 0:
        status = "blocked_ambiguous_ownership"
    elif invalid_total > 0:
        status = "blocked_invalid_prerequisites"

    return {"status": status, "issues": issues}


def _build_expected_mappings(
    *,
    users: list[dict[str, Any]],
    kbs: list[dict[str, Any]],
    sessions: list[dict[str, Any]],
    oauth_exchanges: list[dict[str, Any]],
    chats: list[dict[str, Any]],
    chunks: list[dict[str, Any]],
) -> dict[str, Any]:
    """Deterministically plan and freeze every expected ID, ownership link, and non-additive digest before writes."""
    users_map: dict[str, Any] = {}
    uid_by_mongo_id: dict[str, str] = {}
    uid_by_email: dict[str, str] = {}

    for u in users:
        mid = str(u["_id"])
        existing_uid = u.get("user_id")
        expected_uid = existing_uid if is_valid_id(existing_uid) else str(uuid.uuid4())
        uid_by_mongo_id[mid] = expected_uid
        uid_by_email[u["email"]] = expected_uid
        users_map[mid] = {
            "expected_user_id": expected_uid,
            "had_user_id": existing_uid is not None,
            "email": u["email"],
            "digest": _doc_nonadditive_digest(u, frozenset({"user_id", "m03_migrated_at"})),
        }

    pre_existing_kbs: dict[str, Any] = {}
    expected_default_kbs: dict[str, Any] = {}
    for kb in kbs:
        mid = str(kb["_id"])
        pre_existing_kbs[mid] = {
            "kb_id": kb["kb_id"],
            "user_id": kb["user_id"],
            "name": kb["name"],
            "name_canonical": kb.get("name_canonical"),
            "is_default": kb.get("is_default"),
            "status": kb.get("status"),
            "digest": _doc_nonadditive_digest(kb, frozenset()),
        }
        if kb.get("is_default") is True:
            expected_default_kbs[kb["user_id"]] = {
                "kb_id": kb["kb_id"],
                "existing": True,
                "kb_mongo_id": mid,
            }

    for uid in uid_by_mongo_id.values():
        if uid not in expected_default_kbs:
            expected_default_kbs[uid] = {
                "kb_id": str(uuid.uuid4()),
                "existing": False,
                "kb_mongo_id": None,
            }

    sessions_map: dict[str, Any] = {}
    for s in sessions:
        mid = str(s["_id"])
        existing_uid = s.get("user_id")
        expected_uid = existing_uid if existing_uid is not None else uid_by_email[s["user_email"]]
        sessions_map[mid] = {
            "sid": s["sid"],
            "expected_user_id": expected_uid,
            "had_user_id": existing_uid is not None,
            "has_user_email": "user_email" in s,
            "user_email": s.get("user_email"),
            "digest": _doc_nonadditive_digest(s, frozenset({"user_id", "m03_migrated_at"})),
        }

    exchanges_map: dict[str, Any] = {}
    for e in oauth_exchanges:
        mid = str(e["_id"])
        existing_uid = e.get("user_id")
        expected_uid = existing_uid if existing_uid is not None else uid_by_email[e["user_email"]]
        exchanges_map[mid] = {
            "code_hash": e["code_hash"],
            "expected_user_id": expected_uid,
            "had_user_id": existing_uid is not None,
            "has_user_email": "user_email" in e,
            "user_email": e.get("user_email"),
            "digest": _doc_nonadditive_digest(e, frozenset({"user_id", "m03_migrated_at"})),
        }

    chats_map: dict[str, Any] = {}
    for c in chats:
        mid = str(c["_id"])
        existing_uid = c.get("user_id")
        existing_kb = c.get("kb_id")
        existing_cid = c.get("chat_id")
        expected_uid = existing_uid if existing_uid is not None else uid_by_email[c["user_email"]]
        expected_kb = existing_kb if existing_kb is not None else expected_default_kbs[expected_uid]["kb_id"]
        expected_cid = existing_cid if existing_cid is not None else str(uuid.uuid4())
        chats_map[mid] = {
            "expected_chat_id": expected_cid,
            "had_chat_id": existing_cid is not None,
            "expected_user_id": expected_uid,
            "had_user_id": existing_uid is not None,
            "expected_kb_id": expected_kb,
            "had_kb_id": existing_kb is not None,
            "has_user_email": "user_email" in c,
            "user_email": c.get("user_email"),
            "digest": _doc_nonadditive_digest(c, frozenset({"chat_id", "user_id", "kb_id", "m03_migrated_at"})),
        }

    # First register any existing doc_id per (uid, kb_id, filename) group, then allocate missing ones once
    doc_id_by_group: dict[tuple[str, str, str], str] = {}
    for d in chunks:
        existing_uid = d.get("user_id")
        existing_kb = d.get("kb_id")
        resolved_uid = existing_uid if existing_uid is not None else uid_by_email[d["user_email"]]
        resolved_kb = existing_kb if existing_kb is not None else expected_default_kbs[resolved_uid]["kb_id"]
        if d.get("doc_id") is not None:
            doc_id_by_group[(resolved_uid, resolved_kb, d["filename"])] = d["doc_id"]

    chunks_map: dict[str, Any] = {}
    for d in chunks:
        mid = str(d["_id"])
        existing_uid = d.get("user_id")
        existing_kb = d.get("kb_id")
        existing_did = d.get("doc_id")
        existing_cid = d.get("chunk_id")
        expected_uid = existing_uid if existing_uid is not None else uid_by_email[d["user_email"]]
        expected_kb = existing_kb if existing_kb is not None else expected_default_kbs[expected_uid]["kb_id"]
        gkey = (expected_uid, expected_kb, d["filename"])
        if gkey not in doc_id_by_group:
            doc_id_by_group[gkey] = str(uuid.uuid4())
        expected_did = existing_did if existing_did is not None else doc_id_by_group[gkey]
        expected_cid = existing_cid if existing_cid is not None else str(uuid.uuid4())
        chunks_map[mid] = {
            "expected_chunk_id": expected_cid,
            "had_chunk_id": existing_cid is not None,
            "expected_doc_id": expected_did,
            "had_doc_id": existing_did is not None,
            "expected_user_id": expected_uid,
            "had_user_id": existing_uid is not None,
            "expected_kb_id": expected_kb,
            "had_kb_id": existing_kb is not None,
            "has_user_email": "user_email" in d,
            "user_email": d.get("user_email"),
            "filename": d["filename"],
            "digest": _doc_nonadditive_digest(
                d, frozenset({"chunk_id", "doc_id", "user_id", "kb_id", "m03_migrated_at"})
            ),
        }

    return {
        "users": users_map,
        "pre_existing_kbs": pre_existing_kbs,
        "expected_default_kbs": expected_default_kbs,
        "sessions": sessions_map,
        "oauth_exchanges": exchanges_map,
        "chats": chats_map,
        "chunks": chunks_map,
    }


def _verify_against_expected(
    *,
    users: list[dict[str, Any]],
    kbs: list[dict[str, Any]],
    sessions: list[dict[str, Any]],
    oauth_exchanges: list[dict[str, Any]],
    chats: list[dict[str, Any]],
    chunks: list[dict[str, Any]],
    current_manifest: dict[str, Any],
    baseline_manifest: dict[str, Any],
    mappings: dict[str, Any],
    require_complete: bool,
) -> tuple[bool, str | None]:
    """
    Verify current DB state matches immutable baseline content hashes, KB metadata,
    and expected identity/ownership mappings (preserving legitimate additive writes).
    """
    for k in ("users", "sessions", "oauth_exchanges", "chats", "chunks"):
        if current_manifest["counts"][k] != baseline_manifest["counts"][k]:
            return False, f"Count drift detected in '{k}' (including inserts, deletes, or TTL expiration)."
    if current_manifest["id_set_digests"] != baseline_manifest["id_set_digests"]:
        return False, "Document ID set drift detected (concurrent write, deletion, or TTL expiration)."
    if current_manifest["content_hashes"] != baseline_manifest["content_hashes"]:
        return False, "Immutable content or security-critical field drift detected."

    def _check_field(doc: dict[str, Any], entry: dict[str, Any], doc_key: str, exp_key: str, had_key: str) -> str | None:
        cur = doc.get(doc_key)
        expected = entry[exp_key]
        if entry[had_key]:
            if doc_key not in doc or cur != expected:
                return f"Existing '{doc_key}' altered or rewritten on record {doc.get('_id')}."
        elif require_complete:
            if cur != expected:
                return f"Missing or mismatched '{doc_key}' after migration on record {doc.get('_id')}."
        else:
            if cur is not None and cur != expected:
                return f"Concurrent modification wrote unexpected '{doc_key}' on record {doc.get('_id')}."
        return None

    checks = [
        ("users", users, frozenset({"user_id", "m03_migrated_at"}), [("user_id", "expected_user_id", "had_user_id")]),
        ("sessions", sessions, frozenset({"user_id", "m03_migrated_at"}), [("user_id", "expected_user_id", "had_user_id")]),
        ("oauth_exchanges", oauth_exchanges, frozenset({"user_id", "m03_migrated_at"}), [("user_id", "expected_user_id", "had_user_id")]),
        (
            "chats",
            chats,
            frozenset({"chat_id", "user_id", "kb_id", "m03_migrated_at"}),
            [
                ("chat_id", "expected_chat_id", "had_chat_id"),
                ("user_id", "expected_user_id", "had_user_id"),
                ("kb_id", "expected_kb_id", "had_kb_id"),
            ],
        ),
        (
            "chunks",
            chunks,
            frozenset({"chunk_id", "doc_id", "user_id", "kb_id", "m03_migrated_at"}),
            [
                ("chunk_id", "expected_chunk_id", "had_chunk_id"),
                ("doc_id", "expected_doc_id", "had_doc_id"),
                ("user_id", "expected_user_id", "had_user_id"),
                ("kb_id", "expected_kb_id", "had_kb_id"),
            ],
        ),
    ]

    for col_name, docs, excluded, field_specs in checks:
        col_map = mappings[col_name]
        if len(docs) != len(col_map):
            return False, f"Record count mismatch against expected mapping in '{col_name}'."
        for d in docs:
            mid = str(d.get("_id"))
            entry = col_map.get(mid)
            if entry is None:
                return False, f"Unexpected new record {mid} in '{col_name}'."
            if _doc_nonadditive_digest(d, excluded) != entry["digest"]:
                return False, f"Non-additive or security-critical field drift in '{col_name}' record {mid}."
            for doc_key, exp_key, had_key in field_specs:
                err = _check_field(d, entry, doc_key, exp_key, had_key)
                if err:
                    return False, err

    # Verify knowledge_bases metadata & expected default KBs strictly
    pre_kbs = mappings["pre_existing_kbs"]
    exp_defs = mappings["expected_default_kbs"]
    seen_pre_kbs: set[str] = set()
    seen_new_defaults: set[str] = set()

    for kb in kbs:
        mid = str(kb.get("_id"))
        if mid in pre_kbs:
            seen_pre_kbs.add(mid)
            if _doc_nonadditive_digest(kb, frozenset()) != pre_kbs[mid]["digest"]:
                return False, f"Pre-existing KB metadata drift on knowledge_base {mid}."
        else:
            uid = kb.get("user_id")
            exp_def = exp_defs.get(uid) if isinstance(uid, str) else None
            if (
                not exp_def
                or exp_def["existing"] is True
                or kb.get("kb_id") != exp_def["kb_id"]
                or kb.get("is_default") is not True
                or kb.get("name") != "Default"
                or kb.get("name_canonical") != "default"
                or kb.get("status") not in (None, "active")
            ):
                return False, f"Unexpected or drifted knowledge_base document {mid}."
            if uid in seen_new_defaults:
                return False, f"Duplicate new Default KB detected for user_id {uid}."
            seen_new_defaults.add(uid)

    if len(seen_pre_kbs) != len(pre_kbs):
        return False, "Pre-existing knowledge_base deletion detected."
    if require_complete:
        expected_new_count = sum(1 for v in exp_defs.values() if not v["existing"])
        if len(seen_new_defaults) != expected_new_count:
            return False, "Missing expected Default KB after Phase 2 completion."

    return True, None


async def _acquire_migration_lock(
    m_col: Any,
    *,
    run_token: str,
    resume: bool,
    force_recover_lock: bool = False,
    expected_owner_token: str | None = None,
    lease_seconds: int = DEFAULT_LOCK_LEASE_SECONDS,
) -> tuple[bool, str | None, dict[str, Any] | None]:
    """
    Atomically acquire exclusive durable migration ownership on migration_state.
    Never steals an active lock by lease expiry; requires explicit offline recovery
    (force_recover_lock=True) if a previous runner crashed without releasing lock_active.
    """
    now = datetime.now(timezone.utc)
    lease_until = now + timedelta(seconds=lease_seconds)

    if not hasattr(m_col, "find_one_and_update"):
        # Fallback for mock collections lacking find_one_and_update
        existing = await m_col.find_one({"_id": MIGRATION_DOC_ID}) if hasattr(m_col, "find_one") else None
        if existing:
            if not resume and existing.get("status") in ("running", "verifying_indexes"):
                return False, "blocked_in_progress", existing
            if not resume and existing.get("status") in ("failed", "failed_integrity"):
                return False, "blocked_previous_failure", existing
            if resume and existing.get("lock_active") is True:
                return False, "blocked_in_progress", existing
        if hasattr(m_col, "update_one"):
            await m_col.update_one(
                {"_id": MIGRATION_DOC_ID},
                {
                    "$set": {
                        "status": "running",
                        "lock_active": True,
                        "owner_token": run_token,
                        "lease_expires_at": lease_until,
                        "updated_at": now,
                    }
                },
                upsert=True,
            )
        return True, None, existing

    existing = await m_col.find_one({"_id": MIGRATION_DOC_ID})
    if existing and existing.get("status") == "rolling_back":
        return False, "blocked_rollback_in_progress", existing
    if resume:
        if not existing:
            return False, "blocked_no_migration_state", None
        if existing.get("status") not in ("running", "verifying_indexes", "failed", "failed_integrity"):
            return False, "blocked_not_resumable", existing
        resume_filter: dict[str, Any] = {
            "_id": MIGRATION_DOC_ID,
            "status": {"$in": ["running", "verifying_indexes", "failed", "failed_integrity"]},
        }
        if not force_recover_lock:
            resume_filter["lock_active"] = {"$ne": True}
        else:
            if not isinstance(expected_owner_token, str) or not expected_owner_token.strip():
                return False, "blocked_missing_expected_owner_token", existing
            resume_filter["owner_token"] = expected_owner_token
        claimed = await m_col.find_one_and_update(
            resume_filter,
            {
                "$set": {
                    "lock_active": True,
                    "owner_token": run_token,
                    "lease_expires_at": lease_until,
                    "resumed_at": now,
                    "updated_at": now,
                }
            },
            return_document=ReturnDocument.AFTER,
        )
        if not claimed or claimed.get("owner_token") != run_token:
            return False, "blocked_in_progress", existing
        return True, None, existing

    # Fresh apply / idempotent completed rerun
    try:
        claimed = await m_col.find_one_and_update(
            {
                "_id": MIGRATION_DOC_ID,
                "status": {"$nin": ["running", "verifying_indexes", "rolling_back", "failed", "failed_integrity"]},
                "lock_active": {"$ne": True},
            },
            {
                "$set": {
                    "status": "running",
                    "phase": existing.get("phase") if existing else "acquiring_lock",
                    "lock_active": True,
                    "owner_token": run_token,
                    "lease_expires_at": lease_until,
                    "updated_at": now,
                },
                "$setOnInsert": {
                    "_id": MIGRATION_DOC_ID,
                    "started_at": now,
                },
            },
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        if claimed and claimed.get("owner_token") == run_token:
            return True, None, existing
    except DuplicateKeyError:
        pass

    latest = await m_col.find_one({"_id": MIGRATION_DOC_ID})
    if latest and latest.get("status") in ("failed", "failed_integrity"):
        return False, "blocked_previous_failure", latest
    return False, "blocked_in_progress", latest


async def _restore_lock_after_preflight_block(
    m_col: Any,
    run_token: str,
    prior_state: dict[str, Any] | None,
) -> None:
    if not hasattr(m_col, "update_one"):
        return
    if prior_state is None:
        if hasattr(m_col, "delete_one"):
            await m_col.delete_one({"_id": MIGRATION_DOC_ID, "owner_token": run_token})
    else:
        await m_col.update_one(
            {"_id": MIGRATION_DOC_ID, "owner_token": run_token},
            {
                "$set": {
                    "status": prior_state.get("status", "completed"),
                    "phase": prior_state.get("phase"),
                    "lock_active": False,
                    "owner_token": prior_state.get("owner_token"),
                    "updated_at": prior_state.get("updated_at"),
                }
            },
        )


def _missing_field_clause(field: str) -> dict[str, Any]:
    return {"$or": [{field: {"$exists": False}}, {field: None}]}


async def run_m03_identity_migration(
    *,
    users_col: Any = None,
    kbs_col: Any = None,
    sessions_col: Any = None,
    oauth_exchanges_col: Any = None,
    chats_col: Any = None,
    docs_col: Any = None,
    migration_col: Any = None,
    db_handle: Any = None,
    chunks_collection_name: str | None = None,
    dry_run: bool = True,
    resume: bool = False,
    force_recover_lock: bool = False,
    expected_owner_token: str | None = None,
    include_quarantined: bool = False,
    skip_write_fence: bool = False,
    lock_lease_seconds: int = DEFAULT_LOCK_LEASE_SECONDS,
    on_phase_complete: Callable[[str], Awaitable[None]] | None = None,
) -> dict[str, Any]:
    """
    Execute or dry-run the additive M-03 immutable identity and multi-KB migration.

    - Atomically acquires exclusive migration ownership (including --resume).
    - Persists expected identity/ownership mappings and baseline security/content/KB hashes.
    - Rejects malformed IDs, KB metadata drift, and ambiguous document grouping before writes.
    - Preserves compatible existing validators or fails closed on conflicts.
    - Uses conditional updates and detects concurrent drift including TTL deletions.
    - Marks 'completed' ONLY after strict validation, strict fence, and mandatory indexes pass.
    """
    u_col = users_col if users_col is not None else users_collection
    kb_col = kbs_col if kbs_col is not None else knowledge_bases_collection
    s_col = sessions_col if sessions_col is not None else sessions_collection
    e_col = oauth_exchanges_col if oauth_exchanges_col is not None else oauth_exchanges_collection
    c_col = chats_col if chats_col is not None else chats_collection
    d_col = docs_col if docs_col is not None else documents_collection
    m_col = migration_col if migration_col is not None else migration_state_collection
    target_db = db_handle if db_handle is not None else (default_db if users_col is None else None)
    resolved_chunks_col_name = chunks_collection_name or getattr(d_col, "name", None) or DEFAULT_COLLECTION_NAME

    if dry_run:
        existing_state = await m_col.find_one({"_id": MIGRATION_DOC_ID}) if hasattr(m_col, "find_one") else None
        users = await _fetch_all(u_col)
        kbs = await _fetch_all(kb_col)
        sessions = await _fetch_all(s_col)
        oauth_exchanges = await _fetch_all(e_col)
        chats = await _fetch_all(c_col)
        chunks = await _fetch_all(d_col)
        persisted = await _load_expected_mappings(m_col, existing_state) if (resume and existing_state) else None
        preflight = _preflight_scan(
            users=users,
            kbs=kbs,
            sessions=sessions,
            oauth_exchanges=oauth_exchanges,
            chats=chats,
            chunks=chunks,
            include_quarantined=include_quarantined,
            persisted_mappings=persisted,
        )
        current_manifest = _compute_manifest(
            users=users,
            kbs=kbs,
            sessions=sessions,
            oauth_exchanges=oauth_exchanges,
            chats=chats,
            chunks=chunks,
        )
        existing_default_uids = {
            kb["user_id"]
            for kb in kbs
            if kb.get("is_default") is True and is_valid_id(kb.get("user_id"))
        }
        report: dict[str, Any] = {
            "dry_run": True,
            "resume": resume,
            "status": preflight["status"],
            "preflight": preflight["issues"],
            "baseline_counts": current_manifest["counts"],
            "baseline_content_hashes": current_manifest["content_hashes"],
            "planned_updates": {
                "users_assign_user_id": sum(1 for u in users if not is_valid_id(u.get("user_id"))),
                "default_kbs_to_provision": sum(
                    1 for u in users if not (is_valid_id(u.get("user_id")) and u["user_id"] in existing_default_uids)
                ),
                "sessions_backfill": sum(1 for s in sessions if not is_valid_id(s.get("user_id"))),
                "oauth_exchanges_backfill": sum(1 for e in oauth_exchanges if not is_valid_id(e.get("user_id"))),
                "chats_backfill": sum(
                    1
                    for c in chats
                    if not (is_valid_id(c.get("user_id")) and is_valid_id(c.get("kb_id")) and is_valid_id(c.get("chat_id")))
                ),
                "chunks_backfill": sum(
                    1
                    for d in chunks
                    if not (
                        is_valid_id(d.get("user_id"))
                        and is_valid_id(d.get("kb_id"))
                        and is_valid_id(d.get("doc_id"))
                        and is_valid_id(d.get("chunk_id"))
                    )
                ),
            },
            "applied_updates": {
                "users": 0,
                "knowledge_bases": 0,
                "sessions": 0,
                "oauth_exchanges": 0,
                "chats": 0,
                "chunks": 0,
            },
            "write_fence": None,
            "integrity_verified": False,
            "indexes": None,
        }
        if existing_state and existing_state.get("status") in ("running", "verifying_indexes"):
            report["previous_interrupted_run"] = True
        return report

    run_token = str(uuid.uuid4())
    acquired, lock_err, prior_state = await _acquire_migration_lock(
        m_col,
        run_token=run_token,
        resume=resume,
        force_recover_lock=force_recover_lock,
        expected_owner_token=expected_owner_token,
        lease_seconds=lock_lease_seconds,
    )
    if not acquired:
        detail_map = {
            "blocked_in_progress": "An M-03 migration already holds the active execution lock (or requires --resume).",
            "blocked_rollback_in_progress": "An M-03 rollback is in progress or incomplete; complete rollback before migrating.",
            "blocked_previous_failure": "Previous M-03 migration failed integrity checks. Inspect state before retrying with --resume.",
            "blocked_no_migration_state": "Cannot --resume: no prior M-03 migration state exists.",
            "blocked_not_resumable": "Cannot --resume: migration state is not in an interrupted/failed state.",
        }
        return {
            "status": lock_err or "blocked_in_progress",
            "dry_run": False,
            "resume": resume,
            "detail": detail_map.get(lock_err or "", "Unable to acquire exclusive migration ownership."),
        }

    finalized = False
    try:
        users = await _fetch_all(u_col)
        kbs = await _fetch_all(kb_col)
        sessions = await _fetch_all(s_col)
        oauth_exchanges = await _fetch_all(e_col)
        chats = await _fetch_all(c_col)
        chunks = await _fetch_all(d_col)

        current_manifest = _compute_manifest(
            users=users,
            kbs=kbs,
            sessions=sessions,
            oauth_exchanges=oauth_exchanges,
            chats=chats,
            chunks=chunks,
        )

        if resume:
            baseline_manifest = (prior_state or {}).get("baseline")
            mappings = await _load_expected_mappings(m_col, prior_state or {})
            if not isinstance(baseline_manifest, dict) or mappings is None:
                await _release_lock_on_exit(
                    m_col,
                    run_token,
                    mark_failed=True,
                    error="Missing or corrupted persisted baseline/expected_mappings on resume.",
                )
                finalized = True
                return {
                    "status": "failed_integrity",
                    "dry_run": False,
                    "resume": True,
                    "integrity_verified": False,
                    "detail": "Persisted expected_mappings or baseline missing/corrupted.",
                }

            ok_resume, resume_err = _verify_against_expected(
                users=users,
                kbs=kbs,
                sessions=sessions,
                oauth_exchanges=oauth_exchanges,
                chats=chats,
                chunks=chunks,
                current_manifest=current_manifest,
                baseline_manifest=baseline_manifest,
                mappings=mappings,
                require_complete=False,
            )
            if not ok_resume:
                await _release_lock_on_exit(m_col, run_token, mark_failed=True, error=resume_err)
                finalized = True
                return {
                    "status": "failed_concurrent_write",
                    "dry_run": False,
                    "resume": True,
                    "integrity_verified": False,
                    "detail": resume_err,
                }

        preflight = _preflight_scan(
            users=users,
            kbs=kbs,
            sessions=sessions,
            oauth_exchanges=oauth_exchanges,
            chats=chats,
            chunks=chunks,
            include_quarantined=include_quarantined,
            persisted_mappings=mappings if resume else None,
        )
        if preflight["status"] != "ok":
            if not resume:
                await _restore_lock_after_preflight_block(m_col, run_token, prior_state)
            else:
                await _release_lock_on_exit(
                    m_col,
                    run_token,
                    mark_failed=True,
                    error=f"Preflight failed on resume: {preflight['status']}",
                )
            finalized = True
            return {
                "dry_run": False,
                "resume": resume,
                "status": preflight["status"],
                "preflight": preflight["issues"],
                "baseline_counts": current_manifest["counts"],
                "baseline_content_hashes": current_manifest["content_hashes"],
                "applied_updates": {
                    "users": 0,
                    "knowledge_bases": 0,
                    "sessions": 0,
                    "oauth_exchanges": 0,
                    "chats": 0,
                    "chunks": 0,
                },
                "write_fence": None,
                "integrity_verified": False,
                "indexes": None,
            }

        # Pre-check existing validator conflicts BEFORE creating mappings/plans or applying writes
        pre_existing_validators: dict[str, Any] = {}
        if not skip_write_fence and target_db is not None:
            pre_existing_validators = (prior_state or {}).get("pre_existing_validators") or {}
            if not resume or not pre_existing_validators:
                raw_infos = await inspect_collection_validators(
                    target_db, chunks_collection_name=resolved_chunks_col_name
                )
                col_key_map = {
                    "users": "users",
                    "knowledge_bases": "knowledge_bases",
                    "sessions": "sessions",
                    "oauth_exchanges": "oauth_exchanges",
                    resolved_chunks_col_name: "chunks",
                    "chats": "chats",
                }
                pre_existing_validators = {}
                for cname, cinfo in raw_infos.items():
                    skey = col_key_map[cname]
                    custom_val = _extract_non_m03_validator(cinfo.get("validator"), M03_COLLECTION_SCHEMAS[skey])
                    try:
                        _validate_custom_validator_compatibility(
                            cname, skey, custom_val, cinfo.get("validationAction")
                        )
                    except RuntimeError as exc:
                        if not resume:
                            await _restore_lock_after_preflight_block(m_col, run_token, prior_state)
                        else:
                            await _release_lock_on_exit(m_col, run_token, mark_failed=True, error=str(exc))
                        finalized = True
                        return {
                            "dry_run": False,
                            "resume": resume,
                            "status": "blocked_validator_conflict",
                            "detail": str(exc),
                            "integrity_verified": False,
                        }
                    if custom_val is not None:
                        pre_existing_validators[cname] = {
                            "validator": custom_val,
                            "validationLevel": cinfo.get("validationLevel"),
                            "validationAction": cinfo.get("validationAction"),
                        }

        if not resume:
            baseline_manifest = current_manifest
            mappings = _build_expected_mappings(
                users=users,
                kbs=kbs,
                sessions=sessions,
                oauth_exchanges=oauth_exchanges,
                chats=chats,
                chunks=chunks,
            )
            await _save_expected_mappings(m_col, run_token, mappings, baseline_manifest, pre_existing_validators)
        else:
            await _update_owned_state(m_col, run_token, {"status": "running", "error": None})

        write_fence_result = None
        if not skip_write_fence and target_db is not None:
            write_fence_result = await apply_m03_write_fence(
                target_db,
                chunks_collection_name=resolved_chunks_col_name,
                validation_level="moderate",
            )

        now = datetime.now(timezone.utc)
        report = {
            "dry_run": False,
            "resume": resume,
            "status": "ok",
            "preflight": preflight["issues"],
            "baseline_counts": baseline_manifest["counts"],
            "baseline_content_hashes": baseline_manifest["content_hashes"],
            "applied_updates": {
                "users": 0,
                "knowledge_bases": 0,
                "sessions": 0,
                "oauth_exchanges": 0,
                "chats": 0,
                "chunks": 0,
            },
            "write_fence": write_fence_result,
            "write_fence_note": (
                "Stopped legacy writers required: 'moderate' validation only guards new inserts and does not block legacy updates to unmigrated records or TTL expirations."
            ),
            "integrity_verified": False,
            "indexes": None,
        }

        async def _abort_concurrent(reason: str) -> dict[str, Any]:
            nonlocal finalized
            await _release_lock_on_exit(m_col, run_token, mark_failed=True, error=reason)
            finalized = True
            return {
                **report,
                "status": "failed_concurrent_write",
                "integrity_verified": False,
                "detail": reason,
            }

        # Phase 1: Assign persisted expected_user_id ONLY when absent/None, conditionally
        for u in users:
            mid = str(u["_id"])
            entry = mappings["users"][mid]
            if u.get("user_id") is None:
                res = await u_col.update_one(
                    {"_id": u["_id"], "email": entry["email"], **_missing_field_clause("user_id")},
                    {"$set": {"user_id": entry["expected_user_id"], "m03_migrated_at": now}},
                )
                if getattr(res, "matched_count", 1) != 1:
                    return await _abort_concurrent(f"Concurrent mutation or deletion on user {mid}.")
                report["applied_updates"]["users"] += 1

        await _update_owned_state(m_col, run_token, {"phase": "users_done"})
        if on_phase_complete:
            await on_phase_complete("users_done")

        # Phase 2: Provision pre-allocated Default KBs cleanly
        for uid, def_entry in mappings["expected_default_kbs"].items():
            if def_entry["existing"]:
                continue
            existing_now = await kb_col.find_one({"user_id": uid, "is_default": True}) if hasattr(kb_col, "find_one") else None
            if existing_now:
                if existing_now.get("kb_id") != def_entry["kb_id"]:
                    return await _abort_concurrent(f"Concurrent Default KB created externally for user {uid}.")
                continue
            try:
                kb_doc = await ensure_default_kb(uid, kbs_col=kb_col, default_kb_id=def_entry["kb_id"])
            except DuplicateKeyError:
                return await _abort_concurrent(f"Concurrent Default KB race during migration for user {uid}.")
            if kb_doc.get("kb_id") != def_entry["kb_id"]:
                return await _abort_concurrent(f"Default KB kb_id mismatch for user {uid}.")
            report["applied_updates"]["knowledge_bases"] += 1

        await _update_owned_state(m_col, run_token, {"phase": "kbs_done"})
        if on_phase_complete:
            await on_phase_complete("kbs_done")

        # Phase 3: Sessions conditional backfill (detecting concurrent edits or TTL deletions)
        for s in sessions:
            mid = str(s["_id"])
            entry = mappings["sessions"][mid]
            if s.get("user_id") is None:
                cond: dict[str, Any] = {
                    "_id": s["_id"],
                    "sid": entry["sid"],
                    "expires_at": s.get("expires_at"),
                    **_missing_field_clause("user_id"),
                }
                if entry["has_user_email"]:
                    cond["user_email"] = entry["user_email"]
                res = await s_col.update_one(
                    cond,
                    {"$set": {"user_id": entry["expected_user_id"], "m03_migrated_at": now}},
                )
                if getattr(res, "matched_count", 1) != 1:
                    return await _abort_concurrent(
                        f"Concurrent mutation or TTL deletion on session {mid} during Phase 3."
                    )
                report["applied_updates"]["sessions"] += 1

        await _update_owned_state(m_col, run_token, {"phase": "sessions_done"})
        if on_phase_complete:
            await on_phase_complete("sessions_done")

        # Phase 4: OAuth exchanges conditional backfill
        for e in oauth_exchanges:
            mid = str(e["_id"])
            entry = mappings["oauth_exchanges"][mid]
            if e.get("user_id") is None:
                cond = {
                    "_id": e["_id"],
                    "code_hash": entry["code_hash"],
                    "expires_at": e.get("expires_at"),
                    **_missing_field_clause("user_id"),
                }
                if entry["has_user_email"]:
                    cond["user_email"] = entry["user_email"]
                res = await e_col.update_one(
                    cond,
                    {"$set": {"user_id": entry["expected_user_id"], "m03_migrated_at": now}},
                )
                if getattr(res, "matched_count", 1) != 1:
                    return await _abort_concurrent(
                        f"Concurrent mutation or TTL deletion on oauth_exchange {mid} during Phase 4."
                    )
                report["applied_updates"]["oauth_exchanges"] += 1

        await _update_owned_state(m_col, run_token, {"phase": "oauth_exchanges_done"})
        if on_phase_complete:
            await on_phase_complete("oauth_exchanges_done")

        # Phase 5: Chats conditional backfill (only missing additive fields)
        for c in chats:
            mid = str(c["_id"])
            entry = mappings["chats"][mid]
            updates: dict[str, Any] = {}
            cond_and: list[dict[str, Any]] = [{"_id": c["_id"]}]
            if entry["has_user_email"]:
                cond_and.append({"user_email": entry["user_email"]})
            for doc_key, exp_key in (
                ("user_id", "expected_user_id"),
                ("kb_id", "expected_kb_id"),
                ("chat_id", "expected_chat_id"),
            ):
                if c.get(doc_key) is None:
                    updates[doc_key] = entry[exp_key]
                    cond_and.append(_missing_field_clause(doc_key))
                else:
                    cond_and.append({doc_key: entry[exp_key]})
            if updates:
                updates["m03_migrated_at"] = now
                res = await c_col.update_one({"$and": cond_and}, {"$set": updates})
                if getattr(res, "matched_count", 1) != 1:
                    return await _abort_concurrent(f"Concurrent mutation or deletion on chat {mid} during Phase 5.")
                report["applied_updates"]["chats"] += 1

        await _update_owned_state(m_col, run_token, {"phase": "chats_done"})
        if on_phase_complete:
            await on_phase_complete("chats_done")

        # Phase 6: Chunks conditional backfill (never overwriting existing doc_id/chunk_id/user_id/kb_id)
        for d in chunks:
            mid = str(d["_id"])
            entry = mappings["chunks"][mid]
            updates = {}
            cond_and = [{"_id": d["_id"]}, {"filename": entry["filename"]}]
            if entry["has_user_email"]:
                cond_and.append({"user_email": entry["user_email"]})
            for doc_key, exp_key in (
                ("user_id", "expected_user_id"),
                ("kb_id", "expected_kb_id"),
                ("doc_id", "expected_doc_id"),
                ("chunk_id", "expected_chunk_id"),
            ):
                if d.get(doc_key) is None:
                    updates[doc_key] = entry[exp_key]
                    cond_and.append(_missing_field_clause(doc_key))
                else:
                    cond_and.append({doc_key: entry[exp_key]})
            if updates:
                updates["m03_migrated_at"] = now
                res = await d_col.update_one({"$and": cond_and}, {"$set": updates})
                if getattr(res, "matched_count", 1) != 1:
                    return await _abort_concurrent(f"Concurrent mutation or deletion on chunk {mid} during Phase 6.")
                report["applied_updates"]["chunks"] += 1

        await _update_owned_state(m_col, run_token, {"phase": "chunks_done"})
        if on_phase_complete:
            await on_phase_complete("chunks_done")

        # Strict Post-Migration Verification BEFORE marking completed
        post_users = await _fetch_all(u_col)
        post_kbs = await _fetch_all(kb_col)
        post_sessions = await _fetch_all(s_col)
        post_exchanges = await _fetch_all(e_col)
        post_chats = await _fetch_all(c_col)
        post_chunks = await _fetch_all(d_col)

        post_manifest = _compute_manifest(
            users=post_users,
            kbs=post_kbs,
            sessions=post_sessions,
            oauth_exchanges=post_exchanges,
            chats=post_chats,
            chunks=post_chunks,
        )
        ok_post, post_err = _verify_against_expected(
            users=post_users,
            kbs=post_kbs,
            sessions=post_sessions,
            oauth_exchanges=post_exchanges,
            chats=post_chats,
            chunks=post_chunks,
            current_manifest=post_manifest,
            baseline_manifest=baseline_manifest,
            mappings=mappings,
            require_complete=True,
        )
        post_preflight = _preflight_scan(
            users=post_users,
            kbs=post_kbs,
            sessions=post_sessions,
            oauth_exchanges=post_exchanges,
            chats=post_chats,
            chunks=post_chunks,
            include_quarantined=include_quarantined,
            persisted_mappings=mappings,
        )

        if not ok_post or post_preflight["status"] != "ok":
            await _release_lock_on_exit(
                m_col,
                run_token,
                mark_failed=True,
                error=post_err or f"Post-migration preflight returned {post_preflight['status']}",
            )
            finalized = True
            return {
                **report,
                "status": "failed_integrity",
                "integrity_verified": False,
                "post_counts": post_manifest["counts"],
                "detail": post_err or post_preflight["status"],
            }

        try:
            if not skip_write_fence and target_db is not None:
                report["write_fence"] = await apply_m03_write_fence(
                    target_db,
                    chunks_collection_name=resolved_chunks_col_name,
                    validation_level="strict",
                )
                # Read back validators cleanly to confirm 'strict' + 'error' on all target collections
                post_v = await inspect_collection_validators(target_db, chunks_collection_name=resolved_chunks_col_name)
                for cname, meta in post_v.items():
                    if meta.get("validationLevel") != "strict" or meta.get("validationAction") != "error":
                        raise RuntimeError(f"Collection '{cname}' failed strict validation readback.")

            # Enter 'verifying_indexes' — NOT 'completed' yet! App startup stays fail-closed on this status.
            await _update_owned_state(
                m_col,
                run_token,
                {
                    "status": "verifying_indexes",
                    "phase": "verifying_indexes",
                },
            )

            m01_idx = await ensure_m01_indexes(u_col)
            m03_idx = await ensure_m03_indexes(
                users_col=u_col,
                kbs_col=kb_col,
                sessions_col=s_col,
                oauth_exchanges_col=e_col,
                chats_col=c_col,
                docs_col=d_col,
                migration_col=m_col,
                expected_migration_owner=run_token,
            )

            # Final integrity verification AFTER index creation (catches TTL/concurrent drift during index build)
            final_users = await _fetch_all(u_col)
            final_kbs = await _fetch_all(kb_col)
            final_sessions = await _fetch_all(s_col)
            final_exchanges = await _fetch_all(e_col)
            final_chats = await _fetch_all(c_col)
            final_chunks = await _fetch_all(d_col)
            post_manifest = _compute_manifest(
                users=final_users,
                kbs=final_kbs,
                sessions=final_sessions,
                oauth_exchanges=final_exchanges,
                chats=final_chats,
                chunks=final_chunks,
            )
            ok_final, final_err = _verify_against_expected(
                users=final_users,
                kbs=final_kbs,
                sessions=final_sessions,
                oauth_exchanges=final_exchanges,
                chats=final_chats,
                chunks=final_chunks,
                current_manifest=post_manifest,
                baseline_manifest=baseline_manifest,
                mappings=mappings,
                require_complete=True,
            )
            if not ok_final:
                raise RuntimeError(final_err or "Post-index final integrity verification failed.")
        except Exception as exc:
            await _release_lock_on_exit(m_col, run_token, mark_failed=True, error=str(exc))
            finalized = True
            return {
                **report,
                "status": "failed_integrity",
                "integrity_verified": False,
                "post_counts": post_manifest["counts"],
                "detail": str(exc),
            }

        # ONLY mark 'completed' AFTER strict validation AND all mandatory indexes pass cleanly!
        completed_now = datetime.now(timezone.utc)
        if hasattr(m_col, "update_one"):
            fin_res = await m_col.update_one(
                {"_id": MIGRATION_DOC_ID, "owner_token": run_token},
                {
                    "$set": {
                        "status": "completed",
                        "phase": "completed",
                        "lock_active": False,
                        "completed_at": completed_now,
                        "updated_at": completed_now,
                        "integrity_verified": True,
                        "post_counts": post_manifest["counts"],
                        "post_content_hashes": post_manifest["content_hashes"],
                        "error": None,
                    }
                },
            )
            if getattr(fin_res, "matched_count", 1) == 0:
                raise RuntimeError("Lost exclusive migration lock ownership before marking completed.")
        finalized = True

        report["indexes"] = {**m01_idx, **m03_idx}
        report["integrity_verified"] = True
        report["post_counts"] = post_manifest["counts"]
        report["post_content_hashes"] = post_manifest["content_hashes"]
        report["status"] = "ok"
        return report
    finally:
        if not finalized:
            await _release_lock_on_exit(m_col, run_token, mark_failed=False)


async def rollback_m03_pre_traffic(
    *,
    users_col: Any = None,
    kbs_col: Any = None,
    sessions_col: Any = None,
    oauth_exchanges_col: Any = None,
    chats_col: Any = None,
    docs_col: Any = None,
    migration_col: Any = None,
    db_handle: Any = None,
    chunks_collection_name: str | None = None,
    dry_run: bool = True,
    force_recover_lock: bool = False,
    expected_owner_token: str | None = None,
    on_phase_complete: Callable[[str], Awaitable[None]] | None = None,
) -> dict[str, Any]:
    """
    Fail-closed pre-traffic in-place rollback from M-03 back to pre-M-03 (M-02b 70c2ea3) compatibility.

    GUARANTEE BOUNDARIES:
    - SUPPORTED ONLY BEFORE LIVE M-03 WRITES: preserves 100% of pre-cutover users, emails,
      sessions, OAuth exchanges, chats, messages, citations, chunks, and embeddings while removing
      M-03-only additive fields/Default KBs, restoring pre-existing validators, and dropping
      M-03 non-partial unique indexes (uniq_users_user_id, uniq_chunks_chunk_id) that reject
      pre-M-03 inserts omitting user_id/chunk_id.
    - UNSUPPORTED AFTER LIVE M-03 WRITES: fails closed ('blocked_post_cutover_writes') if any
      record lacks user_email, any non-default KB exists, or content/ID hashes diverged from
      baseline — operators MUST restore a pre-migration snapshot in that scenario.
    """
    u_col = users_col if users_col is not None else users_collection
    kb_col = kbs_col if kbs_col is not None else knowledge_bases_collection
    s_col = sessions_col if sessions_col is not None else sessions_collection
    e_col = oauth_exchanges_col if oauth_exchanges_col is not None else oauth_exchanges_collection
    c_col = chats_col if chats_col is not None else chats_collection
    d_col = docs_col if docs_col is not None else documents_collection
    m_col = migration_col if migration_col is not None else migration_state_collection
    target_db = db_handle if db_handle is not None else (default_db if users_col is None else None)
    resolved_chunks_col_name = chunks_collection_name or getattr(d_col, "name", None) or DEFAULT_COLLECTION_NAME

    state_doc = await m_col.find_one({"_id": MIGRATION_DOC_ID}) if hasattr(m_col, "find_one") else None
    if not state_doc:
        return {"status": "blocked_no_migration_state", "dry_run": dry_run}
    if state_doc.get("lock_active") is True and not force_recover_lock:
        return {"status": "blocked_in_progress", "dry_run": dry_run}
    mappings = await _load_expected_mappings(m_col, state_doc)
    baseline_manifest = state_doc.get("baseline")
    if mappings is None or not isinstance(baseline_manifest, dict):
        return {"status": "blocked_missing_baseline", "dry_run": dry_run}

    users = await _fetch_all(u_col)
    kbs = await _fetch_all(kb_col)
    sessions = await _fetch_all(s_col)
    oauth_exchanges = await _fetch_all(e_col)
    chats = await _fetch_all(c_col)
    chunks = await _fetch_all(d_col)

    current_manifest = _compute_manifest(
        users=users,
        kbs=kbs,
        sessions=sessions,
        oauth_exchanges=oauth_exchanges,
        chats=chats,
        chunks=chunks,
    )

    # Reject if ANY post-cutover M-03 traffic wrote email-less docs or custom KBs or changed baseline hashes
    missing_email_docs = (
        sum(1 for s in sessions if not _is_nonempty_str(s.get("user_email")))
        + sum(1 for e in oauth_exchanges if not _is_nonempty_str(e.get("user_email")))
        + sum(1 for c in chats if not _is_nonempty_str(c.get("user_email")))
        + sum(1 for d in chunks if not _is_nonempty_str(d.get("user_email")))
    )
    if missing_email_docs > 0:
        return {
            "status": "blocked_post_cutover_writes",
            "dry_run": dry_run,
            "detail": f"Found {missing_email_docs} record(s) without legacy user_email; snapshot restore required.",
        }

    ok_pre, err_pre = _verify_against_expected(
        users=users,
        kbs=kbs,
        sessions=sessions,
        oauth_exchanges=oauth_exchanges,
        chats=chats,
        chunks=chunks,
        current_manifest=current_manifest,
        baseline_manifest=baseline_manifest,
        mappings=mappings,
        require_complete=False,
    )
    if not ok_pre:
        return {
            "status": "blocked_post_cutover_writes",
            "dry_run": dry_run,
            "detail": f"Post-migration writes or drift detected ({err_pre}); snapshot restore required.",
        }

    if dry_run:
        return {
            "status": "ok",
            "dry_run": True,
            "reversible_records": current_manifest["counts"],
            "pre_existing_kbs": len(mappings["pre_existing_kbs"]),
        }

    # Atomically acquire exclusive rollback ownership and persist 'rolling_back' state
    rb_token = str(uuid.uuid4())
    rb_now = datetime.now(timezone.utc)
    if hasattr(m_col, "find_one_and_update"):
        rb_filter: dict[str, Any] = {
            "_id": MIGRATION_DOC_ID,
            "status": {"$nin": ["running", "verifying_indexes"]},
        }
        if not force_recover_lock:
            rb_filter["lock_active"] = {"$ne": True}
        else:
            if not isinstance(expected_owner_token, str) or not expected_owner_token.strip():
                return {"status": "blocked_missing_expected_owner_token", "dry_run": False}
            rb_filter["owner_token"] = expected_owner_token
        claimed_rb = await m_col.find_one_and_update(
            rb_filter,
            {
                "$set": {
                    "status": "rolling_back",
                    "lock_active": True,
                    "owner_token": rb_token,
                    "updated_at": rb_now,
                }
            },
            return_document=ReturnDocument.AFTER,
        )
        if not claimed_rb or claimed_rb.get("owner_token") != rb_token:
            return {"status": "blocked_in_progress", "dry_run": False}
    elif hasattr(m_col, "update_one"):
        await m_col.update_one(
            {"_id": MIGRATION_DOC_ID},
            {"$set": {"status": "rolling_back", "lock_active": True, "owner_token": rb_token, "updated_at": rb_now}},
        )

    rb_finalized = False
    try:
        # 1. Restore pre-existing validators or turn off M-03 validators BEFORE dropping indexes / unsetting fields
        pre_validators = state_doc.get("pre_existing_validators") or {}
        if target_db is not None and hasattr(target_db, "command") and hasattr(target_db, "list_collection_names"):
            existing_cols = set(await target_db.list_collection_names())
            for cname in ("users", "knowledge_bases", "sessions", "oauth_exchanges", resolved_chunks_col_name, "chats"):
                if cname not in existing_cols:
                    continue
                prev_cfg = pre_validators.get(cname)
                if prev_cfg and prev_cfg.get("validator"):
                    cmd: dict[str, Any] = {
                        "collMod": cname,
                        "validator": prev_cfg["validator"],
                        "validationLevel": prev_cfg.get("validationLevel") or "strict",
                        "validationAction": prev_cfg.get("validationAction") or "error",
                    }
                else:
                    cmd = {
                        "collMod": cname,
                        "validator": {},
                        "validationLevel": "off",
                        "validationAction": "error",
                    }
                await target_db.command(cmd)

        if on_phase_complete:
            await on_phase_complete("validators_restored")

        # 2. Drop M-03 indexes (preserving all M-01 and M-02 indexes)
        col_map = {
            "users": u_col,
            "knowledge_bases": kb_col,
            "sessions": s_col,
            "oauth_exchanges": e_col,
            "chats": c_col,
            "chunks": d_col,
        }
        dropped_indexes: list[str] = []
        for key, col_obj in col_map.items():
            if not hasattr(col_obj, "list_indexes") or not hasattr(col_obj, "drop_index"):
                continue
            existing_idx_names = {idx["name"] for idx in await col_obj.list_indexes().to_list(length=None)}
            for idx_name in _M03_ROLLBACK_DROP_INDEXES[key]:
                if idx_name in existing_idx_names:
                    await col_obj.drop_index(idx_name)
                    dropped_indexes.append(f"{key}.{idx_name}")

        if on_phase_complete:
            await on_phase_complete("indexes_dropped")

        # 3. Revert ONLY additive M-03-added fields (where had_* was False) and M-03-provisioned Default KBs
        for mid, entry in mappings["users"].items():
            if not entry["had_user_id"]:
                await u_col.update_one(
                    {"email": entry["email"]},
                    {"$unset": {"user_id": "", "m03_migrated_at": ""}},
                )
        for uid, def_entry in mappings["expected_default_kbs"].items():
            if not def_entry["existing"] and hasattr(kb_col, "delete_one"):
                await kb_col.delete_one({"kb_id": def_entry["kb_id"], "user_id": uid, "is_default": True})
        for mid, entry in mappings["sessions"].items():
            if not entry["had_user_id"]:
                await s_col.update_one(
                    {"sid": entry["sid"]},
                    {"$unset": {"user_id": "", "m03_migrated_at": ""}},
                )
        for mid, entry in mappings["oauth_exchanges"].items():
            if not entry["had_user_id"]:
                await e_col.update_one(
                    {"code_hash": entry["code_hash"]},
                    {"$unset": {"user_id": "", "m03_migrated_at": ""}},
                )
        for c in chats:
            entry = mappings["chats"][str(c["_id"])]
            to_unset = {k: "" for k, had in (("chat_id", "had_chat_id"), ("user_id", "had_user_id"), ("kb_id", "had_kb_id")) if not entry[had]}
            to_unset["m03_migrated_at"] = ""
            await c_col.update_one({"_id": c["_id"]}, {"$unset": to_unset})
        for d in chunks:
            entry = mappings["chunks"][str(d["_id"])]
            to_unset = {
                k: ""
                for k, had in (
                    ("chunk_id", "had_chunk_id"),
                    ("doc_id", "had_doc_id"),
                    ("user_id", "had_user_id"),
                    ("kb_id", "had_kb_id"),
                )
                if not entry[had]
            }
            to_unset["m03_migrated_at"] = ""
            await d_col.update_one({"_id": d["_id"]}, {"$unset": to_unset})

        # Recompute post-rollback hashes and verify exact baseline preservation
        rb_manifest = _compute_manifest(
            users=await _fetch_all(u_col),
            kbs=await _fetch_all(kb_col),
            sessions=await _fetch_all(s_col),
            oauth_exchanges=await _fetch_all(e_col),
            chats=await _fetch_all(c_col),
            chunks=await _fetch_all(d_col),
        )
        preserved = (
            rb_manifest["id_set_digests"] == baseline_manifest["id_set_digests"]
            and rb_manifest["content_hashes"] == baseline_manifest["content_hashes"]
            and rb_manifest.get("kb_metadata_hash") == baseline_manifest.get("kb_metadata_hash")
        )
        if not preserved:
            return {
                "status": "failed_rollback_integrity",
                "dry_run": False,
                "data_preserved": False,
            }

        if hasattr(m_col, "update_one"):
            await m_col.update_one(
                {"_id": MIGRATION_DOC_ID, "owner_token": rb_token},
                {"$set": {"status": "rolled_back_pre_traffic", "lock_active": False, "updated_at": datetime.now(timezone.utc)}},
            )
        rb_finalized = True

        return {
            "status": "ok",
            "dry_run": False,
            "data_preserved": True,
            "dropped_indexes": dropped_indexes,
            "post_rollback_counts": rb_manifest["counts"],
            "post_rollback_content_hashes": rb_manifest["content_hashes"],
        }
    finally:
        if not rb_finalized and hasattr(m_col, "update_one"):
            try:
                await m_col.update_one(
                    {"_id": MIGRATION_DOC_ID, "owner_token": rb_token},
                    {"$set": {"lock_active": False, "updated_at": datetime.now(timezone.utc)}},
                )
            except Exception:
                logger.warning("Failed to release M-03 rollback lock cleanly.")


def _main() -> int:
    parser = argparse.ArgumentParser(
        description="M-03 additive immutable identity & multi-KB migration (stopped legacy writers required)"
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Inspect anomalies and planned updates without writes (default)")
    mode.add_argument("--apply", action="store_true", help="Apply additive migration, write fences, and mandatory indexes")
    mode.add_argument(
        "--rollback-pre-traffic",
        action="store_true",
        help="Safely roll back a pre-traffic migration cleanly (add --apply-rollback to execute mutations)",
    )
    parser.add_argument("--resume", action="store_true", help="Resume an interrupted M-03 migration")
    parser.add_argument(
        "--force-recover-lock",
        action="store_true",
        help="Explicit offline recovery: clear a stale active lock only after confirming no prior runner is alive",
    )
    parser.add_argument(
        "--expected-owner-token",
        default=None,
        help="Expected owner_token CAS for offline lock recovery",
    )
    parser.add_argument(
        "--apply-rollback",
        action="store_true",
        help="Execute mutations during --rollback-pre-traffic (otherwise dry-run)",
    )
    parser.add_argument(
        "--include-quarantined",
        action="store_true",
        help="Allow assigning user_id to quarantined ambiguous_mixed_auth accounts (account remains 403 locked)",
    )
    parser.add_argument(
        "--skip-write-fence",
        action="store_true",
        help="Skip MongoDB collMod $jsonSchema write fence installation",
    )
    args = parser.parse_args()
    if args.rollback_pre_traffic:
        result = asyncio.run(
            rollback_m03_pre_traffic(
                dry_run=not args.apply_rollback,
                force_recover_lock=args.force_recover_lock,
                expected_owner_token=args.expected_owner_token,
            )
        )
    else:
        result = asyncio.run(
            run_m03_identity_migration(
                dry_run=not args.apply,
                resume=args.resume,
                force_recover_lock=args.force_recover_lock,
                expected_owner_token=args.expected_owner_token,
                include_quarantined=args.include_quarantined,
                skip_write_fence=args.skip_write_fence,
            )
        )
    print(json.dumps(result, indent=2, default=str))
    return 0 if result["status"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(_main())
