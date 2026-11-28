import asyncio
import hashlib
import os
import socket
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

TEST_MONGO_URI = os.getenv("TEST_MONGODB_URI", "mongodb://127.0.0.1:27028/cyphr_m02_test")
TEST_DB_NAME = "cyphr_m02_test"
ALLOWED_TEST_DBS = {"cyphr_m01_test", "cyphr_m02_test"}


def _validate_test_db_target(uri: str, db_name: str) -> None:
    if db_name not in ALLOWED_TEST_DBS or uri not in {
        f"mongodb://127.0.0.1:27028/{db_name}",
        f"mongodb://localhost:27028/{db_name}",
    }:
        raise RuntimeError(
            f"Refusing to run destructive integration tests against non-allowlisted target (db={db_name!r})"
        )


_validate_test_db_target(TEST_MONGO_URI, TEST_DB_NAME)

_ENV_OVERRIDES = {
    "ENVIRONMENT": "development",
    "MONGODB_URI": TEST_MONGO_URI,
    "MONGODB_DB_NAME": TEST_DB_NAME,
    "JWT_SECRET_KEY": "test-m02-secret-key-at-least-32-chars-long",
    "FRONTEND_URL": "http://localhost:5173",
    "BACKEND_URL": "http://localhost:8000",
}
_PRIOR_ENV = {k: os.environ.get(k) for k in _ENV_OVERRIDES}

try:
    with patch("dotenv.load_dotenv", return_value=False):
        os.environ.update(_ENV_OVERRIDES)
        import auth
        import database
        from tests.app_support import make_test_app

        app = make_test_app()
        runtime = app.state.runtime
finally:
    for k, prev in _PRIOR_ENV.items():
        if prev is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = prev


async def _with_m02_db(coro_fn, uri: str = TEST_MONGO_URI, db_name: str = TEST_DB_NAME):
    _validate_test_db_target(uri, db_name)
    from motor.motor_asyncio import AsyncIOMotorClient

    client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=3000)
    db = client[db_name]
    try:
        await client.admin.command("ping")
        for col_name in ("users", "knowledge_bases", "sessions", "oauth_exchanges", "chats", database.COLLECTION_NAME, "migration_state"):
            await db[col_name].drop()
        await database.ensure_m01_indexes(db["users"])
        await database.ensure_m03_indexes(
            users_col=db["users"],
            kbs_col=db["knowledge_bases"],
            sessions_col=db["sessions"],
            oauth_exchanges_col=db["oauth_exchanges"],
            chats_col=db["chats"],
            docs_col=db[database.COLLECTION_NAME],
            migration_col=db["migration_state"],
        )
        if hasattr(app.state.limiter, "_storage") and hasattr(app.state.limiter._storage, "reset"):
            app.state.limiter._storage.reset()
        if hasattr(app.state, "limiter") and hasattr(app.state, "limiter") and hasattr(app.state.limiter, "_storage") and hasattr(app.state.limiter._storage, "reset"):
            app.state.limiter._storage.reset()
        orig_limiter_enabled = app.state.limiter.enabled
        orig_state_limiter_enabled = getattr(getattr(app.state, "limiter", None), "enabled", True)
        app.state.limiter.enabled = False
        if hasattr(app.state, "limiter"):
            app.state.limiter.enabled = False

        try:
            with (
                patch.object(database, "users_collection", db["users"]),
                patch.object(database, "knowledge_bases_collection", db["knowledge_bases"]),
                patch.object(database, "sessions_collection", db["sessions"]),
                patch.object(database, "oauth_exchanges_collection", db["oauth_exchanges"]),
                patch.object(database, "chats_collection", db["chats"]),
                patch.object(database, "collection", db[database.COLLECTION_NAME]),
                patch.object(database, "migration_state_collection", db["migration_state"]),
                patch.object(runtime.mongo, "users_collection", db["users"]),
                patch.object(runtime.mongo, "knowledge_bases_collection", db["knowledge_bases"]),
                patch.object(runtime.mongo, "sessions_collection", db["sessions"]),
                patch.object(runtime.mongo, "oauth_exchanges_collection", db["oauth_exchanges"]),
                patch.object(runtime.mongo, "chats_collection", db["chats"]),
                patch.object(runtime.mongo, "collection", db[database.COLLECTION_NAME]),
                patch.object(runtime.mongo, "migration_state_collection", db["migration_state"]),
                patch.object(database, "M01_INDEX_STATUS", "ready"),
                patch.object(database, "M03_INDEX_STATUS", "ready"),
            ):
                await coro_fn(db)
        finally:
            app.state.limiter.enabled = orig_limiter_enabled
            if hasattr(app.state, "limiter"):
                app.state.limiter.enabled = orig_state_limiter_enabled
    finally:
        for col_name in ("users", "knowledge_bases", "sessions", "oauth_exchanges", "chats", database.COLLECTION_NAME, "migration_state"):
            await db[col_name].drop()
        client.close()


def test_m02_indexes_created_in_real_mongo():
    async def _run(db):
        s_idx = await db["sessions"].index_information()
        e_idx = await db["oauth_exchanges"].index_information()
        assert "uniq_sessions_sid" in s_idx
        assert s_idx["uniq_sessions_sid"]["unique"] is True
        assert "idx_sessions_user_id" in s_idx
        assert "ttl_sessions_expires_at" in s_idx
        assert s_idx["ttl_sessions_expires_at"]["expireAfterSeconds"] == 0

        assert "uniq_oauth_exchanges_code_hash" in e_idx
        assert e_idx["uniq_oauth_exchanges_code_hash"]["unique"] is True
        assert "ttl_oauth_exchanges_expires_at" in e_idx
        assert e_idx["ttl_oauth_exchanges_expires_at"]["expireAfterSeconds"] == 0

    asyncio.run(_with_m02_db(_run))


def test_m02_login_logout_replay_and_legacy_jwt_rejection():
    async def _run(db):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost:8000") as client:
            csrf_res = await client.get("/api/csrf", headers={"Origin": "http://localhost:5173"})
            assert csrf_res.status_code == 200
            csrf_token = csrf_res.json()["csrf_token"]

            reg_res = await client.post(
                "/api/register",
                json={"fullname": "Alice M02", "email": "alice@example.com", "password": "StrongPassword123!", "include_bearer_fallback": True},
                headers={"Origin": "http://localhost:5173", "X-CSRF-Token": csrf_token},
            )
            assert reg_res.status_code == 200
            reg_data = reg_res.json()
            alice_uid = reg_data["user"]["user_id"]
            bearer_token = reg_data["access_token"]
            cookie_token = client.cookies.get("access_token")
            new_csrf = reg_data["csrf_token"]

            # Cookie and Bearer share the same sid; Bearer is short-lived (0 < exp-iat <= 900s) vs cookie (~24h)
            cookie_payload = runtime.security.decode_access_token(cookie_token)
            bearer_payload = runtime.security.decode_access_token(bearer_token)
            assert cookie_payload["sid"] == bearer_payload["sid"]
            bearer_ttl = bearer_payload["exp"] - bearer_payload["iat"]
            assert 0 < bearer_ttl <= 900
            assert bearer_payload["exp"] < cookie_payload["exp"]

            # Expired Bearer JWT with the same active sid is rejected (401), while session & 24h cookie remain active
            import jwt as pyjwt
            now_ts = int(datetime.now(timezone.utc).timestamp())
            expired_bearer_same_sid = pyjwt.encode(
                {
                    "sub": alice_uid,
                    "sid": cookie_payload["sid"],
                    "iat": now_ts - 960,
                    "exp": now_ts - 60,
                },
                auth.SECRET_KEY,
                algorithm=auth.ALGORITHM,
            )
            async with httpx.AsyncClient(transport=transport, base_url="http://localhost:8000") as exp_client:
                exp_bearer_res = await exp_client.get(
                    "/api/me",
                    headers={"Authorization": f"Bearer {expired_bearer_same_sid}", "Origin": "http://localhost:5173"},
                )
                assert exp_bearer_res.status_code == 401
            active_session_doc = await db["sessions"].find_one({"sid": cookie_payload["sid"]})
            assert active_session_doc is not None and active_session_doc["revoked_at"] is None
            still_valid_cookie_res = await client.get("/api/me", headers={"Origin": "http://localhost:5173"})
            assert still_valid_cookie_res.status_code == 200

            # Conflicting same-user sid (cookie sid != Bearer sid) is rejected (401)
            other_sid_jwt = runtime.security.create_access_token({"sub": alice_uid})
            conflict_res = await client.get(
                "/api/me",
                headers={"Authorization": f"Bearer {other_sid_jwt}", "Origin": "http://localhost:5173"},
            )
            assert conflict_res.status_code == 401

            me_res = await client.get("/api/me", headers={"Origin": "http://localhost:5173"})
            assert me_res.status_code == 200
            assert me_res.json()["user"]["email"] == "alice@example.com"

            import jwt as pyjwt
            legacy_jwt = pyjwt.encode(
                {"sub": alice_uid, "exp": datetime.now(timezone.utc) + timedelta(minutes=30)},
                auth.SECRET_KEY,
                algorithm=auth.ALGORITHM,
            )
            async with httpx.AsyncClient(transport=transport, base_url="http://localhost:8000") as anon_client:
                legacy_res = await anon_client.get(
                    "/api/me",
                    headers={"Authorization": f"Bearer {legacy_jwt}", "Origin": "http://localhost:5173"},
                )
                assert legacy_res.status_code == 401

                orphan_jwt = runtime.security.create_access_token({"sub": alice_uid})
                orphan_res = await anon_client.get(
                    "/api/me",
                    headers={"Authorization": f"Bearer {orphan_jwt}", "Origin": "http://localhost:5173"},
                )
                assert orphan_res.status_code == 401

            logout_res = await client.post(
                "/api/logout",
                headers={"Origin": "http://localhost:5173", "X-CSRF-Token": new_csrf},
            )
            assert logout_res.status_code == 200

            # Revocation persisted in MongoDB (survives restarts)
            persisted = await db["sessions"].find_one({"sid": cookie_payload["sid"]})
            assert persisted is not None and persisted["revoked_at"] is not None

            replay_res = await client.get(
                "/api/me",
                headers={"Authorization": f"Bearer {bearer_token}", "Origin": "http://localhost:5173"},
            )
            assert replay_res.status_code == 401

    asyncio.run(_with_m02_db(_run))


def test_m02_expired_session_rejected():
    async def _run(db):
        await db["users"].insert_one(
            {
                "user_id": "bob-expired-uid",
                "fullname": "Bob Expired",
                "email": "bob@example.com",
                "hashed_password": auth.hash_password("StrongPassword123!"),
                "auth_provider": "password",
            }
        )
        token = runtime.security.create_access_token({"sub": "bob-expired-uid"})
        payload = runtime.security.decode_access_token(token)
        await db["sessions"].insert_one(
            {
                "sid": payload["sid"],
                "user_id": "bob-expired-uid",
                "created_at": datetime.now(timezone.utc) - timedelta(hours=2),
                "expires_at": datetime.now(timezone.utc) - timedelta(minutes=1),
                "revoked_at": None,
            }
        )
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost:8000") as client:
            res = await client.get(
                "/api/me",
                headers={"Authorization": f"Bearer {token}", "Origin": "http://localhost:5173"},
            )
            assert res.status_code == 401

    asyncio.run(_with_m02_db(_run))


def test_m02_oauth_exchange_single_use_and_binding():
    async def _run(db):
        await db["users"].insert_one(
            {
                "user_id": "oauth-uid-1",
                "fullname": "OAuth User",
                "email": "oauth@example.com",
                "auth_provider": "google",
                "oauth_providers": {"google": "g-123"},
                "ownership_verified": True,
            }
        )
        raw_code = "test-single-use-exchange-code-123456"
        code_hash = hashlib.sha256(raw_code.encode("utf-8")).hexdigest()
        tx_verifier = "browser-tx-verifier-secret-123456"
        tx_challenge = hashlib.sha256(tx_verifier.encode("utf-8")).hexdigest()
        now = datetime.now(timezone.utc)
        await db["oauth_exchanges"].insert_one(
            {
                "code_hash": code_hash,
                "user_id": "oauth-uid-1",
                "origin": "http://localhost:5173",
                "tx_nonce": "tx-nonce-abc",
                "tx_challenge": tx_challenge,
                "created_at": now,
                "expires_at": now + timedelta(seconds=120),
                "consumed_at": None,
            }
        )

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost:8000") as client:
            # 1. Wrong origin -> 403
            bad_origin = await client.post(
                "/api/auth/oauth/exchange",
                json={"code": raw_code, "tx_verifier": tx_verifier},
                headers={"Origin": "http://evil.com"},
            )
            assert bad_origin.status_code == 403

            # 2. Missing verifier & cookie -> 401, code NOT consumed
            missing_ver = await client.post(
                "/api/auth/oauth/exchange",
                json={"code": raw_code},
                headers={"Origin": "http://localhost:5173"},
            )
            assert missing_ver.status_code == 401
            assert (await db["oauth_exchanges"].find_one({"code_hash": code_hash}))["consumed_at"] is None

            # 3. Wrong verifier (even with cookie) -> 401, code NOT consumed
            bad_ver = await client.post(
                "/api/auth/oauth/exchange",
                json={"code": raw_code, "tx_verifier": "wrong-verifier-value-123456"},
                headers={"Origin": "http://localhost:5173"},
                cookies={"cyphr_oauth_tx": "tx-nonce-abc"},
            )
            assert bad_ver.status_code == 401
            assert (await db["oauth_exchanges"].find_one({"code_hash": code_hash}))["consumed_at"] is None

            # 4. Concurrent consumption with valid verifier (cookie-blocked) -> exactly one 200, one 401
            r1, r2 = await asyncio.gather(
                client.post(
                    "/api/auth/oauth/exchange",
                    json={"code": raw_code, "tx_verifier": tx_verifier, "include_bearer_fallback": True},
                    headers={"Origin": "http://localhost:5173"},
                ),
                client.post(
                    "/api/auth/oauth/exchange",
                    json={"code": raw_code, "tx_verifier": tx_verifier, "include_bearer_fallback": True},
                    headers={"Origin": "http://localhost:5173"},
                ),
            )
            statuses = sorted([r1.status_code, r2.status_code])
            assert statuses == [200, 401]
            winner = r1 if r1.status_code == 200 else r2
            assert winner.headers.get("cache-control") == "no-store"
            assert "access_token" in winner.json()
            assert winner.json()["user"]["email"] == "oauth@example.com"

            me_res = await client.get(
                "/api/me",
                headers={"Authorization": f"Bearer {winner.json()['access_token']}", "Origin": "http://localhost:5173"},
            )
            assert me_res.status_code == 200

    asyncio.run(_with_m02_db(_run))


@pytest.mark.parametrize(
    "bad_uri,db_name",
    [
        ("mongodb://127.0.0.2:27028/cyphr_m02_test", "cyphr_m02_test"),
        ("mongodb://prod.example.com:27028/cyphr_m02_test", "cyphr_m02_test"),
        ("mongodb://127.0.0.1:27017/cyphr_m02_test", "cyphr_m02_test"),
        ("mongodb://user:pass@127.0.0.1:27028/cyphr_m02_test", "cyphr_m02_test"),
        ("mongodb://127.0.0.1:27028,localhost:27028/cyphr_m02_test", "cyphr_m02_test"),
        ("mongodb+srv://127.0.0.1:27028/cyphr_m02_test", "cyphr_m02_test"),
        ("mongodb://127.0.0.1:27028/cyphr_m02_test?retryWrites=true", "cyphr_m02_test"),
        ("mongodb://127.0.0.1:27028/cyphr_m02_test?", "cyphr_m02_test"),
        ("mongodb://127.0.0.1:27028/cyphr_prod", "cyphr_prod"),
        ("mongodb://127.0.0.1:27028/cyphr_m01_test", "cyphr_m02_test"),
    ],
)
def test_m02_uri_allowlist_rejects_unsafe_targets_before_connection(bad_uri, db_name):
    async def _never_runs(db):
        raise AssertionError("Callback should never execute for unsafe MongoDB target")

    with patch("motor.motor_asyncio.AsyncIOMotorClient", side_effect=AssertionError("DB client must not be constructed")):
        with pytest.raises(RuntimeError, match="Refusing") as exc_info:
            asyncio.run(_with_m02_db(_never_runs, uri=bad_uri, db_name=db_name))
    msg = str(exc_info.value)
    assert bad_uri not in msg
    assert "user:pass" not in msg


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _start_backend_process(port: int, env_overrides: dict) -> subprocess.Popen:
    env = os.environ.copy()
    env.update(env_overrides)
    cmd = [
        sys.executable,
        "-c",
        (
            "import dotenv, uvicorn; "
            "dotenv.load_dotenv = lambda *a, **kw: False; "
            f"uvicorn.run('main:app', host='127.0.0.1', port={port}, log_level='warning')"
        ),
    ]
    return subprocess.Popen(
        cmd,
        cwd=str(BACKEND_DIR),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


async def _wait_for_server(base_url: str, proc: subprocess.Popen, timeout_s: float = 15.0) -> None:
    deadline = time.monotonic() + timeout_s
    async with httpx.AsyncClient(base_url=base_url, timeout=1.5) as probe:
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                out, err = proc.communicate(timeout=2)
                raise RuntimeError(f"Backend subprocess exited early ({proc.returncode}): {out}\n{err}")
            try:
                res = await probe.get("/api/csrf", headers={"Origin": "http://localhost:5173"})
                if res.status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            await asyncio.sleep(0.2)
    raise RuntimeError(f"Backend subprocess at {base_url} did not become ready within {timeout_s}s")


def _stop_process(proc: subprocess.Popen | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


def test_m02_revocation_persists_across_real_process_restart():
    async def _run(db):
        # Reset via _with_m02_db, then run two sequential real OS uvicorn processes against unchanged MongoDB state.
        port1 = _find_free_port()
        base_env = {
            "ENVIRONMENT": "development",
            "MONGODB_URI": TEST_MONGO_URI,
            "MONGODB_DB_NAME": TEST_DB_NAME,
            "JWT_SECRET_KEY": "synthetic-restart-jwt-secret-key-32bytes!",
            "CSRF_SECRET": "synthetic-restart-csrf-secret-key-32bytes!",
            "FRONTEND_URL": "http://localhost:5173",
            "GOOGLE_CLIENT_ID": "test-google-client-id",
            "GOOGLE_CLIENT_SECRET": "test-google-client-secret",
            "GITHUB_CLIENT_ID": "test-github-client-id",
            "GITHUB_CLIENT_SECRET": "test-github-client-secret",
        }

        proc1 = None
        proc2 = None
        try:
            env1 = {**base_env, "BACKEND_URL": f"http://127.0.0.1:{port1}"}
            proc1 = _start_backend_process(port1, env1)
            base1 = f"http://127.0.0.1:{port1}"
            await _wait_for_server(base1, proc1)

            async with httpx.AsyncClient(base_url=base1) as alice_client:
                csrf_a = (await alice_client.get("/api/csrf", headers={"Origin": "http://localhost:5173"})).json()["csrf_token"]
                reg_a = await alice_client.post(
                    "/api/register",
                    json={"fullname": "Alice Restart", "email": "alice-restart@example.com", "password": "StrongPassword123!", "include_bearer_fallback": True},
                    headers={"Origin": "http://localhost:5173", "X-CSRF-Token": csrf_a},
                )
                assert reg_a.status_code == 200
                alice_bearer = reg_a.json()["access_token"]
                alice_cookie = alice_client.cookies.get("access_token")
                alice_csrf = reg_a.json()["csrf_token"]
                assert (await alice_client.get("/api/me", headers={"Origin": "http://localhost:5173"})).status_code == 200

                logout_a = await alice_client.post(
                    "/api/logout",
                    headers={"Origin": "http://localhost:5173", "X-CSRF-Token": alice_csrf},
                )
                assert logout_a.status_code == 200
                assert (
                    await alice_client.get(
                        "/api/me",
                        headers={"Authorization": f"Bearer {alice_bearer}", "Origin": "http://localhost:5173"},
                    )
                ).status_code == 401

            async with httpx.AsyncClient(base_url=base1) as bob_client:
                csrf_b = (await bob_client.get("/api/csrf", headers={"Origin": "http://localhost:5173"})).json()["csrf_token"]
                reg_b = await bob_client.post(
                    "/api/register",
                    json={"fullname": "Bob Restart", "email": "bob-restart@example.com", "password": "StrongPassword123!", "include_bearer_fallback": True},
                    headers={"Origin": "http://localhost:5173", "X-CSRF-Token": csrf_b},
                )
                assert reg_b.status_code == 200
                bob_bearer = reg_b.json()["access_token"]
                bob_cookie = bob_client.cookies.get("access_token")
                assert (await bob_client.get("/api/me", headers={"Origin": "http://localhost:5173"})).status_code == 200

            # Terminate process 1 completely; MongoDB state remains unchanged.
            _stop_process(proc1)
            assert proc1.returncode is not None
            proc1 = None

            # Start a brand new OS process with identical synthetic signing config & MongoDB URI.
            port2 = _find_free_port()
            env2 = {**base_env, "BACKEND_URL": f"http://127.0.0.1:{port2}"}
            proc2 = _start_backend_process(port2, env2)
            base2 = f"http://127.0.0.1:{port2}"
            await _wait_for_server(base2, proc2)

            async with httpx.AsyncClient(base_url=base2) as check_client:
                # Alice's revoked cookie and Bearer remain rejected after restart
                revoked_cookie_res = await check_client.get(
                    "/api/me",
                    cookies={"access_token": alice_cookie},
                    headers={"Origin": "http://localhost:5173"},
                )
                assert revoked_cookie_res.status_code == 401

                revoked_bearer_res = await check_client.get(
                    "/api/me",
                    headers={"Authorization": f"Bearer {alice_bearer}", "Origin": "http://localhost:5173"},
                )
                assert revoked_bearer_res.status_code == 401

                # Bob's unrevoked cookie and Bearer remain valid after restart
                valid_cookie_res = await check_client.get(
                    "/api/me",
                    cookies={"access_token": bob_cookie},
                    headers={"Origin": "http://localhost:5173"},
                )
                assert valid_cookie_res.status_code == 200
                assert valid_cookie_res.json()["user"]["email"] == "bob-restart@example.com"

                valid_bearer_res = await check_client.get(
                    "/api/me",
                    headers={"Authorization": f"Bearer {bob_bearer}", "Origin": "http://localhost:5173"},
                )
                assert valid_bearer_res.status_code == 200
                assert valid_bearer_res.json()["user"]["email"] == "bob-restart@example.com"
        finally:
            _stop_process(proc1)
            _stop_process(proc2)

    asyncio.run(_with_m02_db(_run))


def test_m02_defer_bearer_bootstrap_proof_and_revocation_guard():
    """Verify cookie-first default omits JWTs and /api/auth/bearer-fallback enforces eligibility, no-cookie necessity, origin, single-use, and active session."""
    async def _run(db):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            csrf_res = await client.get("/api/csrf", headers={"Origin": "http://localhost:5173"})
            csrf_token = csrf_res.json()["csrf_token"]

            reg_res = await client.post(
                "/api/register",
                json={
                    "fullname": "Defer User",
                    "email": "defer@example.com",
                    "password": "StrongPassword123!",
                },
                headers={"Origin": "http://localhost:5173", "X-CSRF-Token": csrf_token},
            )
            assert reg_res.status_code == 200
            reg_data = reg_res.json()
            assert "access_token" not in reg_data
            assert "access" not in reg_data
            proof = reg_data["bootstrap_proof"]
            expected_binding = reg_data["session_binding"]
            cookie_sid = runtime.security.decode_access_token(client.cookies.get("access_token"))["sid"]

            # Cookie-only /api/me returns matching session_binding
            me_cookie = await client.get("/api/me", headers={"Origin": "http://localhost:5173"})
            assert me_cookie.status_code == 200
            assert me_cookie.json()["session_binding"] == expected_binding

            # Unnecessary redemption when valid session cookie is present -> 403 without consuming proof
            unnecessary = await client.post(
                "/api/auth/bearer-fallback",
                json={"bootstrap_proof": proof},
                headers={"Origin": "http://localhost:5173"},
            )
            assert unnecessary.status_code == 403

            # Stale/invalid cookie alongside proof -> 401 without consuming proof
            stale_res = await client.post(
                "/api/auth/bearer-fallback",
                json={"bootstrap_proof": proof},
                cookies={"access_token": "stale.invalid.jwt"},
                headers={"Origin": "http://localhost:5173"},
            )
            assert stale_res.status_code == 401

        # Cookie-blocked client (no cookies)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as blocked_client:
            # Untrusted origin rejected with 403 without consuming proof
            bad_origin = await blocked_client.post(
                "/api/auth/bearer-fallback",
                json={"bootstrap_proof": proof},
                headers={"Origin": "https://evil.example"},
            )
            assert bad_origin.status_code == 403

            # Valid origin with no cookies exchanges proof once for <=900s Bearer bound to same sid
            fb_res = await blocked_client.post(
                "/api/auth/bearer-fallback",
                json={"bootstrap_proof": proof},
                headers={"Origin": "http://localhost:5173"},
            )
            assert fb_res.status_code == 200
            bearer_jwt = fb_res.json()["access_token"]
            bearer_payload = runtime.security.decode_access_token(bearer_jwt)
            assert bearer_payload["sid"] == cookie_sid
            assert 0 < (bearer_payload["exp"] - bearer_payload["iat"]) <= 900

            # Unnecessary redemption when Bearer header is already present -> 403
            dup_bearer = await blocked_client.post(
                "/api/auth/bearer-fallback",
                json={"bootstrap_proof": proof},
                headers={"Origin": "http://localhost:5173", "Authorization": f"Bearer {bearer_jwt}"},
            )
            assert dup_bearer.status_code == 403

            # Replay rejected
            replay_res = await blocked_client.post(
                "/api/auth/bearer-fallback",
                json={"bootstrap_proof": proof},
                headers={"Origin": "http://localhost:5173"},
            )
            assert replay_res.status_code == 401

        # Revoked session and ineligible proof cannot be redeemed
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client2:
            csrf2 = (await client2.get("/api/csrf", headers={"Origin": "http://localhost:5173"})).json()["csrf_token"]
            login_res = await client2.post(
                "/api/login",
                json={
                    "email": "defer@example.com",
                    "password": "StrongPassword123!",
                },
                headers={"Origin": "http://localhost:5173", "X-CSRF-Token": csrf2},
            )
            assert login_res.status_code == 200
            assert "access_token" not in login_res.json()
            proof2 = login_res.json()["bootstrap_proof"]

            # Ineligible proof rejected
            import hashlib
            proof2_hash = hashlib.sha256(f"bearer_bootstrap:{proof2}".encode("utf-8")).hexdigest()
            await db["oauth_exchanges"].update_one({"code_hash": proof2_hash}, {"$set": {"fallback_eligible": False}})
            ineligible_res = await httpx.AsyncClient(transport=transport, base_url="http://testserver").post(
                "/api/auth/bearer-fallback",
                json={"bootstrap_proof": proof2},
                headers={"Origin": "http://localhost:5173"},
            )
            assert ineligible_res.status_code == 401
            await db["oauth_exchanges"].update_one({"code_hash": proof2_hash}, {"$set": {"fallback_eligible": True}})

            logout_res = await client2.post(
                "/api/logout",
                headers={"Origin": "http://localhost:5173", "X-CSRF-Token": login_res.json()["csrf_token"]},
            )
            assert logout_res.status_code == 200

        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as blocked2:
            revoked_fb = await blocked2.post(
                "/api/auth/bearer-fallback",
                json={"bootstrap_proof": proof2},
                headers={"Origin": "http://localhost:5173"},
            )
            assert revoked_fb.status_code == 401

    asyncio.run(_with_m02_db(_run))


def test_m02_no_store_headers_on_all_auth_responses():
    """Verify Cache-Control: no-store and Pragma: no-cache across every OAuth, Bearer, login, and session response."""
    import hashlib
    from urllib.parse import parse_qs, urlparse

    async def _run(db):
        await db["users"].insert_one(
            {
                "user_id": "oauth-nostore-uid",
                "fullname": "OAuth NoStore",
                "email": "oauth-nostore@example.com",
                "auth_provider": "github",
                "oauth_providers": {"github": "gh-nostore-1"},
                "ownership_verified": True,
            }
        )
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            csrf_res = await client.get("/api/csrf", headers={"Origin": "http://localhost:5173"})
            assert csrf_res.status_code == 200
            assert csrf_res.headers.get("cache-control") == "no-store"
            assert csrf_res.headers.get("pragma") == "no-cache"

            reg_default = await client.post(
                "/api/register",
                json={"fullname": "Cache Default", "email": "cache1@example.com", "password": "StrongPassword123!"},
                headers={"Origin": "http://localhost:5173", "X-CSRF-Token": csrf_res.json()["csrf_token"]},
            )
            assert reg_default.status_code == 200
            assert reg_default.headers.get("cache-control") == "no-store"
            assert reg_default.headers.get("pragma") == "no-cache"

            # Redeem bootstrap_proof on cookie-less client -> /api/auth/bearer-fallback no-store
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as blocked_client:
                fb_res = await blocked_client.post(
                    "/api/auth/bearer-fallback",
                    json={"bootstrap_proof": reg_default.json()["bootstrap_proof"]},
                    headers={"Origin": "http://localhost:5173"},
                )
                assert fb_res.status_code == 200
                assert fb_res.headers.get("cache-control") == "no-store"
                assert fb_res.headers.get("pragma") == "no-cache"

            me_res = await client.get("/api/me", headers={"Origin": "http://localhost:5173"})
            assert me_res.status_code == 200
            assert me_res.headers.get("cache-control") == "no-store"
            assert me_res.headers.get("pragma") == "no-cache"

            logout_res = await client.post(
                "/api/logout",
                headers={"Origin": "http://localhost:5173", "X-CSRF-Token": reg_default.json()["csrf_token"]},
            )
            assert logout_res.status_code == 200
            assert logout_res.headers.get("cache-control") == "no-store"
            assert logout_res.headers.get("pragma") == "no-cache"

            # Default login (cookie-first) & opt-in login
            login_default = await client.post(
                "/api/login",
                json={"email": "cache1@example.com", "password": "StrongPassword123!"},
                headers={"Origin": "http://localhost:5173", "X-CSRF-Token": logout_res.json()["csrf_token"]},
            )
            assert login_default.status_code == 200
            assert login_default.headers.get("cache-control") == "no-store"
            assert login_default.headers.get("pragma") == "no-cache"

            login_opt_in = await client.post(
                "/api/login",
                json={
                    "email": "cache1@example.com",
                    "password": "StrongPassword123!",
                    "include_bearer_fallback": True,
                },
                headers={"Origin": "http://localhost:5173", "X-CSRF-Token": login_default.json()["csrf_token"]},
            )
            assert login_opt_in.status_code == 200
            assert login_opt_in.headers.get("cache-control") == "no-store"
            assert login_opt_in.headers.get("pragma") == "no-cache"

            reg_opt_in = await client.post(
                "/api/register",
                json={
                    "fullname": "Cache OptIn",
                    "email": "cache2@example.com",
                    "password": "StrongPassword123!",
                    "include_bearer_fallback": True,
                },
                headers={"Origin": "http://localhost:5173", "X-CSRF-Token": login_opt_in.json()["csrf_token"]},
            )
            assert reg_opt_in.status_code == 200
            assert reg_opt_in.headers.get("cache-control") == "no-store"
            assert reg_opt_in.headers.get("pragma") == "no-cache"

            # OAuth login initiation redirects -> no-store
            g_login = await client.get(
                "/api/auth/google/login?return_to=http%3A%2F%2Flocalhost%3A5173&tx_challenge=" + ("a" * 64),
                follow_redirects=False,
            )
            assert g_login.status_code in (302, 307)
            assert g_login.headers.get("cache-control") == "no-store"
            assert g_login.headers.get("pragma") == "no-cache"

            gh_login = await client.get(
                "/api/auth/github/login?return_to=http%3A%2F%2Flocalhost%3A5173&tx_challenge=" + ("b" * 64),
                follow_redirects=False,
            )
            assert gh_login.status_code in (302, 307)
            assert gh_login.headers.get("cache-control") == "no-store"
            assert gh_login.headers.get("pragma") == "no-cache"

            # OAuth exchange (both default cookie-first and include_bearer_fallback=True)
            for include_fb, raw_code in ((False, "nostore-oauth-code-123456"), (True, "nostore-oauth-code-abcdef")):
                tx_ver = f"verifier-{raw_code}"
                tx_ch = hashlib.sha256(tx_ver.encode("utf-8")).hexdigest()
                await db["oauth_exchanges"].insert_one(
                    {
                        "code_hash": hashlib.sha256(raw_code.encode("utf-8")).hexdigest(),
                        "user_id": "oauth-nostore-uid",
                        "origin": "http://localhost:5173",
                        "tx_nonce": "n",
                        "tx_challenge": tx_ch,
                        "created_at": datetime.now(timezone.utc),
                        "expires_at": datetime.now(timezone.utc) + timedelta(seconds=60),
                        "consumed_at": None,
                    }
                )
                ex_res = await client.post(
                    "/api/auth/oauth/exchange",
                    json={"code": raw_code, "tx_verifier": tx_ver, "include_bearer_fallback": include_fb},
                    headers={"Origin": "http://localhost:5173"},
                )
                assert ex_res.status_code == 200
                assert ex_res.headers.get("cache-control") == "no-store"
                assert ex_res.headers.get("pragma") == "no-cache"

    asyncio.run(_with_m02_db(_run))


def test_m02_e2e_harness_security_and_cleanup():
    """Verify browser E2E harness prohibits --no-sandbox, restricts URLs, checks PID/token ownership, and cleans real subprocesses."""
    import tempfile
    from pathlib import Path
    from types import SimpleNamespace
    import importlib.util

    e2e_path = Path(__file__).resolve().parent / "e2e_browser" / "run_chromium_e2e.py"
    spec = importlib.util.spec_from_file_location("run_chromium_e2e", e2e_path)
    e2e_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(e2e_mod)

    cmd = e2e_mod.build_chromium_command("/tmp/profile-x")
    assert "--no-sandbox" not in cmd
    assert "--remote-debugging-port=0" in cmd
    assert any("--host-resolver-rules=" in arg for arg in cmd)
    assert "--disable-background-networking" in cmd

    assert e2e_mod.is_allowed_browser_url("http://localhost:5173/", 5173, 18080) is True
    assert e2e_mod.is_allowed_browser_url("http://127.0.0.1:18080/api/me", 5173, 18080) is True
    assert e2e_mod.is_allowed_browser_url("data:text/plain,ok", 5173, 18080) is True
    assert e2e_mod.is_allowed_browser_url("https://accounts.google.com/o/oauth2", 5173, 18080) is False
    assert e2e_mod.is_allowed_browser_url("http://localhost:9999/", 5173, 18080) is False
    assert e2e_mod.is_allowed_browser_url("file:///etc/passwd", 5173, 18080) is False

    exited_proc = SimpleNamespace(poll=lambda: 1, returncode=2, pid=123)
    with pytest.raises(RuntimeError, match="exited prematurely"):
        asyncio.run(e2e_mod._wait_backend_owned(18080, exited_proc, "tok", timeout=0.5))

    with pytest.raises(RuntimeError, match="exited prematurely"):
        asyncio.run(e2e_mod._wait_vite_owned(5173, exited_proc, "tok", timeout=0.5))

    tmp_cdp_dir = tempfile.mkdtemp(prefix="cyphr_cdp_owned_test_")
    try:
        with pytest.raises(RuntimeError, match="without --no-sandbox"):
            asyncio.run(e2e_mod._wait_cdp_owned(exited_proc, tmp_cdp_dir, timeout=0.5))
    finally:
        import shutil
        shutil.rmtree(tmp_cdp_dir, ignore_errors=True)

    # Exercise actual run_e2e() failure cleanup against real OS subprocesses + real temp profile dir
    captured = {}

    def _fail_after_launch(*, backend_proc, vite_proc, chrome_proc, user_data_dir):
        captured["pids"] = [backend_proc.pid, vite_proc.pid, chrome_proc.pid]
        captured["dir"] = user_data_dir
        raise RuntimeError("Injected harness failure for cleanup verification")

    with pytest.raises(RuntimeError, match="Injected harness failure"):
        asyncio.run(e2e_mod.run_e2e(_inject_after_launch=_fail_after_launch))

    assert not Path(captured["dir"]).exists()
    for pid in captured["pids"]:
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)


def test_m02_session_binding_header_blocks_cross_identity_reads_and_mutations():
    async def _run(db):
        with (
            patch.object(database, "chats_collection", db["chats"]),
            patch.object(runtime.mongo, "chats_collection", db["chats"]),
            patch.object(database, "collection", db[database.COLLECTION_NAME]),
            patch.object(runtime.mongo, "collection", db[database.COLLECTION_NAME]),
        ):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost:8000") as client:
                csrf_a = (await client.get("/api/csrf", headers={"Origin": "http://localhost:5173"})).json()["csrf_token"]
                reg_a = await client.post(
                    "/api/register",
                    json={"fullname": "Alice Bind", "email": "alice-bind@example.com", "password": "StrongPassword123!"},
                    headers={"Origin": "http://localhost:5173", "X-CSRF-Token": csrf_a},
                )
                assert reg_a.status_code == 200
                alice_binding = reg_a.json()["session_binding"]
                alice_csrf = reg_a.json()["csrf_token"]

                await client.post("/api/logout", headers={"Origin": "http://localhost:5173", "X-CSRF-Token": alice_csrf})

                csrf_b = (await client.get("/api/csrf", headers={"Origin": "http://localhost:5173"})).json()["csrf_token"]
                reg_b = await client.post(
                    "/api/register",
                    json={"fullname": "Bob Bind", "email": "bob-bind@example.com", "password": "StrongPassword123!"},
                    headers={"Origin": "http://localhost:5173", "X-CSRF-Token": csrf_b},
                )
                assert reg_b.status_code == 200
                bob_binding = reg_b.json()["session_binding"]
                bob_csrf = reg_b.json()["csrf_token"]
                bob_uid = reg_b.json()["user"]["user_id"]
                baseline_chats = await db["chats"].count_documents({"user_id": bob_uid})

                # Stale Tab (Alice's X-Session-Binding) with Bob's active cookie jar must be blocked (401)
                for method, path in (
                    ("GET", "/api/chats"),
                    ("GET", "/api/documents"),
                    ("GET", "/api/csrf"),
                    ("POST", "/api/chats/new"),
                    ("POST", "/api/logout"),
                ):
                    resp = await client.request(
                        method,
                        path,
                        headers={"Origin": "http://localhost:5173", "X-CSRF-Token": bob_csrf, "X-Session-Binding": alice_binding},
                    )
                    assert resp.status_code == 401
                    assert resp.json()["detail"] == "Session identity mismatch"

                # Bob's chats were never mutated by Alice's stale tab, and Bob's own session_binding still works
                assert await db["chats"].count_documents({"user_id": bob_uid}) == baseline_chats
                ok_chat = await client.post(
                    "/api/chats/new",
                    headers={"Origin": "http://localhost:5173", "X-CSRF-Token": bob_csrf, "X-Session-Binding": bob_binding},
                )
                assert ok_chat.status_code == 200
                assert await db["chats"].count_documents({"user_id": bob_uid}) == baseline_chats + 1

    asyncio.run(_with_m02_db(_run))


def test_m02_cross_site_harness_origin_port_and_minimal_env_isolation(monkeypatch):
    import importlib.util

    m02v_path = Path(__file__).resolve().parent / "e2e_browser" / "run_cross_site_https_m02v.py"
    spec = importlib.util.spec_from_file_location("cyphr_m02v_harness", str(m02v_path))
    assert spec is not None and spec.loader is not None
    m02v_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m02v_mod)

    kwargs = {"frontend_port": 18444, "backend_port": 18443, "idp_port": 18445}
    assert m02v_mod.is_allowed_cross_site_url("https://app.cyphr-site-a.test:18444/login", **kwargs) is True
    assert m02v_mod.is_allowed_cross_site_url("https://api.cyphr-site-b.test:18443/api/me", **kwargs) is True
    assert m02v_mod.is_allowed_cross_site_url("https://idp.cyphr-idp.test:18445/google/auth", **kwargs) is True
    assert m02v_mod.is_allowed_cross_site_url("chrome://sandbox", **kwargs) is True
    assert m02v_mod.is_allowed_cross_site_url("data:text/plain,ok", **kwargs) is True

    # Reject wrong ports, missing ports, wrong schemes, userinfo, and external origins
    assert m02v_mod.is_allowed_cross_site_url("https://app.cyphr-site-a.test:9999/", **kwargs) is False
    assert m02v_mod.is_allowed_cross_site_url("https://app.cyphr-site-a.test/", **kwargs) is False
    assert m02v_mod.is_allowed_cross_site_url("http://app.cyphr-site-a.test:18444/", **kwargs) is False
    assert m02v_mod.is_allowed_cross_site_url("file:///etc/passwd", **kwargs) is False
    assert m02v_mod.is_allowed_cross_site_url("https://user:pass@app.cyphr-site-a.test:18444/", **kwargs) is False
    assert m02v_mod.is_allowed_cross_site_url("https://app.cyphr-site-a.test@evil.test:18444/", **kwargs) is False
    assert m02v_mod.is_allowed_cross_site_url("https://accounts.google.com/o/oauth2/v2/auth", **kwargs) is False

    # Minimal child-process env allowlist must drop arbitrary inherited secrets/proxies/overrides
    monkeypatch.setenv("JWT_SECRET_KEY", "prod-secret-must-not-leak")
    monkeypatch.setenv("MONGODB_URI", "mongodb+srv://prod-cluster.example.com")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:8888")
    monkeypatch.setenv("SSL_CERT_FILE", "/etc/custom-prod-ca.pem")
    monkeypatch.setenv("CUSTOM_PROD_SECRET", "top-secret-value")

    minimal = m02v_mod._build_minimal_env({"E2E_BACKEND_PORT": "18443"})
    assert minimal["E2E_BACKEND_PORT"] == "18443"
    assert "PATH" in minimal
    for forbidden in ("JWT_SECRET_KEY", "MONGODB_URI", "HTTPS_PROXY", "SSL_CERT_FILE", "CUSTOM_PROD_SECRET"):
        assert forbidden not in minimal
