"""Isolated M-01 security regression and negative tests."""

from __future__ import annotations

import asyncio
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import dotenv
import pytest
from fastapi.testclient import TestClient
from pymongo.errors import DuplicateKeyError

# Isolate tests before any backend imports: prevent dotenv from loading backend/.env
dotenv.load_dotenv = lambda *args, **kwargs: False

os.environ["MONGODB_URI"] = "mongodb://localhost:27017/cyphr_m01_test"
os.environ["MONGODB_DB_NAME"] = "cyphr_m01_test"
os.environ["MONGODB_COLLECTION_NAME"] = "documents"
os.environ["JWT_SECRET_KEY"] = "m01-isolated-test-secret-key-at-least-32-chars"
os.environ["JWT_ALGORITHM"] = "HS256"
os.environ["ENVIRONMENT"] = "development"
os.environ["FRONTEND_URL"] = "http://localhost:5173"
os.environ["BACKEND_URL"] = "http://localhost:8000"
os.environ["VERCEL_PROJECT_NAME"] = "cyphr-rag"
os.environ.pop("VERCEL_TEAM_SLUG", None)
os.environ.pop("ADDITIONAL_ALLOWED_ORIGINS", None)

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import auth  # noqa: E402
import database  # noqa: E402
database.M01_INDEX_STATUS = "ready"
database.M03_INDEX_STATUS = "ready"
from fastapi import HTTPException
from app.core.security import _csrf_binding
from app.core.rate_limits import dynamic_key_func
from app.core.lifecycle import lifespan
from config import validate_production_backend_url
from tests.app_support import make_test_app

app = make_test_app()
runtime = app.state.runtime
from migrations.m01_identity_migration import run_m01_identity_migration  # noqa: E402


class _InMemoryCursor:
    def __init__(self, docs):
        self._docs = list(docs)

    async def to_list(self, length=None):
        return self._docs if length is None else self._docs[:length]


class InMemoryCollection:
    """Minimal async MongoDB-compatible collection supporting unique indexes for M-01 tests."""

    def __init__(self, initial_docs=None):
        self.docs = [dict(d) for d in (initial_docs or [])]
        self.indexes: dict[str, dict] = {}
        self._id_seq = 100

    @staticmethod
    def _get_nested(doc: dict, dotted_key: str):
        cur = doc
        for part in dotted_key.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return None
            cur = cur[part]
        return cur

    @staticmethod
    def _matches(doc: dict, query: dict) -> bool:
        for k, v in query.items():
            val = InMemoryCollection._get_nested(doc, k)
            if isinstance(v, dict):
                if "$type" in v and v["$type"] == "string" and not isinstance(val, str):
                    return False
            elif val != v:
                return False
        return True

    def _check_unique(self, doc: dict, exclude_id=None):
        for idx_name, spec in self.indexes.items():
            if not spec.get("unique"):
                continue
            pfe = spec.get("partialFilterExpression")
            if pfe and not self._matches(doc, pfe):
                continue
            field = spec["field"]
            val = self._get_nested(doc, field)
            for other in self.docs:
                if exclude_id is not None and other.get("_id") == exclude_id:
                    continue
                if pfe and not self._matches(other, pfe):
                    continue
                if self._get_nested(other, field) == val:
                    raise DuplicateKeyError(f"E11000 duplicate key error index: {idx_name}")

    async def find_one(self, query: dict):
        for doc in self.docs:
            if self._matches(doc, query):
                return dict(doc)
        return None

    def find(self, query: dict):
        return _InMemoryCursor([dict(d) for d in self.docs if self._matches(d, query)])

    async def insert_one(self, doc: dict):
        new_doc = dict(doc)
        if "_id" not in new_doc:
            self._id_seq += 1
            new_doc["_id"] = f"id_{self._id_seq}"
        self._check_unique(new_doc)
        self.docs.append(new_doc)
        return SimpleNamespace(inserted_id=new_doc["_id"])

    async def update_one(self, query: dict, update: dict):
        for doc in self.docs:
            if self._matches(doc, query):
                if "$set" in update:
                    candidate = dict(doc)
                    for k, v in update["$set"].items():
                        parts = k.split(".")
                        target = candidate
                        for p in parts[:-1]:
                            if p not in target or not isinstance(target[p], dict):
                                target[p] = {}
                            target = target[p]
                        target[parts[-1]] = v
                    self._check_unique(candidate, exclude_id=doc.get("_id"))
                    doc.clear()
                    doc.update(candidate)
                return SimpleNamespace(matched_count=1, modified_count=1)
        return SimpleNamespace(matched_count=0, modified_count=0)

    async def update_many(self, query: dict, update: dict):
        modified = 0
        for doc in self.docs:
            if self._matches(doc, query):
                if "$set" in update:
                    for k, v in update["$set"].items():
                        doc[k] = v
                modified += 1
        return SimpleNamespace(matched_count=modified, modified_count=modified)

    async def create_index(self, field: str, unique: bool = False, name: str | None = None, partialFilterExpression=None):
        idx_name = name or f"idx_{field}"
        spec = {"field": field, "unique": unique, "partialFilterExpression": partialFilterExpression}
        # Enforce uniqueness on existing docs before registering
        if unique:
            seen = set()
            for doc in self.docs:
                if partialFilterExpression and not self._matches(doc, partialFilterExpression):
                    continue
                val = self._get_nested(doc, field)
                if val in seen:
                    raise DuplicateKeyError(f"E11000 duplicate key error index: {idx_name}")
                seen.add(val)
        self.indexes[idx_name] = spec
        return idx_name

    def aggregate(self, pipeline: list):
        # Supports duplicate canonical email check and non-canonical email check pipelines
        pipeline_str = str(pipeline)
        if "$ne" in pipeline_str:
            non_canon = [
                {"_id": doc.get("_id"), "email": doc.get("email")}
                for doc in self.docs
                if isinstance(doc.get("email"), str) and doc["email"] != doc["email"].strip().lower()
            ]
            return _InMemoryCursor(non_canon[:1])

        counts: dict[str, int] = {}
        for doc in self.docs:
            email = doc.get("email")
            if isinstance(email, str):
                canon = email.strip().lower()
                counts[canon] = counts.get(canon, 0) + 1
        dups = [{"_id": k, "count": v} for k, v in counts.items() if v > 1]
        return _InMemoryCursor(dups)


client = TestClient(app)


def test_sec001_evil_vercel_subdomain_rejected_everywhere():
    evil = "https://cyphr-rag-evil.vercel.app"
    assert runtime.security.is_origin_allowed(evil) is False
    assert runtime.security.is_origin_allowed("https://cyphr-rag.vercel.app") is True
    assert runtime.security.is_origin_allowed("https://cyphr.cfd") is True

    # CORS preflight must not reflect evil origin
    preflight = client.options(
        "/api/csrf",
        headers={"Origin": evil, "Access-Control-Request-Method": "POST"},
    )
    assert preflight.headers.get("access-control-allow-origin") != evil

    # OAuth return_to must reject evil origin and fall back to FRONTEND_URL
    res = client.get(f"/api/auth/google/login?return_to={evil}", follow_redirects=False)
    assert res.status_code in (302, 307)
    assert res.cookies.get("google_oauth_return_to", "").strip('"') == runtime.settings.frontend_url

    # return_to with path/query/userinfo must be rejected
    for bad in ("https://cyphr.cfd/evil", "https://cyphr.cfd?x=1", "https://attacker@cyphr.cfd"):
        req = MagicMock()
        req.headers = {}
        assert runtime.security.resolve_frontend_return_url(req, bad) == runtime.settings.frontend_url


def test_sec001_csrf_missing_origin_forged_cookie_and_replay_rejected():
    # 1. Missing Origin and Referer on browser POST -> 403
    token = runtime.security.create_csrf_token(subject="anon", origin="http://localhost:5173")
    client.cookies.clear()
    client.cookies.set("csrf_token", token)
    res_no_origin = client.post("/api/logout", headers={"X-CSRF-Token": token})
    assert res_no_origin.status_code == 403

    # 2. Forged Mode A cookie+header without valid HMAC -> 403
    client.cookies.clear()
    client.cookies.set("csrf_token", "forged-token-value")
    res_forged = client.post(
        "/api/logout",
        headers={"X-CSRF-Token": "forged-token-value", "Origin": "http://localhost:5173"},
    )
    assert res_forged.status_code == 403

    # 3. Cross-origin / cross-user Mode B replay -> 403
    user_a_token = runtime.security.create_csrf_token(subject="usera@example.com", origin="https://cyphr.cfd")
    client.cookies.clear()
    res_replay = client.post(
        "/api/logout",
        headers={"X-CSRF-Token": user_a_token, "Origin": "http://localhost:5173"},
    )
    assert res_replay.status_code == 403

    # 4. Expired CSRF token -> 403
    expired_token = f"abc.{int(time.time()) - 99999}.{_csrf_binding('anon', '', 'http://localhost:5173')}.deadbeef"
    assert runtime.security.verify_csrf_token(expired_token, expected_subject="anon", expected_session_id="", expected_origin="http://localhost:5173") is False


def test_sec004_conflicting_credentials_and_rate_limit_fallback():
    token_a = runtime.security.create_access_token({"sub": "alice@example.com"})
    token_b = runtime.security.create_access_token({"sub": "bob@example.com"})

    # Conflicting cookie + Bearer must be rejected with 401
    client.cookies.clear()
    client.cookies.set("access_token", token_a)
    res = client.get("/api/me", headers={"Authorization": f"Bearer {token_b}"})
    assert res.status_code == 401
    assert "Conflicting" in res.json()["detail"]

    # Stale/invalid cookie + valid Bearer must key rate-limit to Bearer user, not IP
    req = MagicMock()
    req.app = app
    req.cookies = {"access_token": "expired.or.invalid"}
    req.headers = {"authorization": f"Bearer {token_b}"}
    req.client = SimpleNamespace(host="10.0.0.99")
    assert dynamic_key_func(req) == "user:bob@example.com"


def test_sec002_oauth_pre_account_takeover_blocked_and_github_edge_cases():
    users_col = InMemoryCollection([
        {
            "_id": "u1",
            "email": "victim@example.com",
            "fullname": "Attacker Pre-Reg",
            "hashed_password": auth.hash_password("AttackerPass123!"),
            "auth_provider": "password",
            "email_verified": False,
        }
    ])

    with patch.object(runtime.mongo, "users_collection", users_col):
        # Google OAuth for victim@example.com must be blocked
        user, err = asyncio.run(runtime.identity._find_or_create_oauth_user(
            provider="google",
            provider_id="google-sub-123",
            email="Victim@example.com",
            name="Real Victim",
        ))
        assert user is None
        assert err is not None

        # GitHub OAuth for victim@example.com must also be blocked
        user2, err2 = asyncio.run(runtime.identity._find_or_create_oauth_user(
            provider="github",
            provider_id="gh-999",
            email="victim@example.com",
            name="Real Victim",
        ))
        assert user2 is None
        assert err2 is not None

    # GitHub ?error=access_denied must redirect cleanly (not 422)
    client.cookies.clear()
    res_cancel = client.get("/api/auth/github/callback?error=access_denied&state=any", follow_redirects=False)
    assert res_cancel.status_code in (302, 307)
    assert "/login?error=Authentication+cancelled" in res_cancel.headers["location"]

    # GitHub /user/emails returning a dict error must not 500
    state, tx_nonce = runtime.identity.create_oauth_state(
        "github",
        return_origin="http://localhost:5173",
        redirect_uri="http://localhost:8000/api/auth/github/callback",
    )
    client.cookies.clear()
    client.cookies.set("github_oauth_state", state)
    client.cookies.set("github_oauth_tx", tx_nonce)
    mock_http = AsyncMock()
    mock_http.__aenter__.return_value = mock_http
    mock_http.post.return_value = SimpleNamespace(json=lambda: {"access_token": "gho_123"})
    mock_http.get.side_effect = [
        SimpleNamespace(status_code=200, json=lambda: {"id": 42, "login": "octo", "email": "unverified@evil.com"}),
        SimpleNamespace(status_code=403, json=lambda: {"message": "API rate limit exceeded"}),
    ]
    with patch.object(runtime.settings, "github_client_secret", "gh_secret"), patch("httpx.AsyncClient", return_value=mock_http):
        res_nonlist = client.get(f"/api/auth/github/callback?code=abc&state={state}", follow_redirects=False)
        assert res_nonlist.status_code in (302, 307)
        assert "/login?error=Authentication+failed" in res_nonlist.headers["location"]

        # Replaying the same OAuth state a second time must fail with Invalid state
        client.cookies.set("github_oauth_state", state)
        client.cookies.set("github_oauth_tx", tx_nonce)
        res_replay = client.get(f"/api/auth/github/callback?code=abc&state={state}", follow_redirects=False)
        assert res_replay.status_code in (302, 307)
        assert "/login?error=Invalid+state" in res_replay.headers["location"]


def test_sec004_production_backend_url_required_and_dockerfile_hardened():
    with pytest.raises(ValueError):
        validate_production_backend_url(None)
    with pytest.raises(ValueError):
        validate_production_backend_url("http://api.cyphr.cfd")
    assert validate_production_backend_url("https://api.cyphr.cfd/") == "https://api.cyphr.cfd"

    orig_prod = runtime.settings.is_production
    orig_backend = runtime.settings.backend_url
    try:
        runtime.settings.is_production = True
        runtime.settings.backend_url = None
        req = MagicMock()
        req.headers = {"x-forwarded-host": "evil.attacker.com", "x-forwarded-proto": "https"}
        with pytest.raises(HTTPException) as exc_info:
            runtime.security.get_canonical_backend_url(req)
        assert exc_info.value.status_code == 500
    finally:
        runtime.settings.is_production = orig_prod
        runtime.settings.backend_url = orig_backend

    dockerfile_text = (BACKEND_DIR / "Dockerfile").read_text(encoding="utf-8")
    assert "--forwarded-allow-ips *" not in dockerfile_text
    assert '"--forwarded-allow-ips", "*"' not in dockerfile_text
    assert "FORWARDED_ALLOW_IPS:-127.0.0.1" in dockerfile_text


def test_sec005_sec006_input_bounds_bcrypt_and_error_headers():
    csrf = runtime.security.create_csrf_token(subject="anon", origin="http://localhost:5173")
    client.cookies.clear()
    client.cookies.set("csrf_token", csrf)

    # Empty password rejected (422)
    r1 = client.post(
        "/api/register",
        json={"fullname": "Alice", "email": "alice@example.com", "password": ""},
        headers={"X-CSRF-Token": csrf, "Origin": "http://localhost:5173"},
    )
    assert r1.status_code == 422

    # Empty title rejected (422)
    token = runtime.security.create_access_token({"sub": "alice-uid-1"})
    from datetime import datetime, timedelta, timezone
    with (
        patch.object(runtime.mongo.users_collection, "find_one", new_callable=AsyncMock) as mock_find_user,
        patch.object(runtime.mongo.sessions_collection, "find_one", new_callable=AsyncMock) as mock_find_session,
        patch.object(runtime.mongo.knowledge_bases_collection, "find_one", new_callable=AsyncMock) as mock_find_kb,
    ):
        mock_find_user.return_value = {"user_id": "alice-uid-1", "email": "alice@example.com", "fullname": "Alice"}
        mock_find_session.return_value = {
            "sid": runtime.security.decode_access_token(token)["sid"],
            "user_id": "alice-uid-1",
            "revoked_at": None,
            "expires_at": datetime.now(timezone.utc) + timedelta(minutes=30),
        }
        mock_find_kb.return_value = {"kb_id": "kb-alice-1", "user_id": "alice-uid-1", "name": "Default", "is_default": True}
        client.cookies.clear()
        r2 = client.patch(
            "/api/chats/c1/title",
            json={"title": "   "},
            headers={"Authorization": f"Bearer {token}", "Origin": "http://localhost:5173"},
        )
        assert r2.status_code == 422

        # Oversized chat message rejected (422)
        client.cookies.clear()
        r3 = client.post(
            "/chat",
            json={"message": "x" * 16001},
            headers={"Authorization": f"Bearer {token}", "Origin": "http://localhost:5173"},
        )
        assert r3.status_code == 422

    # Passwords > 72 bytes hash and verify cleanly
    long_pw = "A" * 100
    hashed = auth.hash_password(long_pw)
    assert auth.verify_password(long_pw, hashed) is True
    assert auth.verify_password("wrong", hashed) is False

    # Corrupted bcrypt hash returns 401 (not 500)
    client.cookies.clear()
    client.cookies.set("csrf_token", csrf)
    with patch.object(runtime.mongo.users_collection, "find_one", new_callable=AsyncMock) as mock_find:
        mock_find.return_value = {
            "email": "alice@example.com",
            "fullname": "Alice",
            "hashed_password": "not-a-valid-bcrypt-hash",
        }
        r4 = client.post(
            "/api/login",
            json={"email": "alice@example.com", "password": "SomePassword123!"},
            headers={"X-CSRF-Token": csrf, "Origin": "http://localhost:5173"},
        )
        assert r4.status_code == 401

    # Unhandled 500 preserves CORS and security headers
    token = runtime.security.create_access_token({"sub": "alice-uid-1"})
    with (
        patch.object(runtime.mongo.sessions_collection, "find_one", new_callable=AsyncMock, return_value={
            "sid": runtime.security.decode_access_token(token)["sid"],
            "user_id": "alice-uid-1",
            "revoked_at": None,
            "expires_at": datetime.now(timezone.utc) + timedelta(minutes=30),
        }),
        patch.object(runtime.mongo.users_collection, "find_one", new_callable=AsyncMock, side_effect=RuntimeError("boom")),
    ):
        client.cookies.clear()
        r5 = client.get(
            "/api/me",
            headers={"Authorization": f"Bearer {token}", "Origin": "http://localhost:5173"},
        )
        assert r5.status_code == 500
        assert r5.headers.get("access-control-allow-origin") == "http://localhost:5173"
        assert r5.headers.get("x-content-type-options") == "nosniff"
        assert r5.headers.get("x-frame-options") == "DENY"


def test_migration_idempotency_collision_detection_and_ownership_preservation():
    async def _run():
        # 1. Collision detection blocks migration without merging
        colliding_users = InMemoryCollection([
            {"_id": "u1", "email": "Alice@example.com", "fullname": "A1"},
            {"_id": "u2", "email": "alice@example.com", "fullname": "A2"},
        ])
        blocked = await run_m01_identity_migration(
            users_col=colliding_users,
            docs_col=InMemoryCollection(),
            chats_col=InMemoryCollection(),
            dry_run=False,
        )
        assert blocked["status"] == "blocked_collisions"
        assert len(blocked["email_collisions"]) == 1
        assert len(colliding_users.docs) == 2

        # 2. Clean migration: dry-run -> apply -> idempotent re-run
        users_col = InMemoryCollection([
            {"_id": "u1", "email": "Alice@Example.com", "fullname": "Alice", "hashed_password": "h"},
            {"_id": "u2", "email": "bob@example.com", "fullname": "Bob", "auth_provider": "google", "provider_id": "g-1", "email_verified": True},
        ])
        docs_col = InMemoryCollection([{"_id": "d1", "user_email": "Alice@Example.com", "filename": "a.pdf"}])
        chats_col = InMemoryCollection([{"_id": "c1", "user_email": "Alice@Example.com", "chat_id": "chat-1"}])

        dry = await run_m01_identity_migration(users_col=users_col, docs_col=docs_col, chats_col=chats_col, dry_run=True)
        assert dry["status"] == "ok"
        assert dry["planned_email_updates"] == 1
        assert dry["planned_provider_backfills"] == 1
        assert users_col.docs[0]["email"] == "Alice@Example.com"  # unchanged in dry-run

        applied = await run_m01_identity_migration(users_col=users_col, docs_col=docs_col, chats_col=chats_col, dry_run=False)
        assert applied["status"] == "ok"
        assert applied["updated_documents"] == 1
        assert applied["updated_chats"] == 1
        assert users_col.docs[0]["email"] == "alice@example.com"
        assert "email_verified" not in users_col.docs[0]  # never infer legacy verification
        assert docs_col.docs[0]["user_email"] == "alice@example.com"
        assert chats_col.docs[0]["user_email"] == "alice@example.com"
        assert applied["indexes"]["email_unique"] is True

        # Unique index rejects duplicate email insert
        with pytest.raises(DuplicateKeyError):
            await users_col.insert_one({"email": "alice@example.com", "fullname": "Dup"})

        # Second run is a no-op (idempotent)
        rerun = await run_m01_identity_migration(users_col=users_col, docs_col=docs_col, chats_col=chats_col, dry_run=False)
        assert rerun["planned_email_updates"] == 0
        assert rerun["planned_provider_backfills"] == 0
        assert rerun["updated_users"] == 0

    asyncio.run(_run())


def test_same_user_cross_session_csrf_replay_rejected():
    jwt_s1 = runtime.security.create_access_token({"sub": "alice@example.com"})
    jwt_s2 = runtime.security.create_access_token({"sub": "alice@example.com"})
    assert runtime.security.decode_access_token(jwt_s1)["sid"] != runtime.security.decode_access_token(jwt_s2)["sid"]

    # Session 1 fetches CSRF token
    client.cookies.clear()
    client.cookies.set("access_token", jwt_s1)
    r_csrf = client.get("/api/csrf", headers={"Origin": "http://localhost:5173"})
    assert r_csrf.status_code == 200
    csrf_s1 = r_csrf.json()["csrf_token"]

    # Session 2 (same user, same origin, different session) attempts to replay csrf_s1 -> 403
    client.cookies.clear()
    client.cookies.set("access_token", jwt_s2)
    client.cookies.set("csrf_token", csrf_s1)
    r_replay = client.post(
        "/api/logout",
        headers={"X-CSRF-Token": csrf_s1, "Origin": "http://localhost:5173"},
    )
    assert r_replay.status_code == 403


def test_csrf_renewal_across_login_logout_missing_get_origin_and_dual_auth():
    # 1. GET /api/csrf without Origin or Referer still binds cleanly for same-origin POST
    client.cookies.clear()
    r_csrf = client.get("/api/csrf")
    assert r_csrf.status_code == 200
    pre_csrf = r_csrf.json()["csrf_token"]

    pw_hash = auth.hash_password("ValidPass123!")
    sessions_col = InMemoryCollection()
    kbs_col = InMemoryCollection([
        {"_id": "kb1", "kb_id": "kb-alice-1", "user_id": "alice-uid-1", "name": "Default", "is_default": True}
    ])
    with (
        patch.object(runtime.mongo.users_collection, "find_one", new_callable=AsyncMock) as mock_find,
        patch.object(runtime.mongo, "sessions_collection", sessions_col),
        patch.object(runtime.mongo, "knowledge_bases_collection", kbs_col),
    ):
        mock_find.return_value = {
            "user_id": "alice-uid-1",
            "email": "alice@example.com",
            "fullname": "Alice",
            "hashed_password": pw_hash,
        }
        r_login = client.post(
            "/api/login",
            json={"email": "alice@example.com", "password": "ValidPass123!", "include_bearer_fallback": True},
            headers={"X-CSRF-Token": pre_csrf, "Origin": "http://localhost:5173"},
        )
        assert r_login.status_code == 200
        renewed_csrf = r_login.json()["csrf_token"]
        assert renewed_csrf != pre_csrf
        access_tok = r_login.json()["access_token"]

        # 2. Dual-auth browser flow (access_token cookie + Bearer header + renewed CSRF) succeeds on logout
        r_logout = client.post(
            "/api/logout",
            headers={
                "Authorization": f"Bearer {access_tok}",
                "X-CSRF-Token": renewed_csrf,
                "Origin": "http://localhost:5173",
            },
        )
        assert r_logout.status_code == 200
        post_logout_csrf = r_logout.json()["csrf_token"]
        assert post_logout_csrf != renewed_csrf


def test_mandatory_index_failure_blocks_startup_and_auth():
    dup_users = InMemoryCollection([
        {"_id": "u1", "email": "Dup@example.com"},
        {"_id": "u2", "email": "dup@example.com"},
    ])
    orig_status = runtime.mongo.readiness.m01
    orig_m03_status = runtime.mongo.readiness.m03
    try:
        with pytest.raises(RuntimeError):
            asyncio.run(database.ensure_m01_indexes(dup_users, store=runtime.mongo))
        assert runtime.mongo.readiness.m01 == "failed"

        token = runtime.security.create_access_token({"sub": "alice-uid-1"})
        client.cookies.clear()
        r_me = client.get("/api/me", headers={"Authorization": f"Bearer {token}"})
        assert r_me.status_code == 503

        runtime.mongo.readiness.m01 = "uninitialized"
        r_uninit = client.get("/api/me", headers={"Authorization": f"Bearer {token}"})
        assert r_uninit.status_code == 503
    finally:
        runtime.mongo.readiness.m01 = orig_status
        runtime.mongo.readiness.m03 = orig_m03_status


def test_no_email_only_oauth_linking_provider_mismatch_and_ambiguous_mixed_auth():
    async def _run():
        users_col = InMemoryCollection([
            {
                "_id": "u_email_only",
                "email": "legacy@example.com",
                "fullname": "Legacy",
                "hashed_password": None,
                "auth_provider": "google",
                "email_verified": True,
            },
            {
                "_id": "u_mismatch",
                "email": "mismatch@example.com",
                "fullname": "Mismatch",
                "hashed_password": None,
                "auth_provider": "google",
                "provider_id": "g-original",
                "oauth_providers": {"google": "g-original"},
                "email_verified": True,
            },
            {
                "_id": "u_mixed",
                "email": "mixed@example.com",
                "fullname": "Mixed",
                "hashed_password": auth.hash_password("Secret123!"),
                "auth_provider": "google",
                "provider_id": "g-mixed",
                "oauth_providers": {"google": "g-mixed"},
                "email_verified": True,
            },
        ])
        with patch.object(runtime.mongo, "users_collection", users_col):
            # Residual email-only OAuth linking blocked
            u1, e1 = await runtime.identity._find_or_create_oauth_user(
                provider="google", provider_id="g-new", email="legacy@example.com", name="Legacy"
            )
            assert u1 is None and "disabled" in e1.lower()

            # Provider-ID mismatch blocked (no reassignment)
            u2, e2 = await runtime.identity._find_or_create_oauth_user(
                provider="google", provider_id="g-other", email="mismatch@example.com", name="Mismatch"
            )
            assert u2 is None and "mismatch" in e2.lower()

            # Ambiguous mixed-auth blocked on OAuth
            u3, e3 = await runtime.identity._find_or_create_oauth_user(
                provider="google", provider_id="g-mixed", email="mixed@example.com", name="Mixed"
            )
            assert u3 is None and "ownership verification" in e3.lower()

    asyncio.run(_run())

    # Ambiguous mixed-auth blocked on password login (403)
    csrf = runtime.security.create_csrf_token(subject="anon", origin="http://localhost:5173")
    client.cookies.clear()
    client.cookies.set("csrf_token", csrf)
    with patch.object(runtime.mongo.users_collection, "find_one", new_callable=AsyncMock) as mock_find:
        mock_find.return_value = {
            "email": "mixed@example.com",
            "fullname": "Mixed",
            "hashed_password": auth.hash_password("Secret123!"),
            "auth_provider": "google",
        }
        r = client.post(
            "/api/login",
            json={"email": "mixed@example.com", "password": "Secret123!"},
            headers={"X-CSRF-Token": csrf, "Origin": "http://localhost:5173"},
        )
        assert r.status_code == 403


def test_no_vercel_regex_and_no_implicit_dev_origins_in_production():
    from app.core import security

    assert not hasattr(security, "VERCEL_ORIGIN_REGEX")
    assert runtime.security.is_origin_allowed("https://cyphr-rag-team-preview.vercel.app") is False

    orig_prod = runtime.settings.is_production
    orig_allowed = runtime.settings.frontend_url
    try:
        runtime.settings.is_production = True
        runtime.settings.frontend_url = "https://cyphr.cfd"
        prod_origins = runtime.security.get_allowed_origins()
        assert "http://localhost:5173" not in prod_origins
        assert "http://127.0.0.1:5173" not in prod_origins
        assert "http://localhost:3000" not in prod_origins
        assert runtime.security.is_origin_allowed("http://localhost:5173") is False
        assert runtime.security.is_origin_allowed("https://cyphr.cfd") is True
    finally:
        runtime.settings.is_production = orig_prod
        runtime.settings.frontend_url = orig_allowed


def test_oauth_state_transaction_binding_bounded_store_and_replay():
    runtime.identity._oauth_state_store.clear()
    state, tx = runtime.identity.create_oauth_state(
        "google",
        return_origin="https://cyphr.cfd",
        redirect_uri="https://api.cyphr.cfd/api/auth/google/callback",
    )
    # Wrong tx_nonce -> rejected & consumed
    assert runtime.identity.consume_oauth_state(
        "google",
        state,
        tx_nonce="wrong-tx",
        return_origin="https://cyphr.cfd",
        redirect_uri="https://api.cyphr.cfd/api/auth/google/callback",
    ) is False
    # Replay after failed consumption -> rejected
    assert runtime.identity.consume_oauth_state(
        "google",
        state,
        tx_nonce=tx,
        return_origin="https://cyphr.cfd",
        redirect_uri="https://api.cyphr.cfd/api/auth/google/callback",
    ) is False

    # Bounded store capacity
    orig_max = runtime.settings.oauth_state_max_entries
    try:
        runtime.settings.oauth_state_max_entries = 5
        runtime.identity._oauth_state_store.clear()
        for i in range(10):
            runtime.identity.create_oauth_state("google", return_origin="https://cyphr.cfd", redirect_uri=f"https://api.cyphr.cfd/cb/{i}")
        assert len(runtime.identity._oauth_state_store) == 5
    finally:
        runtime.settings.oauth_state_max_entries = orig_max
        runtime.identity._oauth_state_store.clear()


def test_migration_preflight_ambiguous_flag_and_orphan_isolation():
    async def _run():
        # Non-canonical ownership references without a matching migrating user must NOT be reassigned automatically
        users_col = InMemoryCollection([
            {
                "_id": "u1",
                "email": "alice@example.com",
                "fullname": "Alice",
                "hashed_password": "h",
                "auth_provider": "google",
            }
        ])
        docs_col = InMemoryCollection([{"_id": "d1", "user_email": "Alice@Example.com", "filename": "a.pdf"}])
        chats_col = InMemoryCollection([{"_id": "c1", "user_email": "Alice@Example.com", "chat_id": "c-1"}])

        dry = await run_m01_identity_migration(users_col=users_col, docs_col=docs_col, chats_col=chats_col, dry_run=True)
        assert len(dry["ambiguous_mixed_auth"]) == 1
        assert "canonical_email" not in dry["ambiguous_mixed_auth"][0]  # redacted
        assert dry["orphan_ownership_candidates"] == 2

        applied = await run_m01_identity_migration(users_col=users_col, docs_col=docs_col, chats_col=chats_col, dry_run=False)
        assert applied["updated_documents"] == 0
        assert applied["updated_chats"] == 0
        assert docs_col.docs[0]["user_email"] == "Alice@Example.com"
        assert chats_col.docs[0]["user_email"] == "Alice@Example.com"

    asyncio.run(_run())


def test_migration_detects_cross_legacy_and_current_oauth_provider_collision():
    async def _run():
        users_col = InMemoryCollection([
            {"_id": "u1", "email": "a@example.com", "oauth_providers": {"google": "g-dup"}},
            {"_id": "u2", "email": "b@example.com", "auth_provider": "google", "provider_id": "g-dup", "oauth_providers": {"github": "gh-1"}},
        ])
        res = await run_m01_identity_migration(
            users_col=users_col,
            docs_col=InMemoryCollection(),
            chats_col=InMemoryCollection(),
            dry_run=True,
        )
        assert res["status"] == "blocked_collisions"
        assert len(res["provider_collisions"]) == 1
        assert "provider_id" not in res["provider_collisions"][0]  # redacted

    asyncio.run(_run())


def test_legacy_jwt_quarantine_for_ambiguous_mixed_auth():
    from datetime import datetime, timedelta, timezone
    token = runtime.security.create_access_token({"sub": "mixed-uid-1"})
    client.cookies.clear()
    with (
        patch.object(runtime.mongo.users_collection, "find_one", new_callable=AsyncMock) as mock_find,
        patch.object(runtime.mongo.sessions_collection, "find_one", new_callable=AsyncMock) as mock_find_session,
    ):
        mock_find_session.return_value = {
            "sid": runtime.security.decode_access_token(token)["sid"],
            "user_id": "mixed-uid-1",
            "revoked_at": None,
            "expires_at": datetime.now(timezone.utc) + timedelta(minutes=30),
        }
        mock_find.return_value = {
            "user_id": "mixed-uid-1",
            "email": "mixed@example.com",
            "fullname": "Mixed User",
            "hashed_password": auth.hash_password("Secret123!"),
            "auth_provider": "google",
        }
        r = client.get("/api/me", headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 403
        assert "ownership verification" in r.json()["detail"].lower()


def test_noncanonical_legacy_email_fails_startup_readiness():
    non_canon_users = InMemoryCollection([
        {"_id": "u1", "email": "Legacy@Example.com", "fullname": "Legacy"}
    ])
    orig_status = database.M01_INDEX_STATUS
    orig_m03_status = database.M03_INDEX_STATUS
    try:
        with pytest.raises(RuntimeError, match="Non-canonical legacy email"):
            asyncio.run(database.ensure_m01_indexes(non_canon_users))
        assert database.M01_INDEX_STATUS == "failed"
    finally:
        database.M01_INDEX_STATUS = orig_status
        database.M03_INDEX_STATUS = orig_m03_status
        runtime.mongo.readiness.m01 = "ready"


def test_conflicting_legacy_and_new_oauth_provider_mappings_blocked():
    async def _run():
        users_col = InMemoryCollection([
            {
                "_id": "u_conflict",
                "email": "conflict@example.com",
                "fullname": "Conflict",
                "hashed_password": None,
                "auth_provider": "google",
                "provider_id": "g-1",
                "oauth_providers": {"google": "g-2"},
                "email_verified": True,
            }
        ])
        with patch.object(runtime.mongo, "users_collection", users_col):
            u1, e1 = await runtime.identity._find_or_create_oauth_user(
                provider="google", provider_id="g-2", email="conflict@example.com", name="Conflict"
            )
            assert u1 is None and "conflict" in e1.lower()

            u2, e2 = await runtime.identity._find_or_create_oauth_user(
                provider="google", provider_id="g-1", email="conflict@example.com", name="Conflict"
            )
            assert u2 is None and "conflict" in e2.lower()

    asyncio.run(_run())


def test_single_worker_constraint_enforced_in_lifespan():
    orig = os.environ.get("WEB_CONCURRENCY")
    try:
        os.environ["WEB_CONCURRENCY"] = "2"

        async def _enter():
            async with lifespan(app):
                pass

        with pytest.raises(RuntimeError, match="WEB_CONCURRENCY > 1"):
            asyncio.run(_enter())
    finally:
        if orig is None:
            os.environ.pop("WEB_CONCURRENCY", None)
        else:
            os.environ["WEB_CONCURRENCY"] = orig
