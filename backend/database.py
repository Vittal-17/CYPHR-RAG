from dataclasses import dataclass
from functools import lru_cache

from config import MongoSettings, get_motor_client_options, load_environment
import logging
import re
import uuid
from datetime import datetime, timezone
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.errors import DuplicateKeyError
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

logger = logging.getLogger(__name__)
DOCUMENT_REGISTRY_MIGRATION = "m04_document_registry"


@dataclass
class IndexReadiness:
    m01: str = "uninitialized"
    m03: str = "uninitialized"


class MongoStore:
    """Own the MongoDB client, collection handles and index readiness for an app."""

    def __init__(self, settings: MongoSettings):
        if settings.collection_name == "freellm_quota":
            raise ValueError("The chunk collection cannot be named freellm_quota.")
        if settings.collection_name == "document_registry":
            raise ValueError("The chunk collection cannot be named document_registry.")
        self.settings = settings
        self.client = AsyncIOMotorClient(settings.uri, **settings.options)
        self.db = self.client[settings.db_name]
        durable = WriteConcern(w="majority")
        self.collection = self.db.get_collection(settings.collection_name, write_concern=durable)
        self.document_registry = self.db.get_collection("document_registry", write_concern=durable)
        self.registry_cutover = False
        self.users_collection = self.db["users"]
        self.knowledge_bases_collection = self.db.get_collection("knowledge_bases", write_concern=durable)
        self.chats_collection = self.db.get_collection(
            "chats", write_concern=durable, read_concern=ReadConcern("majority"),
        )
        self.sessions_collection = self.db["sessions"]
        self.oauth_exchanges_collection = self.db["oauth_exchanges"]
        self.migration_state_collection = self.db.get_collection("migration_state", write_concern=durable)
        self.readiness = IndexReadiness()

    async def check_connection(self):
        await check_db_connection(self.client)

    async def ensure_indexes(self):
        result = await ensure_m01_indexes(store=self)
        await ensure_document_registry_indexes(self.document_registry)
        await ensure_chat_turn_index(self.chats_collection)
        self.registry_cutover = await self.document_registry_migrated()
        return result

    async def document_registry_migrated(self):
        return bool(await self.migration_state_collection.find_one(
            {"_id": DOCUMENT_REGISTRY_MIGRATION, "status": "completed"}, {"_id": 1},
        ))

    def close(self):
        self.client.close()


@lru_cache(maxsize=1)
def standalone_store() -> MongoStore:
    """Compatibility entry point for CLI callers without a FastAPI lifespan."""
    load_environment()
    return MongoStore(MongoSettings.from_env())


def __getattr__(name):
    if name in {"client", "db", "collection", "users_collection", "knowledge_bases_collection",
                "chats_collection", "sessions_collection", "oauth_exchanges_collection",
                "migration_state_collection", "document_registry"}:
        return getattr(standalone_store(), name)
    fields = {"MONGODB_URI": "uri", "DB_NAME": "db_name", "COLLECTION_NAME": "collection_name"}
    if name in fields:
        return getattr(standalone_store().settings, fields[name])
    raise AttributeError(name)


async def ensure_document_registry_indexes(registry):
    await registry.create_index("doc_id", unique=True, name="uniq_registry_doc_id")
    await registry.create_index(
        [("user_id", 1), ("kb_id", 1), ("sha256", 1)],
        unique=True, partialFilterExpression={"sha256": {"$type": "string"}},
        name="uniq_registry_scoped_content",
    )
    await registry.create_index(
        [("user_id", 1), ("kb_id", 1), ("status", 1), ("filename", 1)],
        name="registry_scope_status_filename",
    )


async def ensure_chat_turn_index(chats):
    await chats.create_index(
        [("user_id", 1), ("kb_id", 1), ("turn_receipts.key", 1)],
        unique=True, partialFilterExpression={"turn_receipts.key": {"$exists": True}},
        name="uniq_chat_turn_key_in_kb",
    )


async def check_db_connection(client=None):
    target = client if client is not None else standalone_store().client
    try:
        await target.admin.command("ping")
        logger.info("Successfully connected to MongoDB Atlas!")
    except Exception as exc:
        logger.exception("Error connecting to MongoDB Atlas")
        raise RuntimeError("FATAL: Could not connect to MongoDB") from exc


M01_INDEX_STATUS = "uninitialized"
M03_INDEX_STATUS = "uninitialized"


VALID_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$"
_VALID_ID_RE = re.compile(VALID_ID_PATTERN)
_ID_FIELDS = frozenset({"user_id", "kb_id", "chat_id", "doc_id", "chunk_id", "sid", "code_hash"})


def _is_nonempty_str(val) -> bool:
    return isinstance(val, str) and bool(val.strip())


def is_valid_id(val) -> bool:
    """Return True if val is a strict opaque identifier without whitespace, path, or email characters."""
    return isinstance(val, str) and bool(_VALID_ID_RE.fullmatch(val))


async def ensure_default_kb(
    user_id: str,
    kbs_col=None,
    *,
    default_kb_id: str | None = None,
) -> dict:
    """
    Concurrency-safe provisioning of a user's single Default knowledge base.
    Relies on uniq_kb_user_default (user_id, is_default=True) to prevent duplicate default KBs.
    """
    if not is_valid_id(user_id):
        raise ValueError("user_id must be a valid non-empty identifier")
    if default_kb_id is not None and not is_valid_id(default_kb_id):
        raise ValueError("default_kb_id must be a valid non-empty identifier")
    clean_uid = user_id
    target = kbs_col if kbs_col is not None else standalone_store().knowledge_bases_collection

    existing = await target.find_one({"user_id": clean_uid, "is_default": True})
    if existing:
        return existing

    now = datetime.now(timezone.utc)
    kb_doc = {
        "kb_id": default_kb_id if default_kb_id is not None else str(uuid.uuid4()),
        "user_id": clean_uid,
        "name": "Default",
        "name_canonical": "default",
        "is_default": True,
        "status": "active",
        "created_at": now,
        "updated_at": now,
    }
    try:
        await target.insert_one(kb_doc)
        return kb_doc
    except DuplicateKeyError:
        existing = await target.find_one({"user_id": clean_uid, "is_default": True})
        if existing:
            return existing
        raise RuntimeError(
            "Knowledge base provisioning conflict: Default KB constraint violated without an active default record."
        ) from None


async def _find_duplicates(target, field: str) -> list:
    pipeline = [
        {"$match": {field: {"$type": "string"}}},
        {"$group": {"_id": f"${field}", "count": {"$sum": 1}}},
        {"$match": {"count": {"$gt": 1}}},
        {"$limit": 5},
    ]
    return await target.aggregate(pipeline).to_list(length=5)


async def ensure_m01_indexes(users_col=None, *, store: MongoStore | None = None) -> dict:
    """
    Idempotently ensure mandatory unique identity indexes for M-01.
    When called with default users_col=None, also verifies M-02 and M-03 indexes.
    Fails closed (raises RuntimeError) if duplicate canonical emails or conflicts exist.
    """
    global M01_INDEX_STATUS, M03_INDEX_STATUS
    target = users_col if users_col is not None else (store or standalone_store()).users_collection
    result = {"email_unique": False, "google_provider_unique": False, "github_provider_unique": False}
    try:
        if hasattr(target, "aggregate"):
            pipeline = [
                {"$match": {"email": {"$type": "string"}}},
                {"$project": {"canonical_email": {"$toLower": {"$trim": {"input": "$email"}}}}},
                {"$group": {"_id": "$canonical_email", "count": {"$sum": 1}}},
                {"$match": {"count": {"$gt": 1}}},
                {"$limit": 10},
            ]
            cursor = target.aggregate(pipeline)
            dups = await cursor.to_list(length=10)
            if dups:
                raise RuntimeError(
                    f"FATAL: {len(dups)} duplicate canonical email(s) detected in users collection. "
                    "Run backend/migrations/m01_identity_migration.py before starting."
                )

            non_canon_pipeline = [
                {"$match": {"email": {"$type": "string"}}},
                {"$project": {"email": 1, "canonical_email": {"$toLower": {"$trim": {"input": "$email"}}}}},
                {"$match": {"$expr": {"$ne": ["$email", "$canonical_email"]}}},
                {"$limit": 1},
            ]
            non_canon_cursor = target.aggregate(non_canon_pipeline)
            non_canon = await non_canon_cursor.to_list(length=1)
            if non_canon:
                raise RuntimeError(
                    "FATAL: Non-canonical legacy email(s) detected in users collection. "
                    "Run backend/migrations/m01_identity_migration.py --apply before starting."
                )

            # Fail closed on duplicate provider identities spanning legacy and current schemas
            for provider in ("google", "github"):
                pid_owners: dict[str, set] = {}
                cursor = target.find(
                    {
                        "$or": [
                            {f"oauth_providers.{provider}": {"$type": "string"}},
                            {"auth_provider": provider, "provider_id": {"$type": "string"}},
                        ]
                    }
                )
                for doc in await cursor.to_list(length=None):
                    doc_id = str(doc.get("_id"))
                    oauth_map = doc.get("oauth_providers")
                    if isinstance(oauth_map, dict) and isinstance(oauth_map.get(provider), str):
                        pid = oauth_map[provider].strip()
                        if pid:
                            pid_owners.setdefault(pid, set()).add(doc_id)
                    if doc.get("auth_provider") == provider and isinstance(doc.get("provider_id"), str):
                        pid = doc["provider_id"].strip()
                        if pid:
                            pid_owners.setdefault(pid, set()).add(doc_id)
                if any(len(owners) > 1 for owners in pid_owners.values()):
                    raise RuntimeError(
                        f"FATAL: Cross-schema duplicate {provider} provider identity detected in users collection. "
                        "Run backend/migrations/m01_identity_migration.py before starting."
                    )

        await target.create_index("email", unique=True, name="uniq_users_email")
        result["email_unique"] = True

        for provider in ("google", "github"):
            field = f"oauth_providers.{provider}"
            await target.create_index(
                field,
                unique=True,
                name=f"uniq_users_oauth_{provider}",
                partialFilterExpression={field: {"$type": "string"}},
            )
            result[f"{provider}_provider_unique"] = True

        if store is None:
            M01_INDEX_STATUS = "ready"
        else:
            store.readiness.m01 = "ready"
        if users_col is None:
            m03_res = await ensure_m03_indexes(store=store)
            result.update(m03_res)
        return result
    except Exception as exc:
        if store is None:
            M01_INDEX_STATUS = "failed"
        else:
            store.readiness.m01 = "failed"
        if store is None:
            M03_INDEX_STATUS = "failed"
        else:
            store.readiness.m03 = "failed"
        logger.error("FATAL: Mandatory M-01 identity index verification failed: %s", exc)
        raise RuntimeError(f"Mandatory M-01 identity index verification failed: {exc}") from exc


async def ensure_m02_indexes(sessions_col=None, oauth_exchanges_col=None) -> dict:
    """
    Idempotently ensure mandatory session and OAuth exchange indexes for M-02/M-03.
    """
    s_col = sessions_col if sessions_col is not None else standalone_store().sessions_collection
    e_col = oauth_exchanges_col if oauth_exchanges_col is not None else standalone_store().oauth_exchanges_collection
    result = {
        "sessions_sid_unique": False,
        "sessions_user_id": False,
        "sessions_ttl": False,
        "oauth_exchanges_code_hash_unique": False,
        "oauth_exchanges_user_id": False,
        "oauth_exchanges_ttl": False,
    }
    await s_col.create_index("sid", unique=True, name="uniq_sessions_sid")
    result["sessions_sid_unique"] = True
    await s_col.create_index("user_id", name="idx_sessions_user_id")
    result["sessions_user_id"] = True
    await s_col.create_index("expires_at", expireAfterSeconds=0, name="ttl_sessions_expires_at")
    result["sessions_ttl"] = True

    await e_col.create_index("code_hash", unique=True, name="uniq_oauth_exchanges_code_hash")
    result["oauth_exchanges_code_hash_unique"] = True
    await e_col.create_index("user_id", name="idx_oauth_exchanges_user_id")
    result["oauth_exchanges_user_id"] = True
    await e_col.create_index("expires_at", expireAfterSeconds=0, name="ttl_oauth_exchanges_expires_at")
    result["oauth_exchanges_ttl"] = True
    return result


async def _fail_if_missing_or_blank(col, required_fields: tuple[str, ...], col_label: str) -> None:
    if not hasattr(col, "find_one"):
        return
    or_clauses = []
    for field in required_fields:
        or_clauses.append({field: {"$exists": False}})
        or_clauses.append({field: None})
        or_clauses.append({field: ""})
        or_clauses.append({field: {"$not": {"$type": "string"}}})
    bad = await col.find_one({"$or": or_clauses}, {"_id": 1})
    if bad:
        raise RuntimeError(
            f"FATAL: Unmigrated record(s) missing required immutable identity field(s) {required_fields} in {col_label}. "
            "Run backend/migrations/m03_identity_migration.py --apply before starting."
        )
    if hasattr(col, "aggregate"):
        for field in required_fields:
            if field in _ID_FIELDS:
                invalid_ids = await col.aggregate(
                    [
                        {"$match": {field: {"$type": "string", "$not": {"$regex": VALID_ID_PATTERN}}}},
                        {"$project": {"_id": 1}},
                        {"$limit": 1},
                    ]
                ).to_list(length=1)
                if invalid_ids:
                    raise RuntimeError(
                        f"FATAL: Malformed immutable identifier '{field}' detected in {col_label}. "
                        "Run backend/migrations/m03_identity_migration.py --dry-run to inspect anomalies."
                    )
            else:
                blank_vals = await col.aggregate(
                    [
                        {"$match": {field: {"$type": "string", "$regex": r"^\s+$"}}},
                        {"$project": {"_id": 1}},
                        {"$limit": 1},
                    ]
                ).to_list(length=1)
                if blank_vals:
                    raise RuntimeError(
                        f"FATAL: Blank string field '{field}' detected in {col_label}."
                    )


async def ensure_m03_indexes(
    *,
    users_col=None,
    kbs_col=None,
    sessions_col=None,
    oauth_exchanges_col=None,
    chats_col=None,
    docs_col=None,
    migration_col=None,
    expected_migration_owner: str | None = None,
    store: MongoStore | None = None,
) -> dict:
    """
    Idempotently verify M-03 immutable identity invariants and enforce unique/compound DB indexes.
    Fails closed (sets M03_INDEX_STATUS='failed' and raises RuntimeError) on any legacy or conflicting records.
    """
    global M03_INDEX_STATUS
    u_col = users_col if users_col is not None else (store or standalone_store()).users_collection
    kb_col = kbs_col if kbs_col is not None else (store or standalone_store()).knowledge_bases_collection
    s_col = sessions_col if sessions_col is not None else (store or standalone_store()).sessions_collection
    e_col = oauth_exchanges_col if oauth_exchanges_col is not None else (store or standalone_store()).oauth_exchanges_collection
    c_col = chats_col if chats_col is not None else (store or standalone_store()).chats_collection
    d_col = docs_col if docs_col is not None else (store or standalone_store()).collection
    m_col = migration_col if migration_col is not None else (store or standalone_store()).migration_state_collection

    result = {
        "users_user_id_unique": False,
        "kb_id_unique": False,
        "kb_user_default_unique": False,
        "kb_user_name_unique": False,
        "kb_user_name_canonical_unique": False,
        "kb_user_created": False,
        "chats_chat_id_unique": False,
        "chats_user_created": False,
        "chats_user_kb_created": False,
        "chunks_chunk_id_unique": False,
        "chunks_user_kb_doc": False,
        "chunks_user_kb_filename": False,
    }
    try:
        if hasattr(m_col, "find_one"):
            mig_state = await m_col.find_one({"_id": "m03_identity_migration"})
            if mig_state:
                m_status = mig_state.get("status")
                if m_status in ("running", "rolling_back", "failed", "failed_integrity"):
                    raise RuntimeError(
                        f"FATAL: M-03 migration state is '{m_status}'. "
                        "Complete or recover migration before starting."
                    )
                if m_status == "verifying_indexes":
                    if (
                        not expected_migration_owner
                        or mig_state.get("owner_token") != expected_migration_owner
                        or mig_state.get("lock_active") is not True
                    ):
                        raise RuntimeError(
                            "FATAL: M-03 migration state is 'verifying_indexes'. "
                            "Complete or recover migration before starting."
                        )

        # Pre-index completeness & uniqueness checks (fail closed before creating indexes)
        await _fail_if_missing_or_blank(u_col, ("user_id",), "users")
        await _fail_if_missing_or_blank(kb_col, ("kb_id", "user_id", "name"), "knowledge_bases")
        await _fail_if_missing_or_blank(s_col, ("sid", "user_id"), "sessions")
        await _fail_if_missing_or_blank(e_col, ("code_hash", "user_id"), "oauth_exchanges")
        await _fail_if_missing_or_blank(c_col, ("chat_id", "user_id", "kb_id"), "chats")
        await _fail_if_missing_or_blank(d_col, ("chunk_id", "doc_id", "user_id", "kb_id", "filename"), "documents")

        for col, field, label in (
            (u_col, "user_id", "users"),
            (kb_col, "kb_id", "knowledge_bases"),
            (s_col, "sid", "sessions"),
            (e_col, "code_hash", "oauth_exchanges"),
            (c_col, "chat_id", "chats"),
            (d_col, "chunk_id", "documents"),
        ):
            if hasattr(col, "aggregate") and await _find_duplicates(col, field):
                raise RuntimeError(f"FATAL: Duplicate {field} detected in {label} collection.")

        # Check duplicate default KBs or duplicate KB names per user before creating compound unique indexes
        if hasattr(kb_col, "aggregate"):
            dup_defaults = await kb_col.aggregate(
                [
                    {"$match": {"is_default": True}},
                    {"$group": {"_id": "$user_id", "count": {"$sum": 1}}},
                    {"$match": {"count": {"$gt": 1}}},
                    {"$limit": 5},
                ]
            ).to_list(length=5)
            if dup_defaults:
                raise RuntimeError("FATAL: Multiple Default knowledge bases detected for the same user_id.")

            dup_kb_names = await kb_col.aggregate(
                [
                    {"$group": {"_id": {"user_id": "$user_id", "name": "$name"}, "count": {"$sum": 1}}},
                    {"$match": {"count": {"$gt": 1}}},
                    {"$limit": 5},
                ]
            ).to_list(length=5)
            if dup_kb_names:
                raise RuntimeError("FATAL: Duplicate knowledge base name detected for the same user_id.")

            dup_kb_canon = await kb_col.aggregate(
                [
                    {"$match": {"name_canonical": {"$type": "string"}}},
                    {"$group": {"_id": {"user_id": "$user_id", "name_canonical": "$name_canonical"}, "count": {"$sum": 1}}},
                    {"$match": {"count": {"$gt": 1}}},
                    {"$limit": 5},
                ]
            ).to_list(length=5)
            if dup_kb_canon:
                raise RuntimeError("FATAL: Duplicate canonical knowledge base name detected for the same user_id.")

        m02_res = await ensure_m02_indexes(s_col, e_col)
        result.update(m02_res)

        # Users immutable identity index
        await u_col.create_index("user_id", unique=True, name="uniq_users_user_id")
        result["users_user_id_unique"] = True

        # Knowledge bases indexes
        await kb_col.create_index("kb_id", unique=True, name="uniq_kb_id")
        result["kb_id_unique"] = True
        await kb_col.create_index(
            [("user_id", 1), ("is_default", 1)],
            unique=True,
            name="uniq_kb_user_default",
            partialFilterExpression={"is_default": True},
        )
        result["kb_user_default_unique"] = True
        await kb_col.create_index([("user_id", 1), ("name", 1)], unique=True, name="uniq_kb_user_name")
        result["kb_user_name_unique"] = True
        await kb_col.create_index(
            [("user_id", 1), ("name_canonical", 1)],
            unique=True,
            name="uniq_kb_user_name_canonical",
            partialFilterExpression={"name_canonical": {"$type": "string"}},
        )
        result["kb_user_name_canonical_unique"] = True
        await kb_col.create_index([("user_id", 1), ("created_at", 1)], name="idx_kb_user_created")
        result["kb_user_created"] = True

        # Chats indexes
        await c_col.create_index("chat_id", unique=True, name="uniq_chats_chat_id")
        result["chats_chat_id_unique"] = True
        await c_col.create_index([("user_id", 1), ("created_at", -1)], name="idx_chats_user_created")
        result["chats_user_created"] = True
        await c_col.create_index(
            [("user_id", 1), ("kb_id", 1), ("created_at", -1)],
            name="idx_chats_user_kb_created",
        )
        result["chats_user_kb_created"] = True

        # Chunks / documents indexes
        await d_col.create_index("chunk_id", unique=True, name="uniq_chunks_chunk_id")
        result["chunks_chunk_id_unique"] = True
        await d_col.create_index(
            [("user_id", 1), ("kb_id", 1), ("doc_id", 1)],
            name="idx_chunks_user_kb_doc",
        )
        result["chunks_user_kb_doc"] = True
        await d_col.create_index(
            [("user_id", 1), ("kb_id", 1), ("filename", 1)],
            name="idx_chunks_user_kb_filename",
        )
        result["chunks_user_kb_filename"] = True

        if store is None:
            M03_INDEX_STATUS = "ready"
        else:
            store.readiness.m03 = "ready"
        return result
    except Exception as exc:
        if store is None:
            M03_INDEX_STATUS = "failed"
        else:
            store.readiness.m03 = "failed"
        logger.error("FATAL: Mandatory M-03 identity/KB index verification failed: %s", exc)
        raise RuntimeError(f"Mandatory M-03 identity/KB index verification failed: {exc}") from exc


async def ensure_indexes() -> dict:
    """Idempotently verify and create all mandatory M-01, M-02, and M-03 database indexes."""
    return await ensure_m01_indexes()
