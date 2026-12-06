"""Real MongoDB 7.0 + optional Atlas Local $vectorSearch integration tests for M-03.

Requires local MongoDB at mongodb://127.0.0.1:27028/cyphr_m03_test (or M03_TEST_MONGODB_URI).
Optional real Atlas Local $vectorSearch integration runs when M03_ATLAS_LOCAL_URI is set to
a loopback Atlas-local container (mongodb://127.0.0.1:27029/cyphr_m03_test or ?directConnection=true).
Never loads production .env or contacts external APIs.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.errors import DuplicateKeyError, WriteError

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

TEST_MONGO_URI = os.environ.get(
    "M03_TEST_MONGODB_URI", "mongodb://127.0.0.1:27028/cyphr_m03_test"
)
TEST_DB_NAME = "cyphr_m03_test"
ALLOWED_TEST_DBS = {"cyphr_m03_test"}

ATLAS_LOCAL_URI = os.environ.get("M03_ATLAS_LOCAL_URI", "").strip()
ALLOWED_ATLAS_LOCAL_URIS = {
    "mongodb://127.0.0.1:27029/cyphr_m03_test",
    "mongodb://127.0.0.1:27029/?directConnection=true",
    "mongodb://localhost:27029/cyphr_m03_test",
    "mongodb://localhost:27029/?directConnection=true",
}


def _validate_test_db_target(uri: str, db_name: str) -> None:
    if db_name not in ALLOWED_TEST_DBS or uri not in {
        f"mongodb://127.0.0.1:27028/{db_name}",
        f"mongodb://localhost:27028/{db_name}",
    }:
        raise RuntimeError(
            f"Refusing non-allowlisted MongoDB test target (db={db_name!r})"
        )


def _validate_atlas_local_target(uri: str) -> None:
    if uri and uri not in ALLOWED_ATLAS_LOCAL_URIS:
        raise RuntimeError(
            "Refusing non-allowlisted M03_ATLAS_LOCAL_URI; must target loopback port 27029."
        )


_validate_test_db_target(TEST_MONGO_URI, TEST_DB_NAME)
_validate_atlas_local_target(ATLAS_LOCAL_URI)

_ENV_OVERRIDES = {
    "ENVIRONMENT": "development",
    "FRONTEND_URL": "http://localhost:5173",
    "BACKEND_URL": "http://localhost:8000",
    "MONGODB_URI": TEST_MONGO_URI,
    "MONGODB_DB_NAME": TEST_DB_NAME,
    "MONGODB_COLLECTION_NAME": "documents",
    "JWT_SECRET_KEY": "test-jwt-secret-m03-mongo-integration-32bytes",
    "CSRF_SECRET": "test-csrf-secret-m03-mongo-integration-32bytes",
    "GOOGLE_CLIENT_ID": "test-google-client-id",
    "GOOGLE_CLIENT_SECRET": "test-google-client-secret",
    "GITHUB_CLIENT_ID": "test-github-client-id",
    "GITHUB_CLIENT_SECRET": "test-github-client-secret",
    "EMBEDDING_PROVIDER": "jina",
    "EMBEDDING_MODEL": "jina-embeddings-v3",
    "EMBEDDING_DIMENSIONS": "768",
    "JINA_API_KEY": "synthetic-jina-key",
}
_PRIOR_ENV = {k: os.environ.get(k) for k in _ENV_OVERRIDES}

try:
    with patch("dotenv.load_dotenv", return_value=False):
        os.environ.update(_ENV_OVERRIDES)
        import auth  # noqa: E402
        import database  # noqa: E402
        from fastapi import HTTPException
        from app.domains.knowledge_bases import recover_stranded_kb_locks
        from app.domains import knowledge_bases
        from tests.app_support import make_test_app

        app = make_test_app()
        runtime = app.state.runtime
        import services  # noqa: E402
        from migrations.m03_identity_migration import (  # noqa: E402
            apply_m03_write_fence,
            rollback_m03_pre_traffic,
            run_m03_identity_migration,
        )
        from infra.atlas import provision_vector_index as pvi  # noqa: E402
finally:
    for _k, _prev in _PRIOR_ENV.items():
        if _prev is None:
            os.environ.pop(_k, None)
        else:
            os.environ[_k] = _prev


async def _drop_all_collections(db) -> None:
    for col_name in await db.list_collection_names():
        if not col_name.startswith("system."):
            await db[col_name].drop()


async def _with_m03_db(coro_fn, *, setup_indexes: bool = True):
    _validate_test_db_target(TEST_MONGO_URI, TEST_DB_NAME)
    client = AsyncIOMotorClient(TEST_MONGO_URI, **database.get_motor_client_options())
    db = client[TEST_DB_NAME]
    orig_m01 = database.M01_INDEX_STATUS
    orig_m03 = database.M03_INDEX_STATUS
    orig_limiter_enabled = app.state.limiter.enabled
    orig_state_limiter = getattr(getattr(app.state, "limiter", None), "enabled", True)

    try:
        await client.admin.command("ping")
        await _drop_all_collections(db)

        if setup_indexes:
            await database.ensure_m01_indexes(db["users"])
            await database.ensure_m03_indexes(
                users_col=db["users"],
                kbs_col=db["knowledge_bases"],
                sessions_col=db["sessions"],
                oauth_exchanges_col=db["oauth_exchanges"],
                chats_col=db["chats"],
                docs_col=db["documents"],
                migration_col=db["migration_state"],
            )

        await database.ensure_document_registry_indexes(db["document_registry"])
        app.state.limiter.enabled = False
        if hasattr(app.state, "limiter"):
            app.state.limiter.enabled = False

        with ExitStack() as stack:
            stack.enter_context(patch.dict(os.environ, _ENV_OVERRIDES))
            for col_attr, name in (
                ("users_collection", "users"),
                ("knowledge_bases_collection", "knowledge_bases"),
                ("sessions_collection", "sessions"),
                ("oauth_exchanges_collection", "oauth_exchanges"),
                ("chats_collection", "chats"),
                ("collection", "documents"),
                ("migration_state_collection", "migration_state"),
                ("document_registry", "document_registry"),
            ):
                stack.enter_context(patch.object(database, col_attr, db[name]))
                stack.enter_context(patch.object(runtime.mongo, col_attr, db[name]))
            stack.enter_context(patch.object(database.standalone_store(), "collection", db["documents"]))
            return await coro_fn(db)
    finally:
        database.M01_INDEX_STATUS = orig_m01
        database.M03_INDEX_STATUS = orig_m03
        app.state.limiter.enabled = orig_limiter_enabled
        if hasattr(app.state, "limiter"):
            app.state.limiter.enabled = orig_state_limiter
        client.close()


async def _csrf_headers(ac: httpx.AsyncClient, origin: str = "http://localhost:5173") -> dict[str, str]:
    res = await ac.get("/api/csrf", headers={"Origin": origin})
    assert res.status_code == 200
    token = res.json()["csrf_token"]
    return {"X-CSRF-Token": token, "Origin": origin}


async def _register_user(ac: httpx.AsyncClient, fullname: str, email: str, password: str = "ValidPass123!") -> dict:
    headers = await _csrf_headers(ac)
    res = await ac.post(
        "/api/register",
        json={
            "fullname": fullname,
            "email": email,
            "password": password,
            "include_bearer_fallback": True,
        },
        headers=headers,
    )
    assert res.status_code == 200, res.text
    return res.json()


# ---------------------------------------------------------------------------
# 1. Concurrency-Safe Registration, Default KB & Index Constraints
# ---------------------------------------------------------------------------


def test_concurrent_registration_and_default_kb_provisioning():
    async def scenario(db):
        # Test 10-way concurrent ensure_default_kb produces exactly 1 Default KB
        uid = "usr-concurrent-kb"
        results = await asyncio.gather(
            *[database.ensure_default_kb(uid, kbs_col=db["knowledge_bases"]) for _ in range(10)]
        )
        kb_ids = {r["kb_id"] for r in results}
        assert len(kb_ids) == 1
        assert await db["knowledge_bases"].count_documents({"user_id": uid, "is_default": True}) == 1

        # Verify concurrent /api/register with identical canonical email creates exactly 1 user and 1 Default KB
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost:8000") as ac:
            headers = await _csrf_headers(ac)
            reqs = [
                ac.post(
                    "/api/register",
                    json={
                        "fullname": f"Race User {i}",
                        "email": "Race.User@Example.COM" if i % 2 else "race.user@example.com",
                        "password": "StrongPassword123!",
                        "include_bearer_fallback": True,
                    },
                    headers=headers,
                )
                for i in range(6)
            ]
            responses = await asyncio.gather(*reqs)

        ok = [r for r in responses if r.status_code == 200]
        conflicts = [r for r in responses if r.status_code in (400, 409)]
        assert len(ok) == 1
        assert len(conflicts) == 5

        created_uid = ok[0].json()["user"]["user_id"]
        assert created_uid
        assert await db["users"].count_documents({"email": "race.user@example.com"}) == 1
        assert await db["knowledge_bases"].count_documents({"user_id": created_uid, "is_default": True}) == 1

    asyncio.run(_with_m03_db(scenario))


def test_unique_and_compound_index_constraints_and_fail_closed_startup():
    async def scenario(db):
        # Verify mandatory indexes exist
        u_idx = {idx["name"]: idx for idx in await db["users"].list_indexes().to_list(length=None)}
        kb_idx = {idx["name"]: idx for idx in await db["knowledge_bases"].list_indexes().to_list(length=None)}
        s_idx = {idx["name"]: idx for idx in await db["sessions"].list_indexes().to_list(length=None)}
        e_idx = {idx["name"]: idx for idx in await db["oauth_exchanges"].list_indexes().to_list(length=None)}
        c_idx = {idx["name"]: idx for idx in await db["chats"].list_indexes().to_list(length=None)}
        d_idx = {idx["name"]: idx for idx in await db["documents"].list_indexes().to_list(length=None)}

        assert "uniq_users_email" in u_idx and u_idx["uniq_users_email"].get("unique") is True
        assert "uniq_users_user_id" in u_idx and u_idx["uniq_users_user_id"].get("unique") is True
        assert "uniq_kb_id" in kb_idx and kb_idx["uniq_kb_id"].get("unique") is True
        assert "uniq_kb_user_default" in kb_idx and kb_idx["uniq_kb_user_default"].get("unique") is True
        assert "uniq_kb_user_name" in kb_idx and kb_idx["uniq_kb_user_name"].get("unique") is True
        assert "uniq_kb_user_name_canonical" in kb_idx and kb_idx["uniq_kb_user_name_canonical"].get("unique") is True
        assert "idx_kb_user_created" in kb_idx
        assert "uniq_sessions_sid" in s_idx and "idx_sessions_user_id" in s_idx
        assert "uniq_oauth_exchanges_code_hash" in e_idx and "idx_oauth_exchanges_user_id" in e_idx
        assert "uniq_chats_chat_id" in c_idx and c_idx["uniq_chats_chat_id"].get("unique") is True
        assert "idx_chats_user_kb_created" in c_idx
        assert "uniq_chunks_chunk_id" in d_idx and d_idx["uniq_chunks_chunk_id"].get("unique") is True
        assert "idx_chunks_user_kb_doc" in d_idx
        assert "idx_chunks_user_kb_filename" in d_idx

        # Duplicate constraints enforced natively by MongoDB
        now = datetime.now(timezone.utc)
        await db["users"].insert_one({"user_id": "u1", "email": "u1@example.com", "fullname": "U1"})
        with pytest.raises(DuplicateKeyError):
            await db["users"].insert_one({"user_id": "u1", "email": "u2@example.com", "fullname": "U2"})

        await db["knowledge_bases"].insert_one(
            {"kb_id": "k1", "user_id": "u1", "name": "Default", "name_canonical": "default", "is_default": True, "created_at": now}
        )
        with pytest.raises(DuplicateKeyError):
            await db["knowledge_bases"].insert_one(
                {"kb_id": "k2", "user_id": "u1", "name": "Default2", "name_canonical": "default2", "is_default": True, "created_at": now}
            )
        await db["knowledge_bases"].insert_one(
            {"kb_id": "k3", "user_id": "u1", "name": "Engineering", "name_canonical": "engineering", "is_default": False, "created_at": now}
        )
        with pytest.raises(DuplicateKeyError):
            await db["knowledge_bases"].insert_one(
                {"kb_id": "k4", "user_id": "u1", "name": "ENGINEERING", "name_canonical": "engineering", "is_default": False, "created_at": now}
            )

        # Two non-default KBs for the same user succeed cleanly
        await db["knowledge_bases"].insert_one(
            {"kb_id": "k5", "user_id": "u1", "name": "Research", "name_canonical": "research", "is_default": False, "created_at": now}
        )

        # Startup fail-closed checks:
        # (a) Unmigrated chunk lacking doc_id/chunk_id fails ensure_m03_indexes
        await db["documents"].insert_one({"user_id": "u1", "kb_id": "k1", "filename": "legacy.pdf", "text": "x"})
        with pytest.raises(RuntimeError, match="missing required immutable identity field"):
            await database.ensure_m03_indexes(
                users_col=db["users"],
                kbs_col=db["knowledge_bases"],
                sessions_col=db["sessions"],
                oauth_exchanges_col=db["oauth_exchanges"],
                chats_col=db["chats"],
                docs_col=db["documents"],
                migration_col=db["migration_state"],
            )
        assert database.M03_INDEX_STATUS == "failed"

        # (b) Index spec conflict (non-unique index with same name uniq_users_user_id) fails closed
        await _drop_all_collections(db)
        await db["users"].create_index("user_id", unique=False, name="uniq_users_user_id")
        with pytest.raises(RuntimeError):
            await database.ensure_m03_indexes(
                users_col=db["users"],
                kbs_col=db["knowledge_bases"],
                sessions_col=db["sessions"],
                oauth_exchanges_col=db["oauth_exchanges"],
                chats_col=db["chats"],
                docs_col=db["documents"],
                migration_col=db["migration_state"],
            )
        assert database.M03_INDEX_STATUS == "failed"

    asyncio.run(_with_m03_db(scenario))


# ---------------------------------------------------------------------------
# 2. Cross-User & Cross-KB Reads, Mutations, Retrieval & Deletion
# ---------------------------------------------------------------------------


def test_cross_user_and_cross_kb_isolation_end_to_end():
    async def scenario(db):
        fake_emb_provider = MagicMock()
        fake_emb_provider.provider_id = "jina"
        fake_emb_provider.model_id = "jina-embeddings-v3"
        fake_emb_provider.dimensions = 768
        fake_emb_provider.embed_documents = AsyncMock(side_effect=lambda texts: [[0.1] * 768 for _ in texts])

        transport = httpx.ASGITransport(app=app)
        async with (
            httpx.AsyncClient(transport=transport, base_url="http://localhost:8000") as ac_alice,
            httpx.AsyncClient(transport=transport, base_url="http://localhost:8000") as ac_bob,
        ):
            alice = await _register_user(ac_alice, "Alice", "alice@example.com")
            bob = await _register_user(ac_bob, "Bob", "bob@example.com")

            alice_uid = alice["user"]["user_id"]
            bob_uid = bob["user"]["user_id"]
            assert alice_uid != bob_uid

            alice_headers = {
                "Authorization": f"Bearer {alice['access_token']}",
                **(await _csrf_headers(ac_alice)),
            }
            bob_headers = {
                "Authorization": f"Bearer {bob['access_token']}",
                **(await _csrf_headers(ac_bob)),
            }

            # Verify default KBs provisioned and cannot rename/delete Default KB
            kbs_res = await ac_alice.get(
                "/api/kbs",
                headers={"Authorization": f"Bearer {alice['access_token']}", "Origin": "http://localhost:5173"},
            )
            assert kbs_res.status_code == 200
            alice_default_kb = kbs_res.json()[0]["kb_id"]

            assert (
                await ac_alice.patch(
                    f"/api/kbs/{alice_default_kb}",
                    json={"name": "Renamed"},
                    headers=alice_headers,
                )
            ).status_code == 400
            assert (
                await ac_alice.delete(f"/api/kbs/{alice_default_kb}", headers=alice_headers)
            ).status_code == 400

            # Alice creates custom KB "Work" & tests case-insensitive duplicate conflict (409)
            kb_work_res = await ac_alice.post("/api/kbs", json={"name": "Work"}, headers=alice_headers)
            assert kb_work_res.status_code == 200
            alice_work_kb = kb_work_res.json()["kb_id"]
            assert (await ac_alice.post("/api/kbs", json={"name": "work"}, headers=alice_headers)).status_code == 409

            # Bob cannot read, rename, or delete Alice's Work KB
            assert (
                await ac_bob.get(
                    f"/api/kbs/{alice_work_kb}",
                    headers={"Authorization": f"Bearer {bob['access_token']}", "Origin": "http://localhost:5173"},
                )
            ).status_code == 404
            assert (await ac_bob.patch(f"/api/kbs/{alice_work_kb}", json={"name": "Hijack"}, headers=bob_headers)).status_code == 404
            assert (await ac_bob.delete(f"/api/kbs/{alice_work_kb}", headers=bob_headers)).status_code == 404

            # Upload PDFs across Alice Default, Alice Work, and Bob Default
            with (
                patch("app.domains.ingestion._read_pdf", side_effect=[
                    ([{"page": 1, "text": "Alice default public handbook"}], 1),
                    ([{"page": 1, "text": "Alice work confidential financials"}], 1),
                    ([{"page": 1, "text": "Bob private patent filing"}], 1),
                ]),
                patch("embeddings.EmbeddingClients.get_embedding_provider", return_value=fake_emb_provider),
            ):
                up_a_def = await ac_alice.post(
                    "/upload",
                    files={"file": ("shared_name.pdf", b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF", "application/pdf")},
                    headers=alice_headers,
                )
                up_a_work = await ac_alice.post(
                    "/upload",
                    data={"kb_id": alice_work_kb},
                    files={"file": ("shared_name.pdf", b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF", "application/pdf")},
                    headers=alice_headers,
                )
                up_b_def = await ac_bob.post(
                    "/upload",
                    files={"file": ("bob_only.pdf", b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF", "application/pdf")},
                    headers=bob_headers,
                )

            assert up_a_def.status_code == 200 and up_a_work.status_code == 200 and up_b_def.status_code == 200
            doc_a_def = up_a_def.json()["doc_id"]
            doc_a_work = up_a_work.json()["doc_id"]
            doc_b_def = up_b_def.json()["doc_id"]
            assert len({doc_a_def, doc_a_work, doc_b_def}) == 3

            # Document listings strictly scoped by (user_id, kb_id)
            docs_a_def = (
                await ac_alice.get(
                    "/api/documents",
                    headers={"Authorization": f"Bearer {alice['access_token']}", "Origin": "http://localhost:5173"},
                )
            ).json()
            docs_a_work = (
                await ac_alice.get(
                    f"/api/documents?kb_id={alice_work_kb}",
                    headers={"Authorization": f"Bearer {alice['access_token']}", "Origin": "http://localhost:5173"},
                )
            ).json()
            assert [d["doc_id"] for d in docs_a_def] == [doc_a_def]
            assert [d["doc_id"] for d in docs_a_work] == [doc_a_work]
            assert (
                await ac_bob.get(
                    f"/api/documents?kb_id={alice_work_kb}",
                    headers={"Authorization": f"Bearer {bob['access_token']}", "Origin": "http://localhost:5173"},
                )
            ).status_code == 404

            # Deleting doc_a_work while targeting Default KB must fail 404 and leave Work KB intact!
            del_wrong_kb = await ac_alice.delete(f"/api/documents/{doc_a_work}", headers=alice_headers)
            assert del_wrong_kb.status_code == 404
            assert await db["documents"].count_documents({"doc_id": doc_a_work}) == 1
            # Bob deleting Alice's doc or filename must fail 404
            assert (await ac_bob.delete(f"/api/documents/{doc_a_def}", headers=bob_headers)).status_code == 404
            assert (await ac_bob.delete("/api/documents/shared_name.pdf", headers=bob_headers)).status_code == 404
            assert await db["documents"].count_documents({"doc_id": doc_a_def}) == 1

            # Create KB-scoped chat threads & verify /chat retrieval pipeline + cross-KB isolation
            chat_work_res = await ac_alice.post(
                "/api/chats/new",
                json={"kb_id": alice_work_kb},
                headers=alice_headers,
            )
            assert chat_work_res.status_code == 200
            chat_work_id = chat_work_res.json()["chat_id"]

            # Chat created in Work KB must NOT be visible in Default KB or by Bob
            assert (
                await ac_alice.get(
                    f"/api/chats/{chat_work_id}",
                    headers={"Authorization": f"Bearer {alice['access_token']}", "Origin": "http://localhost:5173"},
                )
            ).status_code == 404
            assert (
                await ac_bob.get(
                    f"/api/chats/{chat_work_id}?kb_id={alice_work_kb}",
                    headers={"Authorization": f"Bearer {bob['access_token']}", "Origin": "http://localhost:5173"},
                )
            ).status_code == 404
            assert (await ac_bob.patch(f"/api/chats/{chat_work_id}/title", json={"title": "Pwned"}, headers=bob_headers)).status_code == 404
            assert (await ac_bob.delete(f"/api/chats/{chat_work_id}?kb_id={alice_work_kb}", headers=bob_headers)).status_code == 404

            # Verify /chat forwards strict user_id + kb_id and rejects cross-KB chat_id
            import llm_providers

            with (
                patch.dict(
                    os.environ,
                    {
                        "PROVIDER_PRIVACY_APPROVALS": "gemini,groq,jina",
                        "JINA_API_KEY": "synthetic-jina-key",
                        "GEMINI_API_KEY": "synthetic-gemini-key",
                        "GROQ_API_KEY": "synthetic-groq-key",
                        "LLM_GEMINI_ENABLED": "true",
                        "LLM_GROQ_ENABLED": "true",
                    },
                ),
                patch.object(runtime.llm, "default_provider", "gemini"),
                patch.object(runtime.llm, "default_model", "gemini-2.5-flash"),
                patch.object(runtime.llm.registry["gemini"], "enabled", True),
                patch.object(runtime.retrieval, "generate_chat_response", new_callable=AsyncMock, return_value="Work secret answer") as mock_gen,
                patch.object(runtime.retrieval, "generate_auto_title", new_callable=AsyncMock, return_value="Work Chat"),
            ):
                chat_ok = await ac_alice.post(
                    "/chat",
                    json={"message": "Show financials", "chat_id": chat_work_id, "kb_id": alice_work_kb, "provider": "gemini", "model": "gemini-2.5-flash"},
                    headers=alice_headers,
                )
                assert chat_ok.status_code == 200, chat_ok.text
                mock_gen.assert_awaited_once()
                assert mock_gen.call_args.args[:3] == ("Show financials", alice_uid, alice_work_kb)

                chat_cross_kb = await ac_alice.post(
                    "/chat",
                    json={"message": "Leak it", "chat_id": chat_work_id, "provider": "gemini", "model": "gemini-2.5-flash"},
                    headers=alice_headers,
                )
                assert chat_cross_kb.status_code == 404

            # Deleting Work KB removes Work docs & Work chats ONLY, preserving Default KB & Bob
            del_kb = await ac_alice.delete(f"/api/kbs/{alice_work_kb}", headers=alice_headers)
            assert del_kb.status_code == 200
            assert await db["documents"].count_documents({"kb_id": alice_work_kb}) == 0
            assert await db["chats"].count_documents({"kb_id": alice_work_kb}) == 0
            assert await db["documents"].count_documents({"doc_id": doc_a_def}) == 1
            assert await db["documents"].count_documents({"doc_id": doc_b_def}) == 1

    asyncio.run(_with_m03_db(scenario))


# ---------------------------------------------------------------------------
# 3. Migration Dry-Run, Apply, Interruption, Resume, Conflicts & Write Fence
# ---------------------------------------------------------------------------


def test_migration_dry_run_apply_rerun_preservation_and_write_fence():
    async def scenario(db):
        now = datetime.now(timezone.utc)
        emb1 = [0.25] * 768
        emb2 = [0.5] * 768
        await db["users"].insert_many(
            [
                {"email": "alice@example.com", "fullname": "Alice Legacy", "hashed_password": "h1", "auth_provider": "password"},
                {"email": "bob@example.com", "fullname": "Bob OAuth", "auth_provider": "google", "provider_id": "g-123"},
            ]
        )
        await db["sessions"].insert_many(
            [
                {"sid": "sid-a", "user_email": "alice@example.com", "created_at": now, "expires_at": now + timedelta(hours=1), "revoked_at": None},
                {"sid": "sid-b", "user_email": "bob@example.com", "created_at": now, "expires_at": now + timedelta(hours=1), "revoked_at": None},
            ]
        )
        await db["oauth_exchanges"].insert_one(
            {"code_hash": "hash-b", "user_email": "bob@example.com", "origin": "http://localhost:5173", "expires_at": now + timedelta(minutes=5), "consumed_at": None}
        )
        citation_msg = "Projects: CYPHR.\n\n### 📚 Sources:\n- **resume.pdf** (Page 1)\n- **resume.pdf** (Page 2)"
        await db["chats"].insert_one(
            {
                "chat_id": "legacy-chat-1",
                "user_email": "alice@example.com",
                "title": "Resume Review",
                "created_at": now,
                "messages": [
                    {"role": "user", "content": "List projects"},
                    {"role": "assistant", "content": citation_msg},
                ],
            }
        )
        await db["documents"].insert_many(
            [
                {
                    "user_email": "alice@example.com",
                    "filename": "resume.pdf",
                    "page": 1,
                    "chunk_index": 0,
                    "section": "PROJECTS",
                    "text": "Page 1 chunk content",
                    "embedding": emb1,
                    "embedding_provider": "jina",
                    "embedding_model": "jina-embeddings-v3",
                    "embedding_dimensions": 768,
                },
                {
                    "user_email": "alice@example.com",
                    "filename": "resume.pdf",
                    "page": 2,
                    "chunk_index": 1,
                    "section": "PROJECTS",
                    "text": "Page 2 chunk content",
                    "embedding": emb2,
                    "embedding_provider": "jina",
                    "embedding_model": "jina-embeddings-v3",
                    "embedding_dimensions": 768,
                },
            ]
        )

        # 1. Dry-run makes zero DB writes
        dry = await run_m03_identity_migration(
            users_col=db["users"],
            kbs_col=db["knowledge_bases"],
            sessions_col=db["sessions"],
            oauth_exchanges_col=db["oauth_exchanges"],
            chats_col=db["chats"],
            docs_col=db["documents"],
            migration_col=db["migration_state"],
            db_handle=db,
            chunks_collection_name="documents",
            dry_run=True,
        )
        assert dry["status"] == "ok"
        assert dry["dry_run"] is True
        assert dry["planned_updates"] == {
            "users_assign_user_id": 2,
            "default_kbs_to_provision": 2,
            "sessions_backfill": 2,
            "oauth_exchanges_backfill": 1,
            "chats_backfill": 1,
            "chunks_backfill": 2,
        }
        assert await db["knowledge_bases"].count_documents({}) == 0
        assert (await db["users"].find_one({"email": "alice@example.com"})).get("user_id") is None

        # 2. Apply migration
        applied = await run_m03_identity_migration(
            users_col=db["users"],
            kbs_col=db["knowledge_bases"],
            sessions_col=db["sessions"],
            oauth_exchanges_col=db["oauth_exchanges"],
            chats_col=db["chats"],
            docs_col=db["documents"],
            migration_col=db["migration_state"],
            db_handle=db,
            chunks_collection_name="documents",
            dry_run=False,
        )
        assert applied["status"] == "ok"
        assert applied["integrity_verified"] is True
        assert applied["post_counts"] == {**dry["baseline_counts"], "knowledge_bases": 2}
        assert applied["post_content_hashes"] == dry["baseline_content_hashes"]

        # Verify additive preservation, grouping into single doc_id, embeddings & citations
        alice_u = await db["users"].find_one({"email": "alice@example.com"})
        alice_kb = await db["knowledge_bases"].find_one({"user_id": alice_u["user_id"], "is_default": True})
        alice_chat = await db["chats"].find_one({"chat_id": "legacy-chat-1"})
        chunks = await db["documents"].find({"filename": "resume.pdf"}).sort("page", 1).to_list(length=None)

        assert alice_chat["user_id"] == alice_u["user_id"]
        assert alice_chat["user_email"] == "alice@example.com"
        assert alice_chat["kb_id"] == alice_kb["kb_id"]
        assert alice_chat["messages"][1]["content"] == citation_msg
        assert len(chunks) == 2
        assert chunks[0]["doc_id"] == chunks[1]["doc_id"]
        assert chunks[0]["chunk_id"] != chunks[1]["chunk_id"]
        assert chunks[0]["kb_id"] == alice_kb["kb_id"]
        assert chunks[0]["embedding"] == emb1
        assert chunks[1]["embedding_model"] == "jina-embeddings-v3"

        # 3. Idempotent rerun applies 0 updates and keeps exact doc_id/user_id/hashes
        rerun = await run_m03_identity_migration(
            users_col=db["users"],
            kbs_col=db["knowledge_bases"],
            sessions_col=db["sessions"],
            oauth_exchanges_col=db["oauth_exchanges"],
            chats_col=db["chats"],
            docs_col=db["documents"],
            migration_col=db["migration_state"],
            db_handle=db,
            chunks_collection_name="documents",
            dry_run=False,
        )
        assert rerun["status"] == "ok"
        assert all(v == 0 for v in rerun["applied_updates"].values())
        chunks_after = await db["documents"].find({"filename": "resume.pdf"}).sort("page", 1).to_list(length=None)
        assert chunks_after[0]["doc_id"] == chunks[0]["doc_id"]
        assert chunks_after[0]["chunk_id"] == chunks[0]["chunk_id"]

        # 4. Concurrent legacy write prevention via installed MongoDB strict $jsonSchema write fence
        with pytest.raises(WriteError):
            await db["documents"].insert_one(
                {"user_email": "alice@example.com", "filename": "rogue_legacy.pdf", "page": 1, "text": "legacy write"}
            )
        with pytest.raises(WriteError):
            await db["chats"].insert_one({"user_email": "alice@example.com", "title": "legacy chat", "messages": []})

    asyncio.run(_with_m03_db(scenario, setup_indexes=False))


def test_migration_interruption_resume_and_concurrent_drift_detection():
    async def scenario(db):
        now = datetime.now(timezone.utc)
        await db["users"].insert_one({"email": "resume_u@example.com", "fullname": "Resume User", "hashed_password": "h", "auth_provider": "password"})
        await db["sessions"].insert_one({"sid": "s1", "user_email": "resume_u@example.com", "expires_at": now + timedelta(hours=1), "revoked_at": None})
        await db["chats"].insert_one({"chat_id": "c1", "user_email": "resume_u@example.com", "title": "T", "messages": []})
        await db["documents"].insert_many(
            [
                {"user_email": "resume_u@example.com", "filename": "multi.pdf", "page": 1, "text": "p1", "embedding": [0.1] * 4},
                {"user_email": "resume_u@example.com", "filename": "multi.pdf", "page": 2, "text": "p2", "embedding": [0.2] * 4},
            ]
        )

        # Simulate crash after 'sessions_done'
        async def crash_after_sessions(phase: str):
            if phase == "sessions_done":
                raise RuntimeError("Simulated mid-migration process crash")

        with pytest.raises(RuntimeError, match="Simulated mid-migration"):
            await run_m03_identity_migration(
                users_col=db["users"],
                kbs_col=db["knowledge_bases"],
                sessions_col=db["sessions"],
                oauth_exchanges_col=db["oauth_exchanges"],
                chats_col=db["chats"],
                docs_col=db["documents"],
                migration_col=db["migration_state"],
                db_handle=db,
                chunks_collection_name="documents",
                dry_run=False,
                on_phase_complete=crash_after_sessions,
            )

        state = await db["migration_state"].find_one({"_id": "m03_identity_migration"})
        assert state["status"] == "running"
        assert state["phase"] == "sessions_done"

        # Startup ensure_m03_indexes MUST fail closed while running
        with pytest.raises(RuntimeError, match="migration state"):
            await database.ensure_m03_indexes(
                users_col=db["users"],
                kbs_col=db["knowledge_bases"],
                sessions_col=db["sessions"],
                oauth_exchanges_col=db["oauth_exchanges"],
                chats_col=db["chats"],
                docs_col=db["documents"],
                migration_col=db["migration_state"],
            )

        # Non-resume apply must block cleanly
        blocked = await run_m03_identity_migration(
            users_col=db["users"],
            kbs_col=db["knowledge_bases"],
            sessions_col=db["sessions"],
            oauth_exchanges_col=db["oauth_exchanges"],
            chats_col=db["chats"],
            docs_col=db["documents"],
            migration_col=db["migration_state"],
            db_handle=db,
            chunks_collection_name="documents",
            dry_run=False,
            resume=False,
        )
        assert blocked["status"] == "blocked_in_progress"

        # Resume completes cleanly matching original pre-interruption baseline hashes
        resumed = await run_m03_identity_migration(
            users_col=db["users"],
            kbs_col=db["knowledge_bases"],
            sessions_col=db["sessions"],
            oauth_exchanges_col=db["oauth_exchanges"],
            chats_col=db["chats"],
            docs_col=db["documents"],
            migration_col=db["migration_state"],
            db_handle=db,
            chunks_collection_name="documents",
            dry_run=False,
            resume=True,
        )
        assert resumed["status"] == "ok"
        assert resumed["integrity_verified"] is True
        assert resumed["post_content_hashes"] == state["baseline"]["content_hashes"]

    asyncio.run(_with_m03_db(scenario, setup_indexes=False))


def test_migration_blocks_orphans_conflicts_collisions_and_ambiguity_with_zero_writes():
    async def scenario(db):
        # 1. Orphaned chunk
        await db["users"].insert_one({"email": "valid@example.com", "fullname": "Valid", "auth_provider": "password"})
        await db["documents"].insert_one({"user_email": "ghost@example.com", "filename": "orphan.pdf", "text": "x"})
        res_orphan = await run_m03_identity_migration(
            users_col=db["users"],
            kbs_col=db["knowledge_bases"],
            sessions_col=db["sessions"],
            oauth_exchanges_col=db["oauth_exchanges"],
            chats_col=db["chats"],
            docs_col=db["documents"],
            migration_col=db["migration_state"],
            dry_run=False,
            skip_write_fence=True,
        )
        assert res_orphan["status"] == "blocked_orphaned_ownership"
        assert res_orphan["preflight"]["orphaned_ownership"]["chunks"] == 1
        assert (await db["users"].find_one({"email": "valid@example.com"})).get("user_id") is None

        # 2. Conflicting ownership (chat user_id vs user_email disagree)
        await _drop_all_collections(db)
        await db["users"].insert_many(
            [
                {"user_id": "u-alice", "email": "alice@example.com", "fullname": "A", "auth_provider": "password"},
                {"user_id": "u-bob", "email": "bob@example.com", "fullname": "B", "auth_provider": "password"},
            ]
        )
        await db["chats"].insert_one({"chat_id": "c-conflict", "user_id": "u-alice", "user_email": "bob@example.com", "messages": []})
        res_conf = await run_m03_identity_migration(
            users_col=db["users"],
            kbs_col=db["knowledge_bases"],
            sessions_col=db["sessions"],
            oauth_exchanges_col=db["oauth_exchanges"],
            chats_col=db["chats"],
            docs_col=db["documents"],
            migration_col=db["migration_state"],
            dry_run=False,
            skip_write_fence=True,
        )
        assert res_conf["status"] == "blocked_conflicting_ownership"
        assert res_conf["preflight"]["conflicting_ownership"]["chats"] == 1
        assert await db["knowledge_bases"].count_documents({}) == 0

        # 3. Ambiguous mixed-auth account blocks unless include_quarantined=True
        await _drop_all_collections(db)
        await db["users"].insert_one(
            {
                "email": "mixed@example.com",
                "fullname": "Mixed",
                "hashed_password": "h",
                "auth_provider": "google",
                "provider_id": "g-mix",
            }
        )
        res_amb = await run_m03_identity_migration(
            users_col=db["users"],
            kbs_col=db["knowledge_bases"],
            sessions_col=db["sessions"],
            oauth_exchanges_col=db["oauth_exchanges"],
            chats_col=db["chats"],
            docs_col=db["documents"],
            migration_col=db["migration_state"],
            dry_run=False,
            skip_write_fence=True,
        )
        assert res_amb["status"] == "blocked_ambiguous_ownership"
        assert res_amb["preflight"]["ambiguous_mixed_auth"] == 1
        assert await db["knowledge_bases"].count_documents({}) == 0

        res_q = await run_m03_identity_migration(
            users_col=db["users"],
            kbs_col=db["knowledge_bases"],
            sessions_col=db["sessions"],
            oauth_exchanges_col=db["oauth_exchanges"],
            chats_col=db["chats"],
            docs_col=db["documents"],
            migration_col=db["migration_state"],
            dry_run=False,
            include_quarantined=True,
            skip_write_fence=True,
        )
        assert res_q["status"] == "ok"

        # 4. Baseline drift during --resume detects external concurrent mutation and fails closed
        await _drop_all_collections(db)
        await db["users"].insert_one({"email": "drift@example.com", "fullname": "Drift", "auth_provider": "password"})
        await db["documents"].insert_one({"user_email": "drift@example.com", "filename": "base.pdf", "text": "orig", "embedding": [0.1] * 4})

        async def crash_early(phase: str):
            if phase == "users_done":
                raise RuntimeError("stop")

        with pytest.raises(RuntimeError):
            await run_m03_identity_migration(
                users_col=db["users"],
                kbs_col=db["knowledge_bases"],
                sessions_col=db["sessions"],
                oauth_exchanges_col=db["oauth_exchanges"],
                chats_col=db["chats"],
                docs_col=db["documents"],
                migration_col=db["migration_state"],
                dry_run=False,
                skip_write_fence=True,
                on_phase_complete=crash_early,
            )
        # External concurrent write occurs while migration is interrupted
        await db["documents"].insert_one({"user_email": "drift@example.com", "filename": "rogue.pdf", "text": "skew"})
        drift_res = await run_m03_identity_migration(
            users_col=db["users"],
            kbs_col=db["knowledge_bases"],
            sessions_col=db["sessions"],
            oauth_exchanges_col=db["oauth_exchanges"],
            chats_col=db["chats"],
            docs_col=db["documents"],
            migration_col=db["migration_state"],
            dry_run=False,
            resume=True,
            skip_write_fence=True,
        )
        assert drift_res["status"] == "failed_concurrent_write"

    asyncio.run(_with_m03_db(scenario, setup_indexes=False))


# ---------------------------------------------------------------------------
# 4. Provisioning Script on Standard MongoDB & Real Atlas Local $vectorSearch
# ---------------------------------------------------------------------------


def test_provision_script_reports_unsupported_on_standard_mongo7():
    dry = pvi.provision_vector_index(uri=TEST_MONGO_URI, db_name=TEST_DB_NAME, apply=False)
    assert dry["status"] == "unsupported"
    assert dry["action"] == "unsupported"
    rc_apply = pvi.main(["--uri", TEST_MONGO_URI, "--db", TEST_DB_NAME, "--apply"])
    assert rc_apply == 1


async def _atlas_local_real_vector_search_scenario():
    _validate_atlas_local_target(ATLAS_LOCAL_URI)

    client = AsyncIOMotorClient(ATLAS_LOCAL_URI, serverSelectionTimeoutMS=5000)
    db = client[TEST_DB_NAME]
    try:
        await client.admin.command("ping")
        await _drop_all_collections(db)

        # Create collections & insert synthetic multi-tenant chunks across users & KBs with exact orthogonal vectors
        await db["documents"].insert_many(
            [
                {
                    "chunk_id": "chk-a-def-1",
                    "doc_id": "doc-a-def",
                    "user_id": "uid-atlas-alice",
                    "kb_id": "kb-alice-default",
                    "filename": "handbook.pdf",
                    "page": 1,
                    "chunk_index": 0,
                    "text": "Alice default KB contains public onboarding steps.",
                    "embedding": [1.0] + [0.0] * 767,
                    "embedding_provider": "jina",
                    "embedding_model": "jina-embeddings-v3",
                    "embedding_dimensions": 768,
                },
                {
                    "chunk_id": "chk-a-work-1",
                    "doc_id": "doc-a-work",
                    "user_id": "uid-atlas-alice",
                    "kb_id": "kb-alice-work",
                    "filename": "budget.pdf",
                    "page": 1,
                    "chunk_index": 0,
                    "text": "Alice work KB contains confidential budget 999.",
                    "embedding": [1.0] + [0.0] * 767,
                    "embedding_provider": "jina",
                    "embedding_model": "jina-embeddings-v3",
                    "embedding_dimensions": 768,
                },
                {
                    "chunk_id": "chk-a-work-other-model",
                    "doc_id": "doc-a-work-v2",
                    "user_id": "uid-atlas-alice",
                    "kb_id": "kb-alice-work",
                    "filename": "legacy_embed.pdf",
                    "page": 1,
                    "chunk_index": 0,
                    "text": "Wrong embedding model secret token.",
                    "embedding": [1.0] + [0.0] * 767,
                    "embedding_provider": "jina",
                    "embedding_model": "other-model",
                    "embedding_dimensions": 768,
                },
                {
                    "chunk_id": "chk-b-def-1",
                    "doc_id": "doc-b-def",
                    "user_id": "uid-atlas-bob",
                    "kb_id": "kb-bob-default",
                    "filename": "bob_secret.pdf",
                    "page": 1,
                    "chunk_index": 0,
                    "text": "Bob secret strategy 777.",
                    "embedding": [1.0] + [0.0] * 767,
                    "embedding_provider": "jina",
                    "embedding_model": "jina-embeddings-v3",
                    "embedding_dimensions": 768,
                },
            ]
        )

        # Provision checked-in vector_index.json reproducibly via CLI helper in subprocess/thread
        prov = await asyncio.to_thread(
            pvi.provision_vector_index,
            uri=ATLAS_LOCAL_URI,
            db_name=TEST_DB_NAME,
            collection_name="documents",
            apply=True,
            wait=True,
            timeout_seconds=90.0,
        )
        assert prov["status"] == "ok", prov
        assert prov["queryable"] is True

        # Wait briefly if mongot needs a moment to index newly inserted documents
        query_vec = [1.0] + [0.0] * 767

        async def _run_real_search(user_id: str, kb_id: str, target_doc_id: str | None = None):
            captured_prompt = ""
            from tests.evals.protocol import completion, response_json
            mock_resp = completion(response_json("Answer from retrieved chunk."))
            mock_llm = MagicMock()

            async def _fake_chat(*args, **kwargs):
                nonlocal captured_prompt
                captured_prompt = "\n".join(m["content"] for m in kwargs["messages"])
                return mock_resp

            mock_llm.chat.completions.create = _fake_chat
            with (
                patch.dict(
                    os.environ,
                    {
                        "PROVIDER_PRIVACY_APPROVALS": "gemini,groq,jina",
                        "JINA_API_KEY": "synthetic-jina-key",
                    },
                ),
                patch.object(database.standalone_store(), "collection", db["documents"]),
                patch.object(database.standalone_store(), "document_registry", db["document_registry"]),
                patch.object(database.standalone_store(), "migration_state_collection", db["migration_state"]),
                patch("embeddings.JinaEmbeddingProvider.embed_query", new_callable=AsyncMock, return_value=query_vec),
                patch("llm_providers.ProviderClients.get_provider_client", return_value=(mock_llm, "gemini", "gemini-2.5-flash")),
            ):
                ans = await services.generate_chat_response(
                    "Tell me the details",
                    user_id,
                    kb_id,
                    target_doc_id=target_doc_id, structured=True,
                )
            return ans, captured_prompt

        # Poll until mongot indexes all 4 docs (fast on local docker)
        for _ in range(20):
            _, prompt_work = await _run_real_search("uid-atlas-alice", "kb-alice-work")
            if "confidential budget 999" in prompt_work:
                break
            await asyncio.sleep(0.5)

        ans_work, prompt_work = await _run_real_search("uid-atlas-alice", "kb-alice-work")
        assert "confidential budget 999" in prompt_work
        assert "public onboarding steps" not in prompt_work
        assert "Bob secret strategy 777" not in prompt_work
        assert "Wrong embedding model secret token" not in prompt_work
        assert [citation.filename for citation in ans_work.citations] == ["budget.pdf"]

        ans_def, prompt_def = await _run_real_search("uid-atlas-alice", "kb-alice-default")
        assert "public onboarding steps" in prompt_def
        assert "confidential budget 999" not in prompt_def
        assert "Bob secret strategy 777" not in prompt_def
        assert [citation.filename for citation in ans_def.citations] == ["handbook.pdf"]

        # Filter explicitly by doc_id must return zero matches for a doc belonging to another KB
        _, prompt_cross_doc = await _run_real_search(
            "uid-atlas-alice", "kb-alice-work", target_doc_id="doc-a-def"
        )
        assert "public onboarding steps" not in prompt_cross_doc
        assert "confidential budget 999" not in prompt_cross_doc
    finally:
        await _drop_all_collections(db)
        client.close()


def test_atlas_local_real_vector_search_isolation():
    if not ATLAS_LOCAL_URI:
        pytest.skip("M03_ATLAS_LOCAL_URI not set; real Atlas Local $vectorSearch test skipped.")
    asyncio.run(_atlas_local_real_vector_search_scenario())


# ---------------------------------------------------------------------------
# 5. M-03R1 Deterministic Regressions (R01, R02, R03, R04)
# ---------------------------------------------------------------------------


def test_r01_ownership_reassignment_security_drift_malformed_ids_and_kb_metadata_drift():
    async def _seed_interrupted_db(db):
        await _drop_all_collections(db)
        now = datetime.now(timezone.utc)
        await db["users"].insert_one(
            {
                "email": "r01@example.com",
                "fullname": "R01 User",
                "hashed_password": "pw-hash-orig",
                "auth_provider": "password",
                "email_verified": True,
                "ownership_verified": True,
            }
        )
        await db["sessions"].insert_one(
            {"sid": "sid-r01", "user_email": "r01@example.com", "expires_at": now + timedelta(hours=1), "revoked_at": None}
        )
        await db["chats"].insert_one(
            {"chat_id": "chat-r01", "user_email": "r01@example.com", "title": "R01 Chat", "messages": [{"role": "user", "content": "hi"}]}
        )
        await db["documents"].insert_one(
            {
                "user_email": "r01@example.com",
                "filename": "r01.pdf",
                "page": 1,
                "chunk_index": 0,
                "text": "immutable text",
                "embedding": [0.3] * 4,
            }
        )

        async def _crash_sessions(phase: str):
            if phase == "sessions_done":
                raise RuntimeError("Simulated crash at sessions_done")

        with pytest.raises(RuntimeError, match="Simulated crash"):
            await run_m03_identity_migration(
                users_col=db["users"],
                kbs_col=db["knowledge_bases"],
                sessions_col=db["sessions"],
                oauth_exchanges_col=db["oauth_exchanges"],
                chats_col=db["chats"],
                docs_col=db["documents"],
                migration_col=db["migration_state"],
                db_handle=db,
                chunks_collection_name="documents",
                dry_run=False,
                skip_write_fence=True,
                on_phase_complete=_crash_sessions,
            )

    async def scenario(db):
        # 1. Malformed IDs & ambiguous grouping rejected BEFORE any writes
        await db["users"].insert_one({"email": "badid@example.com", "fullname": "Bad", "user_id": "badid@example.com"})
        res_bad_uid = await run_m03_identity_migration(
            users_col=db["users"],
            kbs_col=db["knowledge_bases"],
            sessions_col=db["sessions"],
            oauth_exchanges_col=db["oauth_exchanges"],
            chats_col=db["chats"],
            docs_col=db["documents"],
            migration_col=db["migration_state"],
            dry_run=False,
            skip_write_fence=True,
        )
        assert res_bad_uid["status"] == "blocked_invalid_prerequisites"
        assert await db["knowledge_bases"].count_documents({}) == 0

        # ensure_m03_indexes also rejects malformed IDs on startup
        await _drop_all_collections(db)
        await db["users"].insert_one({"email": "ok@example.com", "fullname": "OK", "user_id": "  padded-id  "})
        with pytest.raises(RuntimeError, match="Malformed immutable identifier"):
            await database.ensure_m03_indexes(
                users_col=db["users"],
                kbs_col=db["knowledge_bases"],
                sessions_col=db["sessions"],
                oauth_exchanges_col=db["oauth_exchanges"],
                chats_col=db["chats"],
                docs_col=db["documents"],
                migration_col=db["migration_state"],
            )

        # Ambiguous document grouping (duplicate chunk_index) rejected with zero writes
        await _drop_all_collections(db)
        await db["users"].insert_one({"email": "amb@example.com", "fullname": "Amb"})
        await db["documents"].insert_many(
            [
                {"user_email": "amb@example.com", "filename": "dup.pdf", "page": 1, "chunk_index": 0, "text": "v1"},
                {"user_email": "amb@example.com", "filename": "dup.pdf", "page": 1, "chunk_index": 0, "text": "v2"},
            ]
        )
        res_amb = await run_m03_identity_migration(
            users_col=db["users"],
            kbs_col=db["knowledge_bases"],
            sessions_col=db["sessions"],
            oauth_exchanges_col=db["oauth_exchanges"],
            chats_col=db["chats"],
            docs_col=db["documents"],
            migration_col=db["migration_state"],
            dry_run=False,
            skip_write_fence=True,
        )
        assert res_amb["status"] == "blocked_conflicting_ownership"
        assert (await db["users"].find_one({"email": "amb@example.com"})).get("user_id") is None

        # 2. Verify persisted expected_mappings + catch tampered additive user_id on --resume
        await _seed_interrupted_db(db)
        state = await db["migration_state"].find_one({"_id": "m03_identity_migration"})
        assert "expected_mappings" in state and state["expected_mappings_digest"]

        # Tamper with already-written users.user_id between crash and --resume
        await db["users"].update_one({"email": "r01@example.com"}, {"$set": {"user_id": "forged-uid-999"}})
        res_tamper_uid = await run_m03_identity_migration(
            users_col=db["users"],
            kbs_col=db["knowledge_bases"],
            sessions_col=db["sessions"],
            oauth_exchanges_col=db["oauth_exchanges"],
            chats_col=db["chats"],
            docs_col=db["documents"],
            migration_col=db["migration_state"],
            dry_run=False,
            resume=True,
            skip_write_fence=True,
        )
        assert res_tamper_uid["status"] == "failed_concurrent_write"

        # 3. Catch security-critical field drift (hashed_password mutation) on --resume
        await _seed_interrupted_db(db)
        await db["users"].update_one({"email": "r01@example.com"}, {"$set": {"hashed_password": "tampered-password-hash"}})
        res_sec = await run_m03_identity_migration(
            users_col=db["users"],
            kbs_col=db["knowledge_bases"],
            sessions_col=db["sessions"],
            oauth_exchanges_col=db["oauth_exchanges"],
            chats_col=db["chats"],
            docs_col=db["documents"],
            migration_col=db["migration_state"],
            dry_run=False,
            resume=True,
            skip_write_fence=True,
        )
        assert res_sec["status"] == "failed_concurrent_write"

        # 4. Catch KB metadata drift on --resume
        await _seed_interrupted_db(db)
        await db["knowledge_bases"].update_one({"is_default": True}, {"$set": {"name": "HijackedKB", "name_canonical": "hijackedkb"}})
        res_kb = await run_m03_identity_migration(
            users_col=db["users"],
            kbs_col=db["knowledge_bases"],
            sessions_col=db["sessions"],
            oauth_exchanges_col=db["oauth_exchanges"],
            chats_col=db["chats"],
            docs_col=db["documents"],
            migration_col=db["migration_state"],
            dry_run=False,
            resume=True,
            skip_write_fence=True,
        )
        assert res_kb["status"] == "failed_concurrent_write"

        # 5. Catch ownership reassignment on chat record between crash and --resume
        await _seed_interrupted_db(db)
        await db["chats"].update_one({"chat_id": "chat-r01"}, {"$set": {"user_email": "attacker@example.com"}})
        res_own = await run_m03_identity_migration(
            users_col=db["users"],
            kbs_col=db["knowledge_bases"],
            sessions_col=db["sessions"],
            oauth_exchanges_col=db["oauth_exchanges"],
            chats_col=db["chats"],
            docs_col=db["documents"],
            migration_col=db["migration_state"],
            dry_run=False,
            resume=True,
            skip_write_fence=True,
        )
        assert res_own["status"] == "failed_concurrent_write"

        # 6. Clean interrupted run preserves legitimate additive Phase 1-3 writes & expected KB ID
        await _seed_interrupted_db(db)
        clean_state = await db["migration_state"].find_one({"_id": "m03_identity_migration"})
        expected_uid = next(iter(clean_state["expected_mappings"]["users"].values()))["expected_user_id"]
        expected_kb_id = clean_state["expected_mappings"]["expected_default_kbs"][expected_uid]["kb_id"]
        res_ok = await run_m03_identity_migration(
            users_col=db["users"],
            kbs_col=db["knowledge_bases"],
            sessions_col=db["sessions"],
            oauth_exchanges_col=db["oauth_exchanges"],
            chats_col=db["chats"],
            docs_col=db["documents"],
            migration_col=db["migration_state"],
            db_handle=db,
            chunks_collection_name="documents",
            dry_run=False,
            resume=True,
        )
        assert res_ok["status"] == "ok"
        assert (await db["users"].find_one({"email": "r01@example.com"}))["user_id"] == expected_uid
        assert (await db["knowledge_bases"].find_one({"user_id": expected_uid, "is_default": True}))["kb_id"] == expected_kb_id

    asyncio.run(_with_m03_db(scenario, setup_indexes=False))


def test_r02_competing_migrations_ttl_drift_validators_and_index_failure():
    async def scenario(db):
        now = datetime.now(timezone.utc)

        async def _seed_basic():
            await _drop_all_collections(db)
            await db["users"].insert_one({"email": "r02@example.com", "fullname": "R02 User", "auth_provider": "password"})
            await db["sessions"].insert_one({"sid": "sid-r02", "user_email": "r02@example.com", "expires_at": now + timedelta(hours=1), "revoked_at": None})
            await db["chats"].insert_one({"chat_id": "chat-r02", "user_email": "r02@example.com", "messages": []})
            await db["documents"].insert_one({"user_email": "r02@example.com", "filename": "f.pdf", "page": 1, "chunk_index": 0, "text": "t"})

        # 1. Competing concurrent --apply runs & active runner blocking concurrent --resume
        await _seed_basic()
        entered_phase = asyncio.Event()
        release_phase = asyncio.Event()
        concurrent_resume_result = {}

        async def _pause_at_sessions(phase: str):
            if phase == "sessions_done":
                entered_phase.set()
                concurrent_resume_result["res"] = await run_m03_identity_migration(
                    users_col=db["users"],
                    kbs_col=db["knowledge_bases"],
                    sessions_col=db["sessions"],
                    oauth_exchanges_col=db["oauth_exchanges"],
                    chats_col=db["chats"],
                    docs_col=db["documents"],
                    migration_col=db["migration_state"],
                    db_handle=db,
                    chunks_collection_name="documents",
                    dry_run=False,
                    resume=True,
                )
                await release_phase.wait()

        async def _runner_1():
            return await run_m03_identity_migration(
                users_col=db["users"],
                kbs_col=db["knowledge_bases"],
                sessions_col=db["sessions"],
                oauth_exchanges_col=db["oauth_exchanges"],
                chats_col=db["chats"],
                docs_col=db["documents"],
                migration_col=db["migration_state"],
                db_handle=db,
                chunks_collection_name="documents",
                dry_run=False,
                on_phase_complete=_pause_at_sessions,
            )

        async def _runner_2_apply():
            await entered_phase.wait()
            try:
                return await run_m03_identity_migration(
                    users_col=db["users"],
                    kbs_col=db["knowledge_bases"],
                    sessions_col=db["sessions"],
                    oauth_exchanges_col=db["oauth_exchanges"],
                    chats_col=db["chats"],
                    docs_col=db["documents"],
                    migration_col=db["migration_state"],
                    db_handle=db,
                    chunks_collection_name="documents",
                    dry_run=False,
                )
            finally:
                release_phase.set()

        r1, r2 = await asyncio.gather(_runner_1(), _runner_2_apply())
        assert sorted([r1["status"], r2["status"]]) == ["blocked_in_progress", "ok"]
        assert concurrent_resume_result["res"]["status"] == "blocked_in_progress"

        # 2. Competing concurrent --resume runs after an interruption
        await _seed_basic()

        async def _crash_early(phase: str):
            if phase == "users_done":
                raise RuntimeError("crash")

        with pytest.raises(RuntimeError):
            await run_m03_identity_migration(
                users_col=db["users"],
                kbs_col=db["knowledge_bases"],
                sessions_col=db["sessions"],
                oauth_exchanges_col=db["oauth_exchanges"],
                chats_col=db["chats"],
                docs_col=db["documents"],
                migration_col=db["migration_state"],
                db_handle=db,
                chunks_collection_name="documents",
                dry_run=False,
                on_phase_complete=_crash_early,
            )

        resume_entered = asyncio.Event()
        resume_release = asyncio.Event()

        async def _pause_resume(phase: str):
            if phase == "kbs_done":
                resume_entered.set()
                await resume_release.wait()

        async def _resumer_1():
            return await run_m03_identity_migration(
                users_col=db["users"],
                kbs_col=db["knowledge_bases"],
                sessions_col=db["sessions"],
                oauth_exchanges_col=db["oauth_exchanges"],
                chats_col=db["chats"],
                docs_col=db["documents"],
                migration_col=db["migration_state"],
                db_handle=db,
                chunks_collection_name="documents",
                dry_run=False,
                resume=True,
                on_phase_complete=_pause_resume,
            )

        async def _resumer_2():
            await resume_entered.wait()
            try:
                return await run_m03_identity_migration(
                    users_col=db["users"],
                    kbs_col=db["knowledge_bases"],
                    sessions_col=db["sessions"],
                    oauth_exchanges_col=db["oauth_exchanges"],
                    chats_col=db["chats"],
                    docs_col=db["documents"],
                    migration_col=db["migration_state"],
                    db_handle=db,
                    chunks_collection_name="documents",
                    dry_run=False,
                    resume=True,
                )
            finally:
                resume_release.set()

        rr1, rr2 = await asyncio.gather(_resumer_1(), _resumer_2())
        assert sorted([rr1["status"], rr2["status"]]) == ["blocked_in_progress", "ok"]

        # 3. Moderate validator DOES allow updates to existing invalid docs (stopped writers required)
        await _drop_all_collections(db)
        await db["users"].insert_one({"email": "mod@example.com", "fullname": "Legacy Before Fence"})
        await apply_m03_write_fence(db, chunks_collection_name="documents", validation_level="moderate")
        # New insert without user_id is blocked
        with pytest.raises(WriteError):
            await db["users"].insert_one({"email": "new@example.com", "fullname": "New Without UID"})
        # Update to existing unmigrated doc still succeeds under moderate (proving why writers must be stopped!)
        upd_mod = await db["users"].update_one({"email": "mod@example.com"}, {"$set": {"fullname": "Mutated By Legacy Writer"}})
        assert upd_mod.modified_count == 1

        # 4. TTL background reaper drift detection (both during live TTL monitor pause AND mid-phase conditional write)
        await _drop_all_collections(db)
        await db["users"].insert_one({"email": "ttl@example.com", "fullname": "TTL User", "auth_provider": "password"})
        await db["sessions"].create_index("expires_at", expireAfterSeconds=0, name="ttl_sessions_expires_at")
        await db["sessions"].insert_one({"sid": "sid-ttl-exp", "user_email": "ttl@example.com", "expires_at": now + timedelta(seconds=15), "revoked_at": None})

        # (a) Simulated TTL deletion right before Phase 3 -> conditional write catches matched_count == 0
        async def _delete_session_at_kbs(phase: str):
            if phase == "kbs_done":
                await db["sessions"].delete_one({"sid": "sid-ttl-exp"})

        res_ttl_cond = await run_m03_identity_migration(
            users_col=db["users"],
            kbs_col=db["knowledge_bases"],
            sessions_col=db["sessions"],
            oauth_exchanges_col=db["oauth_exchanges"],
            chats_col=db["chats"],
            docs_col=db["documents"],
            migration_col=db["migration_state"],
            dry_run=False,
            skip_write_fence=True,
            on_phase_complete=_delete_session_at_kbs,
        )
        assert res_ttl_cond["status"] == "failed_concurrent_write"
        assert (await db["migration_state"].find_one({"_id": "m03_identity_migration"}))["status"] == "failed_integrity"

        # (b) Real MongoDB TTL background reaper deleting expired session between interruption & --resume
        await _drop_all_collections(db)
        await db["users"].insert_one({"email": "ttl2@example.com", "fullname": "TTL2", "auth_provider": "password"})
        await db["sessions"].create_index("expires_at", expireAfterSeconds=0, name="ttl_sessions_expires_at")
        # Future enough to pass Phase 0 snapshot cleanly, expires right as crash triggers (ttlMonitorSleepSecs=1 in container)
        await db["sessions"].insert_one(
            {"sid": "sid-real-ttl", "user_email": "ttl2@example.com", "expires_at": datetime.now(timezone.utc) + timedelta(seconds=1), "revoked_at": None}
        )
        with pytest.raises(RuntimeError):
            await run_m03_identity_migration(
                users_col=db["users"],
                kbs_col=db["knowledge_bases"],
                sessions_col=db["sessions"],
                oauth_exchanges_col=db["oauth_exchanges"],
                chats_col=db["chats"],
                docs_col=db["documents"],
                migration_col=db["migration_state"],
                dry_run=False,
                skip_write_fence=True,
                on_phase_complete=_crash_early,
            )
        # Wait up to 4s for mongod's real background TTL monitor (or skip wait if already reaped)
        for _ in range(40):
            if await db["sessions"].count_documents({"sid": "sid-real-ttl"}) == 0:
                break
            await asyncio.sleep(0.1)
        assert await db["sessions"].count_documents({"sid": "sid-real-ttl"}) == 0
        res_real_ttl = await run_m03_identity_migration(
            users_col=db["users"],
            kbs_col=db["knowledge_bases"],
            sessions_col=db["sessions"],
            oauth_exchanges_col=db["oauth_exchanges"],
            chats_col=db["chats"],
            docs_col=db["documents"],
            migration_col=db["migration_state"],
            dry_run=False,
            resume=True,
            skip_write_fence=True,
        )
        assert res_real_ttl["status"] == "failed_concurrent_write"

        # 5. Preserve non-conflicting existing validator; fail closed on conflicting validator BEFORE writes
        await _drop_all_collections(db)
        await db.create_collection(
            "users",
            validator={"$jsonSchema": {"required": ["tenant_tag"], "properties": {"tenant_tag": {"bsonType": "string"}}}},
            validationLevel="strict",
            validationAction="error",
        )
        await db["users"].insert_one({"email": "custom@example.com", "fullname": "Custom", "tenant_tag": "eu-west"})
        res_pres = await run_m03_identity_migration(
            users_col=db["users"],
            kbs_col=db["knowledge_bases"],
            sessions_col=db["sessions"],
            oauth_exchanges_col=db["oauth_exchanges"],
            chats_col=db["chats"],
            docs_col=db["documents"],
            migration_col=db["migration_state"],
            db_handle=db,
            chunks_collection_name="documents",
            dry_run=False,
        )
        assert res_pres["status"] == "ok"
        assert res_pres["write_fence"]["users"]["preserved_existing_validator"] is True
        # Both custom tenant_tag AND M-03 user_id constraints are enforced by MongoDB!
        with pytest.raises(WriteError):
            await db["users"].insert_one({"user_id": "u-no-tag", "email": "not@example.com"})
        with pytest.raises(WriteError):
            await db["users"].insert_one({"email": "no-uid@example.com", "tenant_tag": "eu-west"})

        # Conflicting validator fails BEFORE writing user_id or provisioning KBs
        await _drop_all_collections(db)
        await db.create_collection(
            "users",
            validator={"$jsonSchema": {"properties": {"user_id": {"bsonType": "int"}}}},
            validationLevel="strict",
            validationAction="error",
        )
        await db["users"].insert_one({"email": "conflict@example.com", "fullname": "Conflict"})
        res_conf = await run_m03_identity_migration(
            users_col=db["users"],
            kbs_col=db["knowledge_bases"],
            sessions_col=db["sessions"],
            oauth_exchanges_col=db["oauth_exchanges"],
            chats_col=db["chats"],
            docs_col=db["documents"],
            migration_col=db["migration_state"],
            db_handle=db,
            chunks_collection_name="documents",
            dry_run=False,
        )
        assert res_conf["status"] == "blocked_validator_conflict"
        assert (await db["users"].find_one({"email": "conflict@example.com"})).get("user_id") is None
        assert await db["knowledge_bases"].count_documents({}) == 0

        # 6. Index creation failure MUST leave migration_state != 'completed' and startup fail-closed
        await _seed_basic()
        await db["users"].create_index("user_id", unique=False, name="uniq_users_user_id")
        res_idx_fail = await run_m03_identity_migration(
            users_col=db["users"],
            kbs_col=db["knowledge_bases"],
            sessions_col=db["sessions"],
            oauth_exchanges_col=db["oauth_exchanges"],
            chats_col=db["chats"],
            docs_col=db["documents"],
            migration_col=db["migration_state"],
            db_handle=db,
            chunks_collection_name="documents",
            dry_run=False,
        )
        assert res_idx_fail["status"] == "failed_integrity"
        assert res_idx_fail["integrity_verified"] is False
        st_fail = await db["migration_state"].find_one({"_id": "m03_identity_migration"})
        assert st_fail["status"] == "failed_integrity"
        assert st_fail.get("integrity_verified") is False
        with pytest.raises(RuntimeError, match="migration state"):
            await database.ensure_m03_indexes(
                users_col=db["users"],
                kbs_col=db["knowledge_bases"],
                sessions_col=db["sessions"],
                oauth_exchanges_col=db["oauth_exchanges"],
                chats_col=db["chats"],
                docs_col=db["documents"],
                migration_col=db["migration_state"],
            )

    asyncio.run(_with_m03_db(scenario, setup_indexes=False))


def test_r03_concurrent_kb_deletion_upload_chat_and_partial_failure_recovery():
    async def scenario(db):
        fake_emb_provider = MagicMock()
        fake_emb_provider.provider_id = "jina"
        fake_emb_provider.model_id = "jina-embeddings-v3"
        fake_emb_provider.dimensions = 768

        async def _slow_embed(texts):
            await asyncio.sleep(0.08)
            return [[0.2] * 768 for _ in texts]

        fake_emb_provider.embed_documents = _slow_embed

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost:8000") as ac:
            alice = await _register_user(ac, "Alice R03", "alice.r03@example.com")
            headers = {
                "Authorization": f"Bearer {alice['access_token']}",
                **(await _csrf_headers(ac)),
            }

            # 1. Concurrent DELETE /api/kbs/{kb_id} racing slow /upload, /api/chats/new, /chat, and duplicate DELETE
            race_kb_id = (await ac.post("/api/kbs", json={"name": "RaceKB"}, headers=headers)).json()["kb_id"]

            import llm_providers

            with (
                patch.dict(
                    os.environ,
                    {
                        "PROVIDER_PRIVACY_APPROVALS": "gemini,groq,jina",
                        "JINA_API_KEY": "synthetic-jina-key",
                        "GEMINI_API_KEY": "synthetic-gemini-key",
                        "LLM_GEMINI_ENABLED": "true",
                    },
                ),
                patch.object(runtime.llm, "default_provider", "gemini"),
                patch.object(runtime.llm, "default_model", "gemini-2.5-flash"),
                patch.object(runtime.llm.registry["gemini"], "enabled", True),
                patch("app.domains.ingestion._read_pdf", return_value=([{"page": 1, "text": "Racing chunk content"}], 1)),
                patch("embeddings.EmbeddingClients.get_embedding_provider", return_value=fake_emb_provider),
                patch.object(runtime.retrieval, "generate_chat_response", new_callable=AsyncMock, return_value="Race answer"),
                patch.object(runtime.retrieval, "generate_auto_title", new_callable=AsyncMock, return_value="Race Title"),
            ):
                async def _delayed_delete():
                    await asyncio.sleep(0.03)
                    return await ac.delete(f"/api/kbs/{race_kb_id}", headers=headers)

                up_task = ac.post(
                    "/upload",
                    data={"kb_id": race_kb_id},
                    files={"file": ("race.pdf", b"%PDF-1.4\n%%EOF", "application/pdf")},
                    headers=headers,
                )
                chat_new_task = ac.post("/api/chats/new", json={"kb_id": race_kb_id}, headers=headers)
                chat_task = ac.post(
                    "/chat",
                    json={"message": "hello race", "kb_id": race_kb_id, "provider": "gemini", "model": "gemini-2.5-flash"},
                    headers=headers,
                )
                del1_task = _delayed_delete()
                del2_task = _delayed_delete()

                res_up, res_new_c, res_chat, res_del1, res_del2 = await asyncio.gather(
                    up_task, chat_new_task, chat_task, del1_task, del2_task
                )

            assert sorted([res_del1.status_code, res_del2.status_code]) in ([200, 404], [200, 409])
            for r in (res_up, res_new_c, res_chat):
                assert r.status_code in (200, 404, 409), r.text

            # Critical invariant: ZERO orphaned chunks or chats remain and KB is gone!
            assert await db["documents"].count_documents({"kb_id": race_kb_id}) == 0
            assert await db["document_registry"].count_documents({"kb_id": race_kb_id}) == 0
            assert await db["chats"].count_documents({"kb_id": race_kb_id}) == 0
            assert await db["knowledge_bases"].count_documents({"kb_id": race_kb_id}) == 0

            # 2. Partial deletion failure MUST NOT return 200, keeps 'deleting' tombstone, blocks writers, and recovers on retry
            rec_kb_id = (await ac.post("/api/kbs", json={"name": "RecoverKB"}, headers=headers)).json()["kb_id"]
            with (
                patch("app.domains.ingestion._read_pdf", return_value=([{"page": 1, "text": "Recoverable doc"}], 1)),
                patch("embeddings.EmbeddingClients.get_embedding_provider", return_value=fake_emb_provider),
            ):
                up_rec = await ac.post(
                    "/upload",
                    data={"kb_id": rec_kb_id},
                    files={"file": ("rec.pdf", b"%PDF-1.4\n%%EOF", "application/pdf")},
                    headers=headers,
                )
                assert up_rec.status_code == 200
            assert (await ac.post("/api/chats/new", json={"kb_id": rec_kb_id}, headers=headers)).status_code == 200

            with patch.object(runtime.mongo.chats_collection, "delete_many", new_callable=AsyncMock, side_effect=RuntimeError("Injected partial failure")):
                partial_res = await ac.delete(f"/api/kbs/{rec_kb_id}", headers=headers)
            assert partial_res.status_code == 500

            tombstone = await db["knowledge_bases"].find_one({"kb_id": rec_kb_id})
            assert tombstone is not None
            assert tombstone["status"] == "deleting"
            assert tombstone["delete_in_flight"] is False
            assert await db["chats"].count_documents({"kb_id": rec_kb_id}) == 1

            # Active KB list hides tombstone; writers/mutations fail closed (409) while deleting
            kbs_listed = (await ac.get("/api/kbs", headers={"Authorization": f"Bearer {alice['access_token']}", "Origin": "http://localhost:5173"})).json()
            assert all(k["kb_id"] != rec_kb_id for k in kbs_listed)
            assert (await ac.post("/api/chats/new", json={"kb_id": rec_kb_id}, headers=headers)).status_code == 409
            assert (
                await ac.post(
                    "/upload",
                    data={"kb_id": rec_kb_id},
                    files={"file": ("blocked.pdf", b"%PDF-1.4\n%%EOF", "application/pdf")},
                    headers=headers,
                )
            ).status_code == 409

            # Retry DELETE /api/kbs/{kb_id} recovers completely and removes remaining chats + tombstone
            retry_res = await ac.delete(f"/api/kbs/{rec_kb_id}", headers=headers)
            assert retry_res.status_code == 200
            assert await db["documents"].count_documents({"kb_id": rec_kb_id}) == 0
            assert await db["document_registry"].count_documents({"kb_id": rec_kb_id}) == 0
            assert await db["chats"].count_documents({"kb_id": rec_kb_id}) == 0
            assert await db["knowledge_bases"].count_documents({"kb_id": rec_kb_id}) == 0

    asyncio.run(_with_m03_db(scenario))


def test_r04_supported_pre_traffic_rollback_preserves_data_and_blocks_post_traffic():
    async def scenario(db):
        now = datetime.now(timezone.utc)
        # Seed pre-M-03 DB with custom user validator + rich M-02b records
        await db.create_collection(
            "users",
            validator={"$jsonSchema": {"required": ["email"], "properties": {"tenant_region": {"bsonType": "string"}}}},
            validationLevel="strict",
            validationAction="error",
        )
        await db["users"].insert_one(
            {
                "email": "rollback@example.com",
                "fullname": "Rollback User",
                "hashed_password": "h-rb",
                "auth_provider": "password",
                "tenant_region": "us-east",
            }
        )
        await db["sessions"].insert_one(
            {"sid": "sid-rb", "user_email": "rollback@example.com", "expires_at": now + timedelta(hours=1), "revoked_at": None}
        )
        await db["oauth_exchanges"].insert_one(
            {"code_hash": "hash-rb", "user_email": "rollback@example.com", "origin": "http://localhost:5173", "expires_at": now + timedelta(minutes=5)}
        )
        citation = "Answer.\n\n### 📚 Sources:\n- **manual.pdf** (Page 1)"
        await db["chats"].insert_one(
            {
                "chat_id": "chat-rb",
                "user_email": "rollback@example.com",
                "title": "Manual Q&A",
                "messages": [{"role": "user", "content": "q"}, {"role": "assistant", "content": citation}],
            }
        )
        await db["documents"].insert_many(
            [
                {"user_email": "rollback@example.com", "filename": "manual.pdf", "page": 1, "chunk_index": 0, "text": "chunk1", "embedding": [0.4] * 4},
                {"user_email": "rollback@example.com", "filename": "manual.pdf", "page": 2, "chunk_index": 1, "text": "chunk2", "embedding": [0.5] * 4},
            ]
        )

        # Capture baseline & apply M-03 migration
        mig = await run_m03_identity_migration(
            users_col=db["users"],
            kbs_col=db["knowledge_bases"],
            sessions_col=db["sessions"],
            oauth_exchanges_col=db["oauth_exchanges"],
            chats_col=db["chats"],
            docs_col=db["documents"],
            migration_col=db["migration_state"],
            db_handle=db,
            chunks_collection_name="documents",
            dry_run=False,
        )
        assert mig["status"] == "ok"

        # 1. Prove naive rollback (only turning validator off without dropping uniq_chunks_chunk_id/uniq_users_user_id) FAILS M-02b writes!
        await db.command({"collMod": "documents", "validator": {}, "validationLevel": "off"})
        await db["documents"].insert_one({"user_email": "rollback@example.com", "filename": "m02_write.pdf", "page": 1, "text": "c1"})
        with pytest.raises(DuplicateKeyError):
            await db["documents"].insert_one({"user_email": "rollback@example.com", "filename": "m02_write.pdf", "page": 2, "text": "c2"})
        await db["documents"].delete_many({"filename": "m02_write.pdf"})
        await db.command({"collMod": "documents", "validator": {"$jsonSchema": {"required": ["chunk_id", "doc_id", "user_id", "kb_id", "filename"]}}, "validationLevel": "strict", "validationAction": "error"})

        # 2. Supported pre-traffic rollback preserves 100% of baseline content, restores custom validator, & restores M-02b reads/writes
        rb = await rollback_m03_pre_traffic(
            users_col=db["users"],
            kbs_col=db["knowledge_bases"],
            sessions_col=db["sessions"],
            oauth_exchanges_col=db["oauth_exchanges"],
            chats_col=db["chats"],
            docs_col=db["documents"],
            migration_col=db["migration_state"],
            db_handle=db,
            chunks_collection_name="documents",
            dry_run=False,
        )
        assert rb["status"] == "ok"
        assert rb["data_preserved"] is True
        assert rb["post_rollback_content_hashes"] == mig["baseline_content_hashes"]
        assert (await db["chats"].find_one({"user_email": "rollback@example.com"}))["messages"][1]["content"] == citation
        assert await db["documents"].count_documents({"user_email": "rollback@example.com", "filename": "manual.pdf"}) == 2
        assert await db["knowledge_bases"].count_documents({}) == 0

        # Pre-existing custom validator on users is restored!
        with pytest.raises(WriteError):
            await db["users"].insert_one({"email": "badregion@example.com", "tenant_region": 12345})
        # M-02b style writes lacking user_id and chunk_id now succeed without DuplicateKeyError!
        await db["users"].insert_one({"email": "m02user@example.com", "fullname": "M02 User", "tenant_region": "us-west"})
        await db["documents"].insert_many(
            [
                {"user_email": "m02user@example.com", "filename": "m02.pdf", "page": 1, "chunk_index": 0, "text": "a"},
                {"user_email": "m02user@example.com", "filename": "m02.pdf", "page": 2, "chunk_index": 1, "text": "b"},
            ]
        )

        # 3. Re-migrate forward, then simulate live M-03 post-cutover traffic -> rollback MUST refuse (unsupported without snapshot!)
        await db["users"].delete_one({"email": "m02user@example.com"})
        await db["documents"].delete_many({"user_email": "m02user@example.com"})
        mig2 = await run_m03_identity_migration(
            users_col=db["users"],
            kbs_col=db["knowledge_bases"],
            sessions_col=db["sessions"],
            oauth_exchanges_col=db["oauth_exchanges"],
            chats_col=db["chats"],
            docs_col=db["documents"],
            migration_col=db["migration_state"],
            db_handle=db,
            chunks_collection_name="documents",
            dry_run=False,
        )
        assert mig2["status"] == "ok"
        rb_u = await db["users"].find_one({"email": "rollback@example.com"})
        rb_kb = await db["knowledge_bases"].find_one({"user_id": rb_u["user_id"], "is_default": True})
        # Live M-03 write (omits user_email cleanly)
        await db["documents"].insert_one(
            {
                "chunk_id": "post-cutover-chk-1",
                "doc_id": "post-cutover-doc-1",
                "user_id": rb_u["user_id"],
                "kb_id": rb_kb["kb_id"],
                "filename": "post_m03.pdf",
                "page": 1,
                "text": "post-cutover M-03 data",
            }
        )
        blocked_rb = await rollback_m03_pre_traffic(
            users_col=db["users"],
            kbs_col=db["knowledge_bases"],
            sessions_col=db["sessions"],
            oauth_exchanges_col=db["oauth_exchanges"],
            chats_col=db["chats"],
            docs_col=db["documents"],
            migration_col=db["migration_state"],
            db_handle=db,
            chunks_collection_name="documents",
            dry_run=False,
        )
        assert blocked_rb["status"] == "blocked_post_cutover_writes"
        # Also prove pre-M-03 email query would miss post-M-03 chunk
        assert await db["documents"].count_documents({"user_email": "rollback@example.com", "filename": "post_m03.pdf"}) == 0

    asyncio.run(_with_m03_db(scenario, setup_indexes=False))


# ---------------------------------------------------------------------------
# 6. M-03R2 Residual Concurrency & Recovery Regressions
# ---------------------------------------------------------------------------


def test_r01_expired_ownership_with_still_active_runner():
    async def scenario(db):
        now = datetime.now(timezone.utc)
        await db["users"].insert_one({"email": "r01_exp@example.com", "fullname": "R01 Exp", "auth_provider": "password"})
        await db["sessions"].insert_one({"sid": "sid-r01-exp", "user_email": "r01_exp@example.com", "expires_at": now + timedelta(hours=1), "revoked_at": None})

        entered = asyncio.Event()
        release = asyncio.Event()
        takeover_results = {}

        async def _pause_with_expired_lease(phase: str):
            if phase == "sessions_done":
                # Simulate lease_expires_at in the past while Runner 1 is still alive
                await db["migration_state"].update_one(
                    {"_id": "m03_identity_migration"},
                    {"$set": {"lease_expires_at": datetime.now(timezone.utc) - timedelta(seconds=60)}},
                )
                entered.set()
                await release.wait()

        async def _runner_1():
            return await run_m03_identity_migration(
                users_col=db["users"],
                kbs_col=db["knowledge_bases"],
                sessions_col=db["sessions"],
                oauth_exchanges_col=db["oauth_exchanges"],
                chats_col=db["chats"],
                docs_col=db["documents"],
                migration_col=db["migration_state"],
                db_handle=db,
                chunks_collection_name="documents",
                dry_run=False,
                on_phase_complete=_pause_with_expired_lease,
            )

        async def _runner_2():
            await entered.wait()
            try:
                takeover_results["resume"] = await run_m03_identity_migration(
                    users_col=db["users"],
                    kbs_col=db["knowledge_bases"],
                    sessions_col=db["sessions"],
                    oauth_exchanges_col=db["oauth_exchanges"],
                    chats_col=db["chats"],
                    docs_col=db["documents"],
                    migration_col=db["migration_state"],
                    dry_run=False,
                    resume=True,
                    skip_write_fence=True,
                )
                takeover_results["apply"] = await run_m03_identity_migration(
                    users_col=db["users"],
                    kbs_col=db["knowledge_bases"],
                    sessions_col=db["sessions"],
                    oauth_exchanges_col=db["oauth_exchanges"],
                    chats_col=db["chats"],
                    docs_col=db["documents"],
                    migration_col=db["migration_state"],
                    dry_run=False,
                    resume=False,
                    skip_write_fence=True,
                )
            finally:
                release.set()

        r1, _ = await asyncio.gather(_runner_1(), _runner_2())
        assert r1["status"] == "ok"
        assert takeover_results["resume"]["status"] == "blocked_in_progress"
        assert takeover_results["apply"]["status"] == "blocked_in_progress"

        # Explicit offline recovery (force_recover_lock=True) recovers a dead-runner stale lock
        await db["migration_state"].update_one(
            {"_id": "m03_identity_migration"},
            {"$set": {"status": "running", "lock_active": True, "owner_token": "dead-runner-tok-1"}},
        )
        rec = await run_m03_identity_migration(
            users_col=db["users"],
            kbs_col=db["knowledge_bases"],
            sessions_col=db["sessions"],
            oauth_exchanges_col=db["oauth_exchanges"],
            chats_col=db["chats"],
            docs_col=db["documents"],
            migration_col=db["migration_state"],
            db_handle=db,
            chunks_collection_name="documents",
            dry_run=False,
            resume=True,
            force_recover_lock=True,
            expected_owner_token="dead-runner-tok-1",
        )
        assert rec["status"] == "ok"

    asyncio.run(_with_m03_db(scenario, setup_indexes=False))


def test_r02_delayed_kb_writes_beyond_lease_expiry_and_failed_compensation():
    async def scenario(db):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost:8000") as ac:
            alice = await _register_user(ac, "Alice R02", "alice.r02_lease@example.com")
            headers = {
                "Authorization": f"Bearer {alice['access_token']}",
                **(await _csrf_headers(ac)),
            }
            kb_id = (await ac.post("/api/kbs", json={"name": "LeaseKB"}, headers=headers)).json()["kb_id"]

            # Inject an expired active_write_leases entry (simulating slow writer beyond lease expiry)
            expired_ts = datetime.now(timezone.utc) - timedelta(seconds=120)
            await db["knowledge_bases"].update_one(
                {"kb_id": kb_id},
                {"$set": {"active_write_leases.slow-writer-1": expired_ts}},
            )

            # DELETE must NOT treat expired lease as writer termination; must drain/fail 409 & preserve KB
            with patch.object(knowledge_bases, "KB_DELETE_DRAIN_TIMEOUT_SECONDS", 0.1):
                del_res = await ac.delete(f"/api/kbs/{kb_id}", headers=headers)
            assert del_res.status_code == 409
            kb_doc = await db["knowledge_bases"].find_one({"kb_id": kb_id})
            assert kb_doc is not None and kb_doc["status"] == "deleting"

            # Once writer releases lease, retry DELETE completes cleanly
            await db["knowledge_bases"].update_one(
                {"kb_id": kb_id},
                {"$unset": {"active_write_leases.slow-writer-1": ""}},
            )
            retry_res = await ac.delete(f"/api/kbs/{kb_id}", headers=headers)
            assert retry_res.status_code == 200
            assert await db["knowledge_bases"].count_documents({"kb_id": kb_id}) == 0

    asyncio.run(_with_m03_db(scenario))


def test_r03_competing_migration_rollback_and_interrupted_rollback_recovery():
    async def scenario(db):
        now = datetime.now(timezone.utc)
        await db["users"].insert_one({"email": "rb_race@example.com", "fullname": "RB Race", "auth_provider": "password"})
        await db["sessions"].insert_one({"sid": "sid-rb-race", "user_email": "rb_race@example.com", "expires_at": now + timedelta(hours=1)})
        await db["chats"].insert_one({"chat_id": "chat-rb-race", "user_email": "rb_race@example.com", "messages": []})
        await db["documents"].insert_one({"user_email": "rb_race@example.com", "filename": "rb.pdf", "page": 1, "chunk_index": 0, "text": "t"})

        mig = await run_m03_identity_migration(
            users_col=db["users"],
            kbs_col=db["knowledge_bases"],
            sessions_col=db["sessions"],
            oauth_exchanges_col=db["oauth_exchanges"],
            chats_col=db["chats"],
            docs_col=db["documents"],
            migration_col=db["migration_state"],
            db_handle=db,
            chunks_collection_name="documents",
            dry_run=False,
        )
        assert mig["status"] == "ok"

        entered = asyncio.Event()
        release = asyncio.Event()
        competing = {}

        async def _pause_rb(phase: str):
            if phase == "validators_restored":
                entered.set()
                await release.wait()

        async def _rb_1():
            return await rollback_m03_pre_traffic(
                users_col=db["users"],
                kbs_col=db["knowledge_bases"],
                sessions_col=db["sessions"],
                oauth_exchanges_col=db["oauth_exchanges"],
                chats_col=db["chats"],
                docs_col=db["documents"],
                migration_col=db["migration_state"],
                db_handle=db,
                chunks_collection_name="documents",
                dry_run=False,
                on_phase_complete=_pause_rb,
            )

        async def _competing_ops():
            await entered.wait()
            try:
                competing["mig"] = await run_m03_identity_migration(
                    users_col=db["users"],
                    kbs_col=db["knowledge_bases"],
                    sessions_col=db["sessions"],
                    oauth_exchanges_col=db["oauth_exchanges"],
                    chats_col=db["chats"],
                    docs_col=db["documents"],
                    migration_col=db["migration_state"],
                    dry_run=False,
                    skip_write_fence=True,
                )
                competing["rb2"] = await rollback_m03_pre_traffic(
                    users_col=db["users"],
                    kbs_col=db["knowledge_bases"],
                    sessions_col=db["sessions"],
                    oauth_exchanges_col=db["oauth_exchanges"],
                    chats_col=db["chats"],
                    docs_col=db["documents"],
                    migration_col=db["migration_state"],
                    db_handle=db,
                    chunks_collection_name="documents",
                    dry_run=False,
                )
                with pytest.raises(RuntimeError, match="migration state"):
                    await database.ensure_m03_indexes(
                        users_col=db["users"],
                        kbs_col=db["knowledge_bases"],
                        sessions_col=db["sessions"],
                        oauth_exchanges_col=db["oauth_exchanges"],
                        chats_col=db["chats"],
                        docs_col=db["documents"],
                        migration_col=db["migration_state"],
                    )
            finally:
                release.set()

        rb1, _ = await asyncio.gather(_rb_1(), _competing_ops())
        assert rb1["status"] == "ok"
        assert competing["mig"]["status"] == "blocked_rollback_in_progress"
        assert competing["rb2"]["status"] == "blocked_in_progress"

        # Test interrupted rollback recovery
        mig2 = await run_m03_identity_migration(
            users_col=db["users"],
            kbs_col=db["knowledge_bases"],
            sessions_col=db["sessions"],
            oauth_exchanges_col=db["oauth_exchanges"],
            chats_col=db["chats"],
            docs_col=db["documents"],
            migration_col=db["migration_state"],
            db_handle=db,
            chunks_collection_name="documents",
            dry_run=False,
        )
        assert mig2["status"] == "ok"

        async def _crash_rb(phase: str):
            if phase == "indexes_dropped":
                raise RuntimeError("Simulated rollback crash")

        with pytest.raises(RuntimeError, match="Simulated rollback crash"):
            await rollback_m03_pre_traffic(
                users_col=db["users"],
                kbs_col=db["knowledge_bases"],
                sessions_col=db["sessions"],
                oauth_exchanges_col=db["oauth_exchanges"],
                chats_col=db["chats"],
                docs_col=db["documents"],
                migration_col=db["migration_state"],
                db_handle=db,
                chunks_collection_name="documents",
                dry_run=False,
                on_phase_complete=_crash_rb,
            )
        st = await db["migration_state"].find_one({"_id": "m03_identity_migration"})
        assert st["status"] == "rolling_back"
        assert st["lock_active"] is False

        # Startup stays blocked during incomplete rollback
        with pytest.raises(RuntimeError, match="migration state"):
            await database.ensure_m03_indexes(
                users_col=db["users"],
                kbs_col=db["knowledge_bases"],
                sessions_col=db["sessions"],
                oauth_exchanges_col=db["oauth_exchanges"],
                chats_col=db["chats"],
                docs_col=db["documents"],
                migration_col=db["migration_state"],
            )

        # Retry rollback recovers cleanly
        rb_rec = await rollback_m03_pre_traffic(
            users_col=db["users"],
            kbs_col=db["knowledge_bases"],
            sessions_col=db["sessions"],
            oauth_exchanges_col=db["oauth_exchanges"],
            chats_col=db["chats"],
            docs_col=db["documents"],
            migration_col=db["migration_state"],
            db_handle=db,
            chunks_collection_name="documents",
            dry_run=False,
        )
        assert rb_rec["status"] == "ok"
        assert rb_rec["data_preserved"] is True

    asyncio.run(_with_m03_db(scenario, setup_indexes=False))


def test_r04_ttl_drift_during_final_index_verification():
    async def scenario(db):
        now = datetime.now(timezone.utc)
        await db["users"].insert_one({"email": "ttl_idx@example.com", "fullname": "TTL Idx", "auth_provider": "password"})
        await db["sessions"].insert_one({"sid": "sid-ttl-idx", "user_email": "ttl_idx@example.com", "expires_at": now + timedelta(hours=1), "revoked_at": None})

        import migrations.m03_identity_migration as m03_mod

        orig_ensure = m03_mod.ensure_m03_indexes

        async def _ttl_delete_during_indexes(*args, **kwargs):
            res = await orig_ensure(*args, **kwargs)
            await db["sessions"].delete_one({"sid": "sid-ttl-idx"})
            return res

        with patch.object(m03_mod, "ensure_m03_indexes", side_effect=_ttl_delete_during_indexes):
            mig = await run_m03_identity_migration(
                users_col=db["users"],
                kbs_col=db["knowledge_bases"],
                sessions_col=db["sessions"],
                oauth_exchanges_col=db["oauth_exchanges"],
                chats_col=db["chats"],
                docs_col=db["documents"],
                migration_col=db["migration_state"],
                db_handle=db,
                chunks_collection_name="documents",
                dry_run=False,
            )

        assert mig["status"] == "failed_integrity"
        assert mig["integrity_verified"] is False
        st = await db["migration_state"].find_one({"_id": "m03_identity_migration"})
        assert st["status"] == "failed_integrity"

    asyncio.run(_with_m03_db(scenario, setup_indexes=False))


# ---------------------------------------------------------------------------
# 7. M-03R3 Stranded Lock Offline CAS Recovery & Cancellation/Compensation
# ---------------------------------------------------------------------------


def test_r3_stranded_kb_locks_offline_cas_recovery_and_cancellation_safety():
    async def scenario(db):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost:8000") as ac:
            alice = await _register_user(ac, "Alice R3", "alice.r3@example.com")
            headers = {
                "Authorization": f"Bearer {alice['access_token']}",
                **(await _csrf_headers(ac)),
            }
            kb_id = (await ac.post("/api/kbs", json={"name": "StrandedKB"}, headers=headers)).json()["kb_id"]

            # 1. Simulate hard-crashed DELETE + stranded writer lease (no finally cleanup)
            await db["knowledge_bases"].update_one(
                {"kb_id": kb_id},
                {
                    "$set": {
                        "status": "deleting",
                        "delete_in_flight": True,
                        "delete_token": "stranded-del-tok-1",
                        "active_write_leases.stranded-lease-1": datetime.now(timezone.utc) - timedelta(hours=1),
                    }
                },
            )

            # Must fail closed without explicit offline confirmation
            with pytest.raises(ValueError, match="writers_stopped_confirmed"):
                await recover_stranded_kb_locks(
                    user_id=alice["user"]["user_id"],
                    kb_id=kb_id,
                    expected_delete_token="stranded-del-tok-1",
                    writers_stopped_confirmed=False,
                    db_writes_drained_confirmed=True,
                    kbs_col=db["knowledge_bases"],
                )

            # Wrong expected-owner CAS must be rejected
            wrong_cas = await recover_stranded_kb_locks(
                user_id=alice["user"]["user_id"],
                kb_id=kb_id,
                expected_delete_token="wrong-del-tok",
                expected_lease_ids=["stranded-lease-1"],
                writers_stopped_confirmed=True,
                db_writes_drained_confirmed=True,
                kbs_col=db["knowledge_bases"],
            )
            assert wrong_cas["status"] == "conflict_or_not_found"

            # Exact expected-owner CAS recovers cleanly while preserving 'deleting' tombstone
            ok_cas = await recover_stranded_kb_locks(
                user_id=alice["user"]["user_id"],
                kb_id=kb_id,
                expected_delete_token="stranded-del-tok-1",
                expected_lease_ids=["stranded-lease-1"],
                writers_stopped_confirmed=True,
                db_writes_drained_confirmed=True,
                kbs_col=db["knowledge_bases"],
            )
            assert ok_cas["status"] == "ok"
            kb_after = await db["knowledge_bases"].find_one({"kb_id": kb_id})
            assert kb_after["status"] == "deleting"
            assert kb_after["delete_in_flight"] is False
            assert not kb_after.get("active_write_leases")

            # Now DELETE completes cleanly
            del_res = await ac.delete(f"/api/kbs/{kb_id}", headers=headers)
            assert del_res.status_code == 200
            assert await db["knowledge_bases"].count_documents({"kb_id": kb_id}) == 0

            # 2. CancelledError during /upload must NOT unsafely release active_write_leases
            kb_cancel = (await ac.post("/api/kbs", json={"name": "CancelKB"}, headers=headers)).json()["kb_id"]
            with patch.object(runtime.ingestion, "process_and_store_document", new_callable=AsyncMock, side_effect=asyncio.CancelledError()):
                with pytest.raises((asyncio.CancelledError, RuntimeError)):
                    await ac.post(
                        "/upload",
                        data={"kb_id": kb_cancel},
                        files={"file": ("cancel.pdf", b"%PDF-1.4\n%%EOF", "application/pdf")},
                        headers=headers,
                    )
            kb_c_doc = await db["knowledge_bases"].find_one({"kb_id": kb_cancel})
            assert len(kb_c_doc.get("active_write_leases") or {}) == 1

    asyncio.run(_with_m03_db(scenario))


def test_r3_actual_delayed_insertion_and_injected_compensation_failure():
    async def scenario(db):
        fake_emb = MagicMock()
        fake_emb.provider_id = "jina"
        fake_emb.model_id = "jina-embeddings-v3"
        fake_emb.dimensions = 768
        fake_emb.embed_documents = AsyncMock(return_value=[[0.1] * 768])

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost:8000") as ac:
            alice = await _register_user(ac, "Alice Comp", "alice.comp@example.com")
            headers = {
                "Authorization": f"Bearer {alice['access_token']}",
                **(await _csrf_headers(ac)),
            }
            kb_id = (await ac.post("/api/kbs", json={"name": "CompKB"}, headers=headers)).json()["kb_id"]

            # Inject compensation failure when KB is marked deleting right before post-insert check
            orig_assert = runtime.kbs._assert_kb_active_for_write

            calls = 0

            async def _flip_deleting_after_insert(uid, kid):
                nonlocal calls
                calls += 1
                if calls >= 2:
                    await db["knowledge_bases"].update_one({"kb_id": kid}, {"$set": {"status": "deleting"}})
                await orig_assert(uid, kid)

            with (
                patch("app.domains.ingestion._read_pdf", return_value=([{"page": 1, "text": "Delayed chunk"}], 1)),
                patch("embeddings.EmbeddingClients.get_embedding_provider", return_value=fake_emb),
                patch.object(runtime.kbs, "_assert_kb_active_for_write", side_effect=_flip_deleting_after_insert),
                patch.object(runtime.mongo.collection, "delete_many", new_callable=AsyncMock, side_effect=RuntimeError("Compensation failed")),
            ):
                res = await ac.post(
                    "/upload",
                    data={"kb_id": kb_id},
                    files={"file": ("comp.pdf", b"%PDF-1.4\n%%EOF", "application/pdf")},
                    headers=headers,
                )
            # Must NOT report 200 when compensation fails
            assert res.status_code == 500

    asyncio.run(_with_m03_db(scenario))


def test_r3_hard_crashed_rollback_recovery_with_expected_owner_cas():
    async def scenario(db):
        now = datetime.now(timezone.utc)
        await db["users"].insert_one({"email": "rb_hard@example.com", "fullname": "RB Hard", "auth_provider": "password"})
        await db["sessions"].insert_one({"sid": "sid-rb-hard", "user_email": "rb_hard@example.com", "expires_at": now + timedelta(hours=1)})

        mig = await run_m03_identity_migration(
            users_col=db["users"],
            kbs_col=db["knowledge_bases"],
            sessions_col=db["sessions"],
            oauth_exchanges_col=db["oauth_exchanges"],
            chats_col=db["chats"],
            docs_col=db["documents"],
            migration_col=db["migration_state"],
            db_handle=db,
            chunks_collection_name="documents",
            dry_run=False,
        )
        assert mig["status"] == "ok"

        # Simulate hard-crashed rollback (lock_active=True, status='rolling_back', no finally cleanup)
        await db["migration_state"].update_one(
            {"_id": "m03_identity_migration"},
            {"$set": {"status": "rolling_back", "lock_active": True, "owner_token": "crashed-rb-token"}},
        )

        # Startup must fail closed
        with pytest.raises(RuntimeError, match="migration state"):
            await database.ensure_m03_indexes(
                users_col=db["users"],
                kbs_col=db["knowledge_bases"],
                sessions_col=db["sessions"],
                oauth_exchanges_col=db["oauth_exchanges"],
                chats_col=db["chats"],
                docs_col=db["documents"],
                migration_col=db["migration_state"],
            )

        # Normal retry without force_recover_lock must block
        blk = await rollback_m03_pre_traffic(
            users_col=db["users"],
            kbs_col=db["knowledge_bases"],
            sessions_col=db["sessions"],
            oauth_exchanges_col=db["oauth_exchanges"],
            chats_col=db["chats"],
            docs_col=db["documents"],
            migration_col=db["migration_state"],
            db_handle=db,
            chunks_collection_name="documents",
            dry_run=False,
        )
        assert blk["status"] == "blocked_in_progress"

        # Competing recovery with wrong expected_owner_token must block
        wrong_cas = await rollback_m03_pre_traffic(
            users_col=db["users"],
            kbs_col=db["knowledge_bases"],
            sessions_col=db["sessions"],
            oauth_exchanges_col=db["oauth_exchanges"],
            chats_col=db["chats"],
            docs_col=db["documents"],
            migration_col=db["migration_state"],
            db_handle=db,
            chunks_collection_name="documents",
            dry_run=False,
            force_recover_lock=True,
            expected_owner_token="wrong-token",
        )
        assert wrong_cas["status"] == "blocked_in_progress"

        # Exact expected_owner_token CAS recovers cleanly
        ok_rb = await rollback_m03_pre_traffic(
            users_col=db["users"],
            kbs_col=db["knowledge_bases"],
            sessions_col=db["sessions"],
            oauth_exchanges_col=db["oauth_exchanges"],
            chats_col=db["chats"],
            docs_col=db["documents"],
            migration_col=db["migration_state"],
            db_handle=db,
            chunks_collection_name="documents",
            dry_run=False,
            force_recover_lock=True,
            expected_owner_token="crashed-rb-token",
        )
        assert ok_rb["status"] == "ok"
        assert ok_rb["data_preserved"] is True

    asyncio.run(_with_m03_db(scenario, setup_indexes=False))


# ---------------------------------------------------------------------------
# 8. M-03R4 Mandatory CAS Token & Explicit Outcome Lease Tracking Regressions
# ---------------------------------------------------------------------------


def test_r4_missing_blank_wrong_and_consumed_owner_token_recovery_rejected():
    async def scenario(db):
        await db["users"].insert_one({"email": "r4_cas@example.com", "fullname": "R4 CAS", "auth_provider": "password"})
        mig = await run_m03_identity_migration(
            users_col=db["users"],
            kbs_col=db["knowledge_bases"],
            sessions_col=db["sessions"],
            oauth_exchanges_col=db["oauth_exchanges"],
            chats_col=db["chats"],
            docs_col=db["documents"],
            migration_col=db["migration_state"],
            db_handle=db,
            chunks_collection_name="documents",
            dry_run=False,
        )
        assert mig["status"] == "ok"

        # Simulate stranded migration lock
        await db["migration_state"].update_one(
            {"_id": "m03_identity_migration"},
            {"$set": {"status": "running", "lock_active": True, "owner_token": "tok-r4-mig"}},
        )
        for bad_tok in (None, "", "   ", "wrong-tok"):
            res = await run_m03_identity_migration(
                users_col=db["users"],
                kbs_col=db["knowledge_bases"],
                sessions_col=db["sessions"],
                oauth_exchanges_col=db["oauth_exchanges"],
                chats_col=db["chats"],
                docs_col=db["documents"],
                migration_col=db["migration_state"],
                dry_run=False,
                resume=True,
                force_recover_lock=True,
                expected_owner_token=bad_tok,
                skip_write_fence=True,
            )
            assert res["status"] in ("blocked_missing_expected_owner_token", "blocked_in_progress")

        # Competing recovery attempts: only 1 succeeds, the other is rejected
        r1, r2 = await asyncio.gather(
            run_m03_identity_migration(
                users_col=db["users"],
                kbs_col=db["knowledge_bases"],
                sessions_col=db["sessions"],
                oauth_exchanges_col=db["oauth_exchanges"],
                chats_col=db["chats"],
                docs_col=db["documents"],
                migration_col=db["migration_state"],
                db_handle=db,
                chunks_collection_name="documents",
                dry_run=False,
                resume=True,
                force_recover_lock=True,
                expected_owner_token="tok-r4-mig",
            ),
            run_m03_identity_migration(
                users_col=db["users"],
                kbs_col=db["knowledge_bases"],
                sessions_col=db["sessions"],
                oauth_exchanges_col=db["oauth_exchanges"],
                chats_col=db["chats"],
                docs_col=db["documents"],
                migration_col=db["migration_state"],
                db_handle=db,
                chunks_collection_name="documents",
                dry_run=False,
                resume=True,
                force_recover_lock=True,
                expected_owner_token="tok-r4-mig",
            ),
        )
        assert sorted([r1["status"], r2["status"]]) == ["blocked_in_progress", "ok"]

        # Previously consumed token 'tok-r4-mig' must be rejected on rollback recovery too
        await db["migration_state"].update_one(
            {"_id": "m03_identity_migration"},
            {"$set": {"status": "rolling_back", "lock_active": True, "owner_token": "tok-r4-rb"}},
        )
        for bad_tok in (None, "", "   ", "tok-r4-mig"):
            rb_bad = await rollback_m03_pre_traffic(
                users_col=db["users"],
                kbs_col=db["knowledge_bases"],
                sessions_col=db["sessions"],
                oauth_exchanges_col=db["oauth_exchanges"],
                chats_col=db["chats"],
                docs_col=db["documents"],
                migration_col=db["migration_state"],
                db_handle=db,
                chunks_collection_name="documents",
                dry_run=False,
                force_recover_lock=True,
                expected_owner_token=bad_tok,
            )
            assert rb_bad["status"] in ("blocked_missing_expected_owner_token", "blocked_in_progress")

    asyncio.run(_with_m03_db(scenario, setup_indexes=False))


def test_r4_delayed_insertion_compensation_failure_blocks_deletion_and_recovers_zero_orphans():
    async def scenario(db):
        fake_emb = MagicMock()
        fake_emb.provider_id = "jina"
        fake_emb.model_id = "jina-embeddings-v3"
        fake_emb.dimensions = 768
        fake_emb.embed_documents = AsyncMock(return_value=[[0.1] * 768])

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost:8000") as ac:
            alice = await _register_user(ac, "Alice R4", "alice.r4@example.com")
            headers = {
                "Authorization": f"Bearer {alice['access_token']}",
                **(await _csrf_headers(ac)),
            }
            kb_id = (await ac.post("/api/kbs", json={"name": "R4CompKB"}, headers=headers)).json()["kb_id"]

            orig_assert = runtime.kbs._assert_kb_active_for_write
            calls = 0

            async def _flip_deleting(uid, kid):
                nonlocal calls
                calls += 1
                if calls >= 2:
                    await db["knowledge_bases"].update_one({"kb_id": kid}, {"$set": {"status": "deleting"}})
                await orig_assert(uid, kid)

            with (
                patch("app.domains.ingestion._read_pdf", return_value=([{"page": 1, "text": "R4 delayed"}], 1)),
                patch("embeddings.EmbeddingClients.get_embedding_provider", return_value=fake_emb),
                patch.object(runtime.kbs, "_assert_kb_active_for_write", side_effect=_flip_deleting),
                patch.object(runtime.mongo.collection, "delete_many", new_callable=AsyncMock, side_effect=RuntimeError("Comp fail")),
            ):
                up_res = await ac.post(
                    "/upload",
                    data={"kb_id": kb_id},
                    files={"file": ("r4.pdf", b"%PDF-1.4\n%%EOF", "application/pdf")},
                    headers=headers,
                )
            assert up_res.status_code == 500

            # Lease must be retained, blocking DELETE /api/kbs/{kb_id}
            kb_doc = await db["knowledge_bases"].find_one({"kb_id": kb_id})
            leases = list((kb_doc.get("active_write_leases") or {}).keys())
            assert len(leases) == 1

            with patch.object(knowledge_bases, "KB_DELETE_DRAIN_TIMEOUT_SECONDS", 0.1):
                del_blk = await ac.delete(f"/api/kbs/{kb_id}", headers=headers)
            assert del_blk.status_code == 409

            # Offline recovery clears the stranded lease, then DELETE succeeds with 0 orphans
            rec = await recover_stranded_kb_locks(
                user_id=alice["user"]["user_id"],
                kb_id=kb_id,
                expected_lease_ids=leases,
                writers_stopped_confirmed=True,
                db_writes_drained_confirmed=True,
                kbs_col=db["knowledge_bases"],
            )
            assert rec["status"] == "ok"

            del_ok = await ac.delete(f"/api/kbs/{kb_id}", headers=headers)
            assert del_ok.status_code == 200
            assert await db["documents"].count_documents({"kb_id": kb_id}) == 0
            assert await db["chats"].count_documents({"kb_id": kb_id}) == 0
            assert await db["knowledge_bases"].count_documents({"kb_id": kb_id}) == 0

    asyncio.run(_with_m03_db(scenario))


def test_r4_1_chat_compensation_failure_retains_lease_and_recovers_zero_orphans(monkeypatch):
    monkeypatch.setenv("PROVIDER_PRIVACY_APPROVALS", "gemini,groq,jina")
    monkeypatch.setenv("LLM_GEMINI_ENABLED", "true")
    monkeypatch.setenv("GEMINI_API_KEY", "mock-gemini-api-key")
    monkeypatch.setenv("LLM_GROQ_ENABLED", "true")
    monkeypatch.setenv("GROQ_API_KEY", "mock-groq-api-key")
    monkeypatch.setenv("EMBEDDING_PROVIDER", "jina")
    monkeypatch.setenv("JINA_API_KEY", "mock-jina-api-key")
    async def scenario(db):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as ac:
            alice = await _register_user(ac, "Alice R4 Chat", "alice-r4-chat@example.com", "StrongPass!123")
            headers = {"Authorization": f"Bearer {alice['access_token']}", "X-CSRF-Token": alice["csrf_token"], "Origin": "http://localhost:5173"}
            kb_res = await ac.post("/api/kbs", json={"name": "R4 Chat Comp"}, headers=headers)
            assert kb_res.status_code == 200
            kb_id = kb_res.json()["kb_id"]

            fake_emb = AsyncMock()
            fake_emb.provider = "jina"
            fake_emb.model = "jina-embeddings-v3"
            fake_emb.dimensions = 768
            fake_emb.embed_query = AsyncMock(return_value=[0.1] * 768)

            fake_llm = AsyncMock()
            fake_llm.generate_answer = AsyncMock(return_value="Mocked answer")

            orig_assert = runtime.kbs._assert_kb_active_for_write
            call_count = 0

            async def _flip_on_second(uid: str, kid: str):
                nonlocal call_count
                call_count += 1
                if call_count == 2:
                    await db["knowledge_bases"].update_one({"kb_id": kid}, {"$set": {"status": "deleting"}})
                    raise HTTPException(status_code=409, detail="Knowledge base is being deleted")
                return await orig_assert(uid, kid)

            with (
                patch.object(runtime.llm, "resolve_provider", return_value=("gemini", "gemini-2.5-flash", "https://generativelanguage.googleapis.com/v1beta/openai/")),
                patch.object(runtime.kbs, "_assert_kb_active_for_write", side_effect=_flip_on_second),
                patch.object(runtime.retrieval, "generate_chat_response", new_callable=AsyncMock, return_value="Mocked answer"),
                patch.object(runtime.retrieval, "generate_auto_title", new_callable=AsyncMock, return_value="Mocked title"),
                patch.object(runtime.mongo.chats_collection, "delete_one", new_callable=AsyncMock, side_effect=RuntimeError("Chat comp fail")),
            ):
                chat_res = await ac.post(
                    "/chat",
                    json={"message": "hello", "kb_id": kb_id},
                    headers=headers,
                )
            assert chat_res.status_code == 409, chat_res.text

            kb_doc = await db["knowledge_bases"].find_one({"kb_id": kb_id})
            leases = list((kb_doc.get("active_write_leases") or {}).keys())
            assert len(leases) == 1

            with patch.object(knowledge_bases, "KB_DELETE_DRAIN_TIMEOUT_SECONDS", 0.1):
                del_blk = await ac.delete(f"/api/kbs/{kb_id}", headers=headers)
            assert del_blk.status_code == 409

            rec = await recover_stranded_kb_locks(
                user_id=alice["user"]["user_id"],
                kb_id=kb_id,
                expected_lease_ids=leases,
                writers_stopped_confirmed=True,
                db_writes_drained_confirmed=True,
                kbs_col=db["knowledge_bases"],
            )
            assert rec["status"] == "ok"

            del_ok = await ac.delete(f"/api/kbs/{kb_id}", headers=headers)
            assert del_ok.status_code == 200
            assert await db["chats"].count_documents({"kb_id": kb_id}) == 0
            assert await db["knowledge_bases"].count_documents({"kb_id": kb_id}) == 0

    asyncio.run(_with_m03_db(scenario))
