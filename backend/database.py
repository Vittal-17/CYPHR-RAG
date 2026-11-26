import config
import os
import logging
from motor.motor_asyncio import AsyncIOMotorClient

logger = logging.getLogger(__name__)


MONGODB_URI = os.getenv("MONGODB_URI")
if not MONGODB_URI:
    raise ValueError("FATAL: MONGODB_URI environment variable is not set!")
DB_NAME = os.getenv("MONGODB_DB_NAME", "vault_ai")
COLLECTION_NAME = os.getenv("MONGODB_COLLECTION_NAME", "documents")

client = AsyncIOMotorClient(MONGODB_URI)
db = client[DB_NAME]
collection = db[COLLECTION_NAME]
users_collection = db["users"]
chats_collection = db["chats"]
sessions_collection = db["sessions"]
oauth_exchanges_collection = db["oauth_exchanges"]

async def check_db_connection():
    try:
        await client.admin.command('ping')
        logger.info("Successfully connected to MongoDB Atlas!")
    except Exception as e:
        logger.exception("Error connecting to MongoDB Atlas")
        raise RuntimeError("FATAL: Could not connect to MongoDB") from e


M01_INDEX_STATUS = "uninitialized"


async def ensure_m01_indexes(users_col=None) -> dict:
    """
    Idempotently ensure mandatory unique identity indexes for M-01.
    Fails closed (raises RuntimeError) if duplicate canonical emails exist or index creation fails.
    """
    global M01_INDEX_STATUS
    target = users_col if users_col is not None else users_collection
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
                M01_INDEX_STATUS = "failed"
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
                M01_INDEX_STATUS = "failed"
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
                    M01_INDEX_STATUS = "failed"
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

        if users_col is None:
            await ensure_m02_indexes()

        M01_INDEX_STATUS = "ready"
        return result
    except Exception as exc:
        M01_INDEX_STATUS = "failed"
        logger.error("FATAL: Mandatory M-01 identity index verification failed: %s", exc)
        raise RuntimeError(f"Mandatory M-01 identity index verification failed: {exc}") from exc


async def ensure_m02_indexes(sessions_col=None, oauth_exchanges_col=None) -> dict:
    """
    Idempotently ensure mandatory session and OAuth exchange indexes for M-02.
    """
    s_col = sessions_col if sessions_col is not None else sessions_collection
    e_col = oauth_exchanges_col if oauth_exchanges_col is not None else oauth_exchanges_collection
    result = {
        "sessions_sid_unique": False,
        "sessions_user_email": False,
        "sessions_ttl": False,
        "oauth_exchanges_code_hash_unique": False,
        "oauth_exchanges_ttl": False,
    }
    await s_col.create_index("sid", unique=True, name="uniq_sessions_sid")
    result["sessions_sid_unique"] = True
    await s_col.create_index("user_email", name="idx_sessions_user_email")
    result["sessions_user_email"] = True
    await s_col.create_index("expires_at", expireAfterSeconds=0, name="ttl_sessions_expires_at")
    result["sessions_ttl"] = True

    await e_col.create_index("code_hash", unique=True, name="uniq_oauth_exchanges_code_hash")
    result["oauth_exchanges_code_hash_unique"] = True
    await e_col.create_index("expires_at", expireAfterSeconds=0, name="ttl_oauth_exchanges_expires_at")
    result["oauth_exchanges_ttl"] = True
    return result
