"""Real MongoDB 7.0 integration tests for M-01 security invariants.

Requires local MongoDB at mongodb://127.0.0.1:27028/cyphr_m01_test (or M01_TEST_MONGODB_URI).
Never loads production .env or contacts external services.
"""

import asyncio
import os
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient
from motor.motor_asyncio import AsyncIOMotorClient

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

TEST_MONGO_URI = os.environ.get(
    "M01_TEST_MONGODB_URI", "mongodb://127.0.0.1:27028/cyphr_m01_test"
)
TEST_DB_NAME = "cyphr_m01_test"
ALLOWED_TEST_DBS = {"cyphr_m01_test", "cyphr_m02_test"}


def _validate_test_db_target(uri: str, db_name: str) -> None:
    if db_name not in ALLOWED_TEST_DBS or uri not in {
        f"mongodb://127.0.0.1:27028/{db_name}",
        f"mongodb://localhost:27028/{db_name}",
    }:
        raise RuntimeError(
            f"Refusing non-allowlisted MongoDB test target (db={db_name!r})"
        )


_validate_test_db_target(TEST_MONGO_URI, TEST_DB_NAME)

_ENV_OVERRIDES = {
    "ENVIRONMENT": "development",
    "FRONTEND_URL": "http://localhost:5173",
    "BACKEND_URL": "http://localhost:8000",
    "MONGODB_URI": TEST_MONGO_URI,
    "JWT_SECRET_KEY": "test-jwt-secret-m01-mongo-integration-32bytes",
    "CSRF_SECRET": "test-csrf-secret-m01-mongo-integration-32bytes",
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
        from database import IndexReadiness  # noqa: E402
        from app.api import authentication
        from tests.app_support import make_test_app

        app = make_test_app()
        runtime = app.state.runtime
        from migrations.m01_identity_migration import run_m01_identity_migration  # noqa: E402
finally:
    for _k, _prev in _PRIOR_ENV.items():
        if _prev is None:
            os.environ.pop(_k, None)
        else:
            os.environ[_k] = _prev


@pytest.fixture(autouse=True)
def _restore_app_and_db_state():
    orig_db = (
        database.client,
        database.db,
        database.users_collection,
        database.knowledge_bases_collection,
        database.collection,
        database.chats_collection,
        database.sessions_collection,
        database.oauth_exchanges_collection,
        database.migration_state_collection,
        database.M01_INDEX_STATUS,
        database.M03_INDEX_STATUS,
    )
    orig_main = (
        runtime.mongo.users_collection,
        runtime.mongo.knowledge_bases_collection,
        runtime.mongo.collection,
        runtime.mongo.chats_collection,
        runtime.mongo.sessions_collection,
        runtime.mongo.oauth_exchanges_collection,
        runtime.mongo.migration_state_collection,
        runtime.mongo.document_registry,
        runtime.mongo.readiness,
        app.state.limiter.enabled,
    )
    with (
        patch.dict(os.environ, _ENV_OVERRIDES),
        patch.object(runtime.settings, "google_client_id", _ENV_OVERRIDES["GOOGLE_CLIENT_ID"]),
        patch.object(runtime.settings, "google_client_secret", _ENV_OVERRIDES["GOOGLE_CLIENT_SECRET"]),
        patch.object(runtime.settings, "github_client_id", _ENV_OVERRIDES["GITHUB_CLIENT_ID"]),
        patch.object(runtime.settings, "github_client_secret", _ENV_OVERRIDES["GITHUB_CLIENT_SECRET"]),
    ):
        yield
    (
        database.client,
        database.db,
        database.users_collection,
        database.knowledge_bases_collection,
        database.collection,
        database.chats_collection,
        database.sessions_collection,
        database.oauth_exchanges_collection,
        database.migration_state_collection,
        database.M01_INDEX_STATUS,
        database.M03_INDEX_STATUS,
    ) = orig_db
    (
        runtime.mongo.users_collection,
        runtime.mongo.knowledge_bases_collection,
        runtime.mongo.collection,
        runtime.mongo.chats_collection,
        runtime.mongo.sessions_collection,
        runtime.mongo.oauth_exchanges_collection,
        runtime.mongo.migration_state_collection,
        runtime.mongo.document_registry,
        runtime.mongo.readiness,
        app.state.limiter.enabled,
    ) = orig_main
    if hasattr(app.state.limiter, "_storage") and hasattr(app.state.limiter._storage, "reset"):
        app.state.limiter._storage.reset()


async def _reset_db():
    _validate_test_db_target(TEST_MONGO_URI, TEST_DB_NAME)
    client = AsyncIOMotorClient(TEST_MONGO_URI, serverSelectionTimeoutMS=3000)
    await client.drop_database(TEST_DB_NAME)
    db = client[TEST_DB_NAME]
    database.client = client
    database.db = db
    database.users_collection = db["users"]
    database.knowledge_bases_collection = db["knowledge_bases"]
    database.collection = db["documents"]
    database.chats_collection = db["chats"]
    database.sessions_collection = db["sessions"]
    database.oauth_exchanges_collection = db["oauth_exchanges"]
    database.migration_state_collection = db["migration_state"]
    database.M01_INDEX_STATUS = "uninitialized"
    database.M03_INDEX_STATUS = "uninitialized"

    runtime.mongo.readiness = IndexReadiness()
    runtime.mongo.users_collection = database.users_collection
    runtime.mongo.knowledge_bases_collection = database.knowledge_bases_collection
    runtime.mongo.collection = database.collection
    runtime.mongo.chats_collection = database.chats_collection
    runtime.mongo.sessions_collection = database.sessions_collection
    runtime.mongo.oauth_exchanges_collection = database.oauth_exchanges_collection
    runtime.mongo.migration_state_collection = database.migration_state_collection
    runtime.mongo.document_registry = db["document_registry"]
    if hasattr(app.state.limiter, "_storage") and hasattr(app.state.limiter._storage, "reset"):
        app.state.limiter._storage.reset()
    return client, db


def test_mongo_unique_indexes_and_concurrent_registration():
    async def _run():
        client, db = await _reset_db()
        try:
            await runtime.mongo.ensure_indexes()
            assert runtime.mongo.readiness.m01 == "ready"

            indexes = await db["users"].index_information()
            assert "uniq_users_email" in indexes
            assert indexes["uniq_users_email"].get("unique") is True
            assert "uniq_users_oauth_google" in indexes
            assert "uniq_users_oauth_github" in indexes

            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://localhost:8000") as ac:
                csrf_res = await ac.get("/api/csrf", headers={"Origin": "http://localhost:5173"})
                assert csrf_res.status_code == 200
                csrf_token = csrf_res.json()["csrf_token"]

                async def do_register(idx: int):
                    return await ac.post(
                        "/api/register",
                        headers={
                            "Origin": "http://localhost:5173",
                            "X-CSRF-Token": csrf_token,
                        },
                        json={
                            "fullname": f"Race User {idx}",
                            "email": "  Race.User@Example.COM ",
                            "password": "StrongPassword123!",
                        },
                    )

                responses = await asyncio.gather(*[do_register(i) for i in range(5)])
                statuses = [r.status_code for r in responses]
                assert statuses.count(200) == 1
                assert all(s in (200, 400, 409) for s in statuses)

            count = await db["users"].count_documents({"email": "race.user@example.com"})
            assert count == 1
        finally:
            client.close()


    asyncio.run(_run())

def test_mongo_migration_dry_run_apply_idempotency_and_interruption_recovery():
    async def _run():
        client, db = await _reset_db()
        try:
            await db["users"].insert_one(
                {
                    "email": "  Alice.Smith@Example.COM ",
                    "fullname": "Alice",
                    "hashed_password": "h",
                }
            )
            await db["documents"].insert_one(
                {"user_email": "  Alice.Smith@Example.COM ", "filename": "doc1.pdf"}
            )
            await db["chats"].insert_one(
                {"user_email": "  Alice.Smith@Example.COM ", "title": "Chat 1"}
            )

            # Dry-run must not mutate
            dry = await run_m01_identity_migration(users_col=db["users"], docs_col=db["documents"], chats_col=db["chats"], dry_run=True)
            assert dry["status"] in ("ok", "dry_run")
            assert (await db["users"].find_one({}))["email"] == "  Alice.Smith@Example.COM "

            # Apply
            applied = await run_m01_identity_migration(users_col=db["users"], docs_col=db["documents"], chats_col=db["chats"], dry_run=False)
            assert applied["status"] in ("ok", "applied")
            assert database.M01_INDEX_STATUS == "ready"
            assert (await db["users"].find_one({}))["email"] == "alice.smith@example.com"
            assert (await db["documents"].find_one({}))["user_email"] == "alice.smith@example.com"
            assert (await db["chats"].find_one({}))["user_email"] == "alice.smith@example.com"

            # Idempotent second run
            second = await run_m01_identity_migration(users_col=db["users"], docs_col=db["documents"], chats_col=db["chats"], dry_run=False)
            assert second["status"] in ("ok", "applied")
            assert (await db["users"].find_one({}))["email"] == "alice.smith@example.com"

            # Interruption recovery: simulate partial state where docs were updated but user wasn't
            await db["users"].drop_indexes()
            await db["users"].insert_one(
                {"email": "Bob.Jones@Example.COM", "fullname": "Bob", "hashed_password": "h"}
            )
            await db["documents"].insert_one(
                {"user_email": "bob.jones@example.com", "m01_migrated_from": "Bob.Jones@Example.COM", "filename": "bob.pdf"}
            )
            recovered = await run_m01_identity_migration(users_col=db["users"], docs_col=db["documents"], chats_col=db["chats"], dry_run=False)
            assert recovered["status"] in ("ok", "applied")
            assert (await db["users"].find_one({"fullname": "Bob"}))["email"] == "bob.jones@example.com"
        finally:
            client.close()


    asyncio.run(_run())

def test_mongo_orphan_records_never_inferred_or_transferred():
    async def _run():
        client, db = await _reset_db()
        try:
            await db["users"].insert_one(
                {"email": "owner@example.com", "fullname": "Owner", "hashed_password": "h"}
            )
            # Orphaned document with non-canonical email and no matching non-canonical user
            await db["documents"].insert_one(
                {"user_email": "Owner@Example.COM", "filename": "orphan.pdf"}
            )

            res = await run_m01_identity_migration(users_col=db["users"], docs_col=db["documents"], chats_col=db["chats"], dry_run=False)
            assert res["status"] in ("ok", "applied")
            assert res["orphan_ownership_candidates"] == 1
            orphan = await db["documents"].find_one({"filename": "orphan.pdf"})
            assert orphan["user_email"] == "Owner@Example.COM"
        finally:
            client.close()


    asyncio.run(_run())

def test_mongo_startup_rejects_unresolved_collisions():
    async def _run():
        client, db = await _reset_db()
        try:
            await db["users"].insert_many(
                [
                    {"email": "dup@example.com", "fullname": "A", "hashed_password": "h1"},
                    {"email": "dup@example.com", "fullname": "B", "hashed_password": "h2"},
                ]
            )
            with pytest.raises(RuntimeError):
                await runtime.mongo.ensure_indexes()
            assert runtime.mongo.readiness.m01 == "failed"

            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://localhost:8000") as ac:
                me = await ac.get("/api/chats", headers={"Origin": "http://localhost:5173"})
                assert me.status_code == 503
        finally:
            client.close()


    asyncio.run(_run())

def test_mongo_session_bound_csrf_rotation_and_oauth_replay():
    async def _run():
        client, db = await _reset_db()
        try:
            await runtime.mongo.ensure_indexes()
            app.state.limiter.enabled = False
            app.state.limiter.enabled = False
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://localhost:8000") as ac:
                # 1. Get initial CSRF
                r0 = await ac.get("/api/csrf", headers={"Origin": "http://localhost:5173"})
                csrf0 = r0.json()["csrf_token"]

                # 2. Register (rotates CSRF)
                reg = await ac.post(
                    "/api/register",
                    headers={"Origin": "http://localhost:5173", "X-CSRF-Token": csrf0},
                    json={
                        "fullname": "CSRF User",
                        "email": "csrf@example.com",
                        "password": "StrongPassword123!",
                    },
                )
                assert reg.status_code == 200
                csrf1 = reg.json()["csrf_token"]
                assert csrf1 != csrf0

                # 3. Old CSRF token must fail on /api/logout
                bad_logout = await ac.post(
                    "/api/logout",
                    headers={"Origin": "http://localhost:5173", "X-CSRF-Token": csrf0},
                )
                assert bad_logout.status_code == 403

                # 4. New CSRF token succeeds on /api/logout
                ok_logout = await ac.post(
                    "/api/logout",
                    headers={"Origin": "http://localhost:5173", "X-CSRF-Token": csrf1},
                )
                assert ok_logout.status_code == 200
                csrf2 = ok_logout.json()["csrf_token"]
                assert csrf2 != csrf1

                # 5. OAuth state replay check
                oauth_init = await ac.get(
                    "/api/auth/google/login",
                    headers={"Origin": "http://localhost:5173"},
                    follow_redirects=False,
                )
                assert oauth_init.status_code in (302, 307)
                loc = oauth_init.headers["location"]
                state = loc.split("state=")[1].split("&")[0]

                mock_http = MagicMock()
                mock_http.__aenter__ = AsyncMock(return_value=mock_http)
                mock_http.__aexit__ = AsyncMock(return_value=False)
                mock_resp = MagicMock()
                mock_resp.status_code = 400
                mock_resp.json.return_value = {"error": "invalid_grant"}
                mock_http.post = AsyncMock(return_value=mock_resp)
                with patch.object(authentication.httpx, "AsyncClient", return_value=mock_http) as mock_client:
                    cb1 = await ac.get(
                        f"/api/auth/google/callback?code=abc&state={state}",
                        follow_redirects=False,
                    )
                    # State consumed on first callback; replay must not trigger a second exchange
                    cb2 = await ac.get(
                        f"/api/auth/google/callback?code=abc&state={state}",
                        follow_redirects=False,
                    )
                    assert mock_client.call_count == 1
                    assert cb1.status_code in (302, 307)
                    assert cb2.status_code in (302, 307)
                    assert "error=" in cb2.headers["location"]
        finally:
            client.close()
    asyncio.run(_run())


def test_mongo_destination_collision_blocks_migration_and_prevents_access_transfer():
    async def _run():
        client, db = await _reset_db()
        try:
            await db["users"].insert_one(
                {"email": "Alice@example.com", "fullname": "Alice", "hashed_password": "h"}
            )
            await db["documents"].insert_one(
                {"user_email": "alice@example.com", "filename": "secret-orphan.pdf"}
            )

            res = await run_m01_identity_migration(
                users_col=db["users"], docs_col=db["documents"], chats_col=db["chats"], dry_run=False
            )
            assert res["status"] == "blocked_collisions"
            assert res["destination_ownership_collisions"] == 1
            assert (await db["users"].find_one({}))["email"] == "Alice@example.com"

            # Startup index check must fail closed and block authenticated access
            with pytest.raises(RuntimeError):
                await runtime.mongo.ensure_indexes()
            assert runtime.mongo.readiness.m01 == "failed"

            alice_jwt = runtime.security.create_access_token({"sub": "Alice@example.com"})
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://localhost:8000") as ac:
                docs_res = await ac.get(
                    "/api/documents",
                    headers={
                        "Origin": "http://localhost:5173",
                        "Authorization": f"Bearer {alice_jwt}",
                    },
                )
                assert docs_res.status_code == 503
            assert await runtime.mongo.collection.count_documents({"user_email": "Alice@example.com"}) == 0
        finally:
            client.close()
    asyncio.run(_run())


def test_mongo_startup_rejects_cross_schema_provider_collision():
    async def _run():
        client, db = await _reset_db()
        try:
            await db["users"].insert_many(
                [
                    {
                        "email": "u1@example.com",
                        "fullname": "U1",
                        "auth_provider": "google",
                        "provider_id": "g-shared-123",
                    },
                    {
                        "email": "u2@example.com",
                        "fullname": "U2",
                        "oauth_providers": {"google": "g-shared-123"},
                    },
                ]
            )
            with pytest.raises(RuntimeError):
                await runtime.mongo.ensure_indexes()
            assert runtime.mongo.readiness.m01 == "failed"

            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://localhost:8000") as ac:
                chats_res = await ac.get("/api/chats", headers={"Origin": "http://localhost:5173"})
                assert chats_res.status_code == 503
        finally:
            client.close()
    asyncio.run(_run())


def test_m01_harness_secret_safe_validation_and_state_restoration():
    secret_uri = "mongodb://admin:supersecret@127.0.0.1:27028/cyphr_m01_test"
    with pytest.raises(RuntimeError) as exc_info:
        _validate_test_db_target(secret_uri, TEST_DB_NAME)
    msg = str(exc_info.value)
    assert "supersecret" not in msg
    assert secret_uri not in msg

    orig_sessions = database.sessions_collection
    orig_exchanges = database.oauth_exchanges_collection
    orig_main_sessions = runtime.mongo.sessions_collection
    orig_main_exchanges = runtime.mongo.oauth_exchanges_collection
    orig_google_secret = os.environ.get("GOOGLE_CLIENT_SECRET")

    gen = _restore_app_and_db_state.__wrapped__()
    next(gen)
    os.environ["GOOGLE_CLIENT_SECRET"] = "mutated-secret"
    database.sessions_collection = MagicMock()
    database.oauth_exchanges_collection = MagicMock()
    runtime.mongo.sessions_collection = MagicMock()
    runtime.mongo.oauth_exchanges_collection = MagicMock()
    with pytest.raises(StopIteration):
        next(gen)

    assert os.environ.get("GOOGLE_CLIENT_SECRET") == orig_google_secret
    assert database.sessions_collection is orig_sessions
    assert database.oauth_exchanges_collection is orig_exchanges
    assert runtime.mongo.sessions_collection is orig_main_sessions
    assert runtime.mongo.oauth_exchanges_collection is orig_main_exchanges
