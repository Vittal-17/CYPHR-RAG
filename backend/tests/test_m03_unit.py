"""Isolated M-03 unit tests for immutable identity, multi-KB API isolation, Motor bounds, and Atlas tooling."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from pymongo.errors import DuplicateKeyError, OperationFailure

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

_ENV_OVERRIDES = {
    "MONGODB_URI": "mongodb://127.0.0.1:27028/cyphr_m03_unit",
    "MONGODB_DB_NAME": "cyphr_m03_unit",
    "MONGODB_COLLECTION_NAME": "documents",
    "JWT_SECRET_KEY": "m03-unit-test-secret-key-at-least-32-chars",
    "CSRF_SECRET": "m03-unit-test-csrf-secret-key-at-least-32-chars",
    "ENVIRONMENT": "development",
    "FRONTEND_URL": "http://localhost:5173",
    "BACKEND_URL": "http://localhost:8000",
    "GOOGLE_CLIENT_ID": "test-google-client-id",
    "GOOGLE_CLIENT_SECRET": "test-google-client-secret",
    "GITHUB_CLIENT_ID": "test-github-client-id",
    "GITHUB_CLIENT_SECRET": "test-github-client-secret",
}
_PRIOR_ENV = {k: os.environ.get(k) for k in _ENV_OVERRIDES}

try:
    with patch("dotenv.load_dotenv", return_value=False):
        os.environ.update(_ENV_OVERRIDES)
        import auth  # noqa: E402
        import database  # noqa: E402
        from app.core.dependencies import get_current_user
        from tests.app_support import make_test_app

        app = make_test_app()
        runtime = app.state.runtime
        import services  # noqa: E402
        from infra.atlas import provision_vector_index as pvi  # noqa: E402
finally:
    for _k, _prev in _PRIOR_ENV.items():
        if _prev is None:
            os.environ.pop(_k, None)
        else:
            os.environ[_k] = _prev


@pytest.fixture(autouse=True)
def _restore_index_state():
    orig_m01 = database.M01_INDEX_STATUS
    orig_m03 = database.M03_INDEX_STATUS
    database.M01_INDEX_STATUS = "ready"
    database.M03_INDEX_STATUS = "ready"
    try:
        yield
    finally:
        database.M01_INDEX_STATUS = orig_m01
        database.M03_INDEX_STATUS = orig_m03
        app.dependency_overrides = {}
        runtime.mongo.readiness.m03 = "ready"


class _EmptyCursor:
    def __init__(self, docs=None):
        self._docs = list(docs or [])

    def sort(self, *args, **kwargs):
        return self

    async def to_list(self, length=None):
        return self._docs if length is None else self._docs[:length]


def _matches_query(doc: dict, query: dict) -> bool:
    for k, v in (query or {}).items():
        if k == "$or":
            if not any(_matches_query(doc, clause) for clause in v):
                return False
            continue
        if isinstance(v, dict):
            if "$exists" in v:
                exists = k in doc
                if exists != bool(v["$exists"]):
                    return False
            elif "$in" in v:
                if doc.get(k) not in v["$in"]:
                    return False
            elif "$ne" in v:
                if doc.get(k) == v["$ne"]:
                    return False
            elif "$not" in v and isinstance(v["$not"], dict) and "$type" in v["$not"]:
                if v["$not"]["$type"] == "string" and isinstance(doc.get(k), str):
                    return False
            else:
                if doc.get(k) != v:
                    return False
        elif doc.get(k) != v:
            return False
    return True


class _StrictM03Collection:
    """In-memory collection supporting index inspection & empty-field checks for unit fail-closed tests."""

    def __init__(self, docs=None):
        self.docs = [dict(d) for d in (docs or [])]
        self.indexes = []

    async def find_one(self, query=None, projection=None):
        for d in self.docs:
            if _matches_query(d, query or {}):
                return dict(d)
        return None

    async def insert_one(self, doc):
        self.docs.append(dict(doc))
        return SimpleNamespace(inserted_id=len(self.docs))

    async def create_index(self, keys, **kwargs):
        self.indexes.append((keys, kwargs))
        return kwargs.get("name", "idx")

    def aggregate(self, pipeline):
        return _EmptyCursor([])

    def find(self, query=None, projection=None):
        return _EmptyCursor(self.docs)


def _csrf_headers(client: TestClient, *, origin: str = "http://localhost:5173") -> dict[str, str]:
    res = client.get("/api/csrf", headers={"Origin": origin})
    assert res.status_code == 200
    token = res.json()["csrf_token"]
    return {"X-CSRF-Token": token, "Origin": origin}


# ---------------------------------------------------------------------------
# Motor Client Timeout Bounds
# ---------------------------------------------------------------------------


def test_motor_client_options_defaults_and_overrides():
    with patch.dict(os.environ, {}, clear=False):
        for k in (
            "MONGO_SERVER_SELECTION_TIMEOUT_MS",
            "MONGO_CONNECT_TIMEOUT_MS",
            "MONGO_SOCKET_TIMEOUT_MS",
            "MONGO_MAX_POOL_SIZE",
        ):
            os.environ.pop(k, None)
        opts = database.get_motor_client_options()
        assert opts == {
            "serverSelectionTimeoutMS": 5000,
            "connectTimeoutMS": 10000,
            "socketTimeoutMS": 15000,
            "maxPoolSize": 50,
        }

    with patch.dict(
        os.environ,
        {
            "MONGO_SERVER_SELECTION_TIMEOUT_MS": "3000",
            "MONGO_CONNECT_TIMEOUT_MS": "7000",
            "MONGO_SOCKET_TIMEOUT_MS": "12000",
            "MONGO_MAX_POOL_SIZE": "25",
        },
        clear=False,
    ):
        opts = database.get_motor_client_options()
        assert opts["serverSelectionTimeoutMS"] == 3000
        assert opts["connectTimeoutMS"] == 7000
        assert opts["socketTimeoutMS"] == 12000
        assert opts["maxPoolSize"] == 25


@pytest.mark.parametrize("bad_value", ["0", "-10", "not-an-int"])
def test_motor_client_options_rejects_invalid_values(bad_value: str):
    with patch.dict(os.environ, {"MONGO_SOCKET_TIMEOUT_MS": bad_value}, clear=False):
        with pytest.raises(ValueError, match="MONGO_SOCKET_TIMEOUT_MS"):
            database.get_motor_client_options()


# ---------------------------------------------------------------------------
# Default KB Provisioning & Fail-Closed Index Prechecks
# ---------------------------------------------------------------------------


def test_ensure_default_kb_rejects_blank_user_id():
    async def _run():
        col = _StrictM03Collection()
        for bad in ("", "   ", None):
            with pytest.raises(ValueError, match="user_id"):
                await database.ensure_default_kb(bad, kbs_col=col)  # type: ignore[arg-type]

    asyncio.run(_run())


def test_ensure_default_kb_recovers_on_duplicate_key_race():
    async def _run():
        existing_kb = {
            "kb_id": "kb-winner",
            "user_id": "usr-race",
            "name": "Default",
            "name_canonical": "default",
            "is_default": True,
        }
        col = MagicMock()
        col.find_one = AsyncMock(side_effect=[None, existing_kb])
        col.insert_one = AsyncMock(side_effect=DuplicateKeyError("E11000 duplicate key"))

        resolved = await database.ensure_default_kb("usr-race", kbs_col=col)
        assert resolved["kb_id"] == "kb-winner"
        assert resolved["user_id"] == "usr-race"
        assert resolved["is_default"] is True
        assert col.find_one.await_count == 2

    asyncio.run(_run())


def test_ensure_m03_indexes_fails_closed_on_migration_running_or_failed():
    async def _run():
        for bad_status in ("running", "failed", "failed_integrity"):
            mig_col = _StrictM03Collection([{"_id": "m03_identity_migration", "status": bad_status}])
            with pytest.raises(RuntimeError, match="migration state"):
                await database.ensure_m03_indexes(
                    users_col=_StrictM03Collection(),
                    kbs_col=_StrictM03Collection(),
                    sessions_col=_StrictM03Collection(),
                    oauth_exchanges_col=_StrictM03Collection(),
                    chats_col=_StrictM03Collection(),
                    docs_col=_StrictM03Collection(),
                    migration_col=mig_col,
                )
            assert database.M03_INDEX_STATUS == "failed"

    asyncio.run(_run())


def test_ensure_m03_indexes_fails_closed_on_missing_immutable_fields():
    async def _run():
        # Legacy chunk missing doc_id / chunk_id / kb_id / user_id must block startup
        bad_docs = _StrictM03Collection([{"user_email": "alice@example.com", "filename": "legacy.pdf"}])
        with pytest.raises(RuntimeError, match="missing required immutable identity field"):
            await database.ensure_m03_indexes(
                users_col=_StrictM03Collection(),
                kbs_col=_StrictM03Collection(),
                sessions_col=_StrictM03Collection(),
                oauth_exchanges_col=_StrictM03Collection(),
                chats_col=_StrictM03Collection(),
                docs_col=bad_docs,
                migration_col=_StrictM03Collection(),
            )
        assert database.M03_INDEX_STATUS == "failed"

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Atlas Vector Index Spec & Provisioning CLI
# ---------------------------------------------------------------------------


def test_atlas_vector_index_spec_validates_required_filters():
    spec = pvi.load_vector_index_spec()
    assert spec["name"] == "vector_index"
    assert spec["type"] == "vectorSearch"
    assert spec["collectionName"] == "documents"
    pvi.validate_vector_index_spec(spec, expected_dimensions=768)

    with pytest.raises(ValueError, match="dimensions"):
        pvi.validate_vector_index_spec(spec, expected_dimensions=1024)

    # Removing any mandatory isolation or provenance filter must fail validation
    broken = json.loads(json.dumps(spec))
    broken["definition"]["fields"] = [
        f for f in broken["definition"]["fields"] if f.get("path") != "kb_id"
    ]
    with pytest.raises(ValueError, match="kb_id"):
        pvi.validate_vector_index_spec(broken)


def test_atlas_definitions_match_order_insensitive_and_detects_drift():
    spec = pvi.load_vector_index_spec()
    target = spec["definition"]
    reordered = {"fields": list(reversed(target["fields"]))}
    assert pvi.definitions_match(reordered, target) is True

    drifted = {"fields": [f for f in target["fields"] if f.get("path") != "doc_id"]}
    assert pvi.definitions_match(drifted, target) is False


def test_atlas_redact_uri_hides_credentials():
    redacted = pvi._redact_uri("mongodb+srv://admin:SuperSecretPass!@cluster0.mongodb.net/vault_ai?retryWrites=true")
    assert "SuperSecretPass" not in redacted
    assert "admin" not in redacted
    assert redacted == "mongodb+srv://cluster0.mongodb.net/vault_ai"


def test_atlas_cli_validate_and_print_definition(capsys):
    rc_val = pvi.main(["--validate-only"])
    assert rc_val == 0
    val_out = json.loads(capsys.readouterr().out)
    assert val_out["status"] == "valid"
    assert val_out["dimensions"] == 768

    rc_print = pvi.main(["--print-atlas-definition"])
    assert rc_print == 0
    printed = json.loads(capsys.readouterr().out)
    paths = {f["path"] for f in printed["fields"]}
    assert {"embedding", "user_id", "kb_id", "doc_id", "embedding_provider", "embedding_model", "embedding_dimensions"} <= paths


def test_atlas_provision_dry_run_apply_and_unsupported():
    spec = pvi.load_vector_index_spec()

    def _build_client(*, existing_indexes=None, list_side_effect=None, post_apply_entry=None):
        fake_col = MagicMock()
        if list_side_effect is not None:
            fake_col.list_search_indexes.side_effect = list_side_effect
        elif post_apply_entry is not None:
            fake_col.list_search_indexes.side_effect = [
                list(existing_indexes or []),
                [post_apply_entry],
            ]
        else:
            fake_col.list_search_indexes.return_value = list(existing_indexes or [])

        fake_db = MagicMock()
        fake_db.list_collection_names.return_value = ["documents"]
        fake_db.__getitem__.return_value = fake_col

        fake_client = MagicMock()
        fake_client.admin.command.return_value = {"ok": 1}
        fake_client.__getitem__.return_value = fake_db
        return fake_client, fake_col

    # 1. Dry-run when index does not exist -> action='create', never mutates
    c_create, col_create = _build_client(existing_indexes=[])
    with patch("pymongo.MongoClient", return_value=c_create):
        res = pvi.provision_vector_index(
            uri="mongodb://127.0.0.1:27029/cyphr_m03",
            db_name="cyphr_m03",
            apply=False,
        )
    assert res["action"] == "create"
    assert res["dry_run"] is True
    col_create.create_search_index.assert_not_called()

    # 2. Apply + wait when index needs creation -> READY & queryable
    ready_entry = {
        "name": "vector_index",
        "status": "READY",
        "queryable": True,
        "latestDefinition": spec["definition"],
    }
    c_apply, col_apply = _build_client(existing_indexes=[], post_apply_entry=ready_entry)
    with patch("pymongo.MongoClient", return_value=c_apply):
        res_apply = pvi.provision_vector_index(
            uri="mongodb://127.0.0.1:27029/cyphr_m03",
            db_name="cyphr_m03",
            apply=True,
            wait=True,
        )
    assert res_apply["action"] == "create"
    assert res_apply["queryable"] is True
    assert res_apply["index_status"] == "READY"
    col_apply.create_search_index.assert_called_once()

    # 3. Drifted existing index -> apply triggers update_search_index
    drifted_entry = {
        "name": "vector_index",
        "status": "READY",
        "queryable": True,
        "latestDefinition": {"fields": [spec["definition"]["fields"][0]]},
    }
    c_upd, col_upd = _build_client(existing_indexes=[drifted_entry], post_apply_entry=ready_entry)
    with patch("pymongo.MongoClient", return_value=c_upd):
        res_upd = pvi.provision_vector_index(
            uri="mongodb://127.0.0.1:27029/cyphr_m03",
            db_name="cyphr_m03",
            apply=True,
            wait=True,
        )
    assert res_upd["action"] == "update"
    col_upd.update_search_index.assert_called_once_with("vector_index", spec["definition"])

    # 4. Unsupported standalone MongoDB returns unsupported in dry-run, exit 1 on --apply
    c_unsup, _ = _build_client(list_side_effect=OperationFailure("command listSearchIndexes not found", code=59))
    with patch("pymongo.MongoClient", return_value=c_unsup):
        rc_dry = pvi.main(["--uri", "mongodb://127.0.0.1:27028/test", "--db", "test", "--dry-run"])
    assert rc_dry == 0

    c_unsup2, _ = _build_client(list_side_effect=OperationFailure("command listSearchIndexes not found", code=59))
    with patch("pymongo.MongoClient", return_value=c_unsup2):
        rc_app = pvi.main(["--uri", "mongodb://127.0.0.1:27028/test", "--db", "test", "--apply"])
    assert rc_app == 1


# ---------------------------------------------------------------------------
# Fail-Closed Request Contracts, Maintenance Mode & Services Scoping
# ---------------------------------------------------------------------------


def test_maintenance_mode_blocks_auth_and_resources_but_keeps_health():
    client = TestClient(app)
    headers = _csrf_headers(client)
    with patch.dict(os.environ, {"MAINTENANCE_MODE": "true"}, clear=False):
        health = client.get("/health")
        assert health.status_code == 200

        res_login = client.post(
            "/api/login",
            json={"email": "user@example.com", "password": "password123"},
            headers=headers,
        )
        assert res_login.status_code == 503
        assert "maintenance mode" in res_login.json()["detail"].lower()

        token = runtime.security.create_access_token({"sub": "usr-maint", "email": "user@example.com"})
        res_me = client.get("/api/me", headers={"Authorization": f"Bearer {token}", "Origin": "http://localhost:5173"})
        assert res_me.status_code == 503


def test_m03_index_not_ready_returns_503():
    client = TestClient(app)
    runtime.mongo.readiness.m03 = "failed"
    token = runtime.security.create_access_token({"sub": "usr-idx", "email": "user@example.com"})
    res = client.get("/api/me", headers={"Authorization": f"Bearer {token}", "Origin": "http://localhost:5173"})
    assert res.status_code == 503
    assert "index verification not ready" in res.json()["detail"].lower()


def test_extra_forbid_rejects_client_supplied_ownership_fields():
    client = TestClient(app)
    headers = _csrf_headers(client)

    res_reg = client.post(
        "/api/register",
        json={
            "fullname": "Attacker",
            "email": "attacker@example.com",
            "password": "securepassword123",
            "user_id": "victim-uid",
        },
        headers=headers,
    )
    assert res_reg.status_code == 422

    res_login = client.post(
        "/api/login",
        json={
            "email": "attacker@example.com",
            "password": "securepassword123",
            "user_id": "victim-uid",
        },
        headers=headers,
    )
    assert res_login.status_code == 422

    app.dependency_overrides[get_current_user] = lambda: {
        "user_id": "usr-alice",
        "email": "alice@example.com",
        "fullname": "Alice",
    }

    res_kb = client.post(
        "/api/kbs",
        json={"name": "Work", "user_id": "usr-bob", "is_default": True},
        headers=headers,
    )
    assert res_kb.status_code == 422

    res_new_chat = client.post(
        "/api/chats/new",
        json={"kb_id": "kb-alice", "user_email": "bob@example.com"},
        headers=headers,
    )
    assert res_new_chat.status_code == 422

    res_chat = client.post(
        "/chat",
        json={"message": "hello", "user_id": "usr-bob"},
        headers=headers,
    )
    assert res_chat.status_code == 422


def test_legacy_email_sub_jwt_never_falls_back_to_email():
    client = TestClient(app)
    legacy_email = "legacy@example.com"
    token = runtime.security.create_access_token({"sub": legacy_email})
    sid = runtime.security.decode_access_token(token)["sid"]

    # Even if sessions somehow held a matching sid for user_id=legacy_email OR user exists by email without user_id,
    # get_current_user_with_session must query by {"user_id": sub} and fail closed on missing/mismatched user_id.
    mock_users = MagicMock()
    mock_users.find_one = AsyncMock(return_value=None)
    mock_sessions = MagicMock()
    from datetime import datetime, timedelta, timezone

    mock_sessions.find_one = AsyncMock(
        return_value={
            "sid": sid,
            "user_id": legacy_email,
            "revoked_at": None,
            "expires_at": datetime.now(timezone.utc) + timedelta(minutes=15),
        }
    )

    with (
        patch.object(runtime.mongo, "users_collection", mock_users),
        patch.object(runtime.mongo, "sessions_collection", mock_sessions),
    ):
        res = client.get("/api/me", headers={"Authorization": f"Bearer {token}", "Origin": "http://localhost:5173"})
    assert res.status_code == 401
    mock_users.find_one.assert_awaited_once_with({"user_id": legacy_email})


def test_empty_and_conflicting_kb_id_rejected():
    client = TestClient(app)
    headers = _csrf_headers(client)
    app.dependency_overrides[get_current_user] = lambda: {
        "user_id": "usr-alice",
        "email": "alice@example.com",
        "fullname": "Alice",
    }

    res_empty = client.get("/api/documents?kb_id=%20%20", headers={"Origin": "http://localhost:5173"})
    assert res_empty.status_code == 422

    res_conflict = client.post(
        "/api/chats/new?kb_id=kb-1",
        json={"kb_id": "kb-2"},
        headers=headers,
    )
    assert res_conflict.status_code == 400
    assert "conflicting kb_id" in res_conflict.json()["detail"].lower()


def test_services_fail_closed_without_user_id_or_kb_id_and_stamp_provenance():
    async def _run():
        with pytest.raises(ValueError, match="Authenticated user_id is required"):
            await services.process_and_store_document("a.pdf", b"%PDF-1.4", "", "kb-1")
        with pytest.raises(ValueError, match="Authenticated kb_id is required"):
            await services.process_and_store_document("a.pdf", b"%PDF-1.4", "usr-1", "")
        with pytest.raises(ValueError, match="Authenticated user_id is required"):
            await services.generate_chat_response("hello", "", "kb-1")
        with pytest.raises(ValueError, match="Authenticated kb_id is required"):
            await services.generate_chat_response("hello", "usr-1", "")

        mock_provider = MagicMock()
        mock_provider.provider_id = "jina"
        mock_provider.model_id = "jina-embeddings-v3"
        mock_provider.dimensions = 768
        mock_provider.embed_documents = AsyncMock(return_value=[[0.25] * 768])

        inserted_payloads = []

        async def capture_insert_many(docs):
            inserted_payloads.extend(docs)

        from tests.app_support import mock_document_registry
        with (
            patch.object(database.standalone_store(), "document_registry", mock_document_registry()),
            patch.object(database.standalone_store().collection, "find_one", new_callable=AsyncMock, return_value=None),
            patch("app.domains.knowledge_bases.KnowledgeBaseService._acquire_kb_write_lease", new_callable=AsyncMock, return_value="lease-test"),
            patch("app.domains.knowledge_bases.KnowledgeBaseService._assert_kb_active_for_write", new_callable=AsyncMock),
            patch("app.domains.knowledge_bases.KnowledgeBaseService._release_kb_write_lease", new_callable=AsyncMock),
            patch("app.domains.ingestion._read_pdf", return_value=([{"page": 1, "text": "Confidential KB text"}], 1)),
            patch("embeddings.EmbeddingClients.get_embedding_provider", return_value=mock_provider),
            patch.object(database.standalone_store().collection, "insert_many", side_effect=capture_insert_many),
        ):
            returned_doc_id = await services.process_and_store_document(
                "secret.pdf",
                b"%PDF-1.4 dummy",
                "usr-alice",
                "kb-work",
                doc_id="doc-immutable-1",
            )

        assert returned_doc_id == "doc-immutable-1"
        assert len(inserted_payloads) == 1
        chunk = inserted_payloads[0]
        assert chunk["user_id"] == "usr-alice"
        assert chunk["kb_id"] == "kb-work"
        assert chunk["doc_id"] == "doc-immutable-1"
        assert chunk["chunk_id"]
        assert chunk["embedding_provider"] == "jina"
        assert chunk["embedding_model"] == "jina-embeddings-v3"
        assert chunk["embedding_dimensions"] == 768
        assert "user_email" not in chunk

    asyncio.run(_run())


def test_services_vector_search_enforces_user_kb_and_target_doc_filters():
    async def _run():
        from tests.app_support import mock_document_registry
        mock_coll = MagicMock()
        mock_coll.distinct = AsyncMock(return_value=["alpha.pdf", "beta.pdf"])
        mock_cursor = AsyncMock()
        mock_cursor.to_list = AsyncMock(
            return_value=[{"user_id": "usr-alice", "kb_id": "kb-work", "chunk_id": "alpha-chunk",
                           "filename": "alpha.pdf", "doc_id": "doc-alpha", "page": 1,
                           "text": "Alpha project details.", "score": 0.8}]
        )
        mock_coll.aggregate.return_value = mock_cursor

        from tests.evals.protocol import completion, response_json
        mock_llm_resp = completion(response_json("Alpha project details."))
        mock_client = MagicMock()
        mock_client.chat.completions.create = AsyncMock(return_value=mock_llm_resp)

        with (
            patch.dict(os.environ, {"PROVIDER_PRIVACY_APPROVALS": "gemini,groq,jina", "JINA_API_KEY": "synthetic-jina-key"}),
            patch.object(database.standalone_store(), "collection", mock_coll),
            patch.object(database.standalone_store(), "document_registry", mock_document_registry()),
            patch.object(database.standalone_store(), "document_registry_migrated", new_callable=AsyncMock, return_value=False),
            patch("embeddings.JinaEmbeddingProvider.embed_query", new_callable=AsyncMock, return_value=[0.1] * 768),
            patch("llm_providers.ProviderClients.get_provider_client", return_value=(mock_client, "gemini", "gemini-2.5-flash")),
        ):
            ans = await services.generate_chat_response(
                "Summarize alpha",
                "usr-alice",
                "kb-work",
                target_doc_id="doc-alpha", structured=True,
            )

        assert [citation.filename for citation in ans.citations] == ["alpha.pdf"]
        mock_coll.distinct.assert_awaited_once_with(
            "filename", {"user_id": "usr-alice", "kb_id": "kb-work", "registry_managed": {"$ne": True}},
        )
        pipeline = mock_coll.aggregate.call_args[0][0]
        vfilter = pipeline[0]["$vectorSearch"]["filter"]
        assert vfilter["user_id"] == {"$eq": "usr-alice"}
        assert vfilter["kb_id"] == {"$eq": "kb-work"}
        assert vfilter["doc_id"] == {"$eq": "doc-alpha"}
        assert vfilter["embedding_provider"] == {"$eq": "jina"}
        assert vfilter["embedding_model"] == {"$eq": "jina-embeddings-v3"}
        assert vfilter["embedding_dimensions"] == {"$eq": 768}
        assert "user_email" not in vfilter

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# M-03R1 Regressions: Malformed IDs, Grouping Ambiguities & Validator Conflicts
# ---------------------------------------------------------------------------


def test_r01_preflight_blocks_malformed_ids_kb_metadata_and_ambiguous_grouping():
    from migrations.m03_identity_migration import _preflight_scan
    from database import is_valid_id

    for bad_id in ("", "   ", " usr-1 ", "usr-1\n", "user@example.com", "../etc/passwd", "$ne", "a b", "x" * 129):
        assert is_valid_id(bad_id) is False
    for good_id in ("u1", "usr-alice_1", "550e8400-e29b-41d4-a716-446655440000", "a" * 128):
        assert is_valid_id(good_id) is True

    base_user = {"_id": "u_oid_1", "email": "alice@example.com", "fullname": "Alice", "user_id": "usr-alice"}

    # 1. Malformed IDs blocked pre-write
    bad_uid = _preflight_scan(
        users=[{"_id": "u1", "email": "alice@example.com", "fullname": "Alice", "user_id": " usr-padded "}],
        kbs=[], sessions=[], oauth_exchanges=[], chats=[], chunks=[], include_quarantined=False,
    )
    assert bad_uid["status"] == "blocked_invalid_prerequisites"
    assert bad_uid["issues"]["invalid_users"] >= 1

    email_as_uid = _preflight_scan(
        users=[{"_id": "u1", "email": "alice@example.com", "fullname": "Alice", "user_id": "alice@example.com"}],
        kbs=[], sessions=[], oauth_exchanges=[], chats=[], chunks=[], include_quarantined=False,
    )
    assert email_as_uid["status"] == "blocked_invalid_prerequisites"

    # 2. Drifted KB metadata blocked pre-write
    drifted_kb = _preflight_scan(
        users=[base_user],
        kbs=[
            {
                "_id": "k1",
                "kb_id": "kb-1",
                "user_id": "usr-alice",
                "name": "Work",
                "name_canonical": "wrong_canonical",
                "is_default": False,
            }
        ],
        sessions=[], oauth_exchanges=[], chats=[], chunks=[], include_quarantined=False,
    )
    assert drifted_kb["status"] == "blocked_invalid_prerequisites"
    assert drifted_kb["issues"]["invalid_kbs"] == 1

    # 3. Duplicate chunk_index across two legacy uploads of same filename blocked
    dup_cidx = _preflight_scan(
        users=[base_user],
        kbs=[],
        sessions=[],
        oauth_exchanges=[],
        chats=[],
        chunks=[
            {"_id": "d1", "user_email": "alice@example.com", "filename": "resume.pdf", "page": 1, "chunk_index": 0},
            {"_id": "d2", "user_email": "alice@example.com", "filename": "resume.pdf", "page": 1, "chunk_index": 0},
        ],
        include_quarantined=False,
    )
    assert dup_cidx["status"] == "blocked_conflicting_ownership"
    assert dup_cidx["issues"]["ambiguous_document_grouping"]["duplicate_chunk_index"] == 1

    # 4. Partial doc_id + doc_id=None on same filename blocked even with include_quarantined=True
    mixed_docid = _preflight_scan(
        users=[base_user],
        kbs=[],
        sessions=[],
        oauth_exchanges=[],
        chats=[],
        chunks=[
            {"_id": "d1", "user_email": "alice@example.com", "filename": "resume.pdf", "doc_id": "doc-1", "page": 1, "chunk_index": 0},
            {"_id": "d2", "user_email": "alice@example.com", "filename": "resume.pdf", "doc_id": None, "page": 2, "chunk_index": 1},
        ],
        include_quarantined=True,
    )
    assert mixed_docid["status"] == "blocked_conflicting_ownership"
    assert mixed_docid["issues"]["ambiguous_document_grouping"]["mixed_doc_id_presence"] == 1

    # 5. Mixed embedding provenance under same ungrouped filename blocked
    mixed_prov = _preflight_scan(
        users=[base_user],
        kbs=[],
        sessions=[],
        oauth_exchanges=[],
        chats=[],
        chunks=[
            {"_id": "d1", "user_email": "alice@example.com", "filename": "resume.pdf", "page": 1, "chunk_index": 0, "embedding_model": "jina-v2"},
            {"_id": "d2", "user_email": "alice@example.com", "filename": "resume.pdf", "page": 2, "chunk_index": 1, "embedding_model": "jina-v3"},
        ],
        include_quarantined=False,
    )
    assert mixed_prov["status"] == "blocked_conflicting_ownership"
    assert mixed_prov["issues"]["ambiguous_document_grouping"]["mixed_embedding_provenance"] == 1


def test_r02_validator_conflict_detection_blocks_incompatible_rules():
    from migrations.m03_identity_migration import _validate_custom_validator_compatibility

    # Compatible custom schema allowing M-03 fields succeeds
    _validate_custom_validator_compatibility(
        "users",
        "users",
        {"$jsonSchema": {"required": ["tenant_tag"], "properties": {"tenant_tag": {"bsonType": "string"}}}},
        "error",
    )

    # additionalProperties=false excluding M-03 user_id/m03_migrated_at fails closed
    with pytest.raises(RuntimeError, match="additionalProperties"):
        _validate_custom_validator_compatibility(
            "users",
            "users",
            {"$jsonSchema": {"additionalProperties": False, "properties": {"email": {"bsonType": "string"}}}},
            "error",
        )

    # Incompatible bsonType on M-03 required field fails closed
    with pytest.raises(RuntimeError, match="bsonType"):
        _validate_custom_validator_compatibility(
            "users",
            "users",
            {"$jsonSchema": {"properties": {"user_id": {"bsonType": "int"}}}},
            "error",
        )

    # validationAction='warn' fails closed
    with pytest.raises(RuntimeError, match="validationAction"):
        _validate_custom_validator_compatibility("users", "users", {"email": {"$type": "string"}}, "warn")
