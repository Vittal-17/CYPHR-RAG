"""Production beta startup and operator recovery on disposable local MongoDB."""

import asyncio
from dataclasses import replace
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import HTTPException
from pymongo.errors import AutoReconnect

from app.domains.freellm_beta import FreeLLMBeta
from app.domains.freellm_quota import STATE_ID, WORKER_FAILURE, FreeLLMQuota
from app.domains.ingestion import IngestionService
from app.api.schemas import RegisterRequest
from auth import hash_password
from config import BETA_BACKEND_ORIGIN, BETA_FRONTEND_ORIGIN, BetaSettings, IngestionSettings, Settings
from tests.test_m09p_freellm import URI, configured, event_db
from main import create_app


@pytest.fixture
def beta_env(tmp_path, monkeypatch):
    beta = configured(tmp_path, monkeypatch)
    for key in ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "GITHUB_CLIENT_ID", "GITHUB_CLIENT_SECRET"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr("dotenv.load_dotenv", lambda *args, **kwargs: False)
    for key, value in {
        "ENVIRONMENT": "production", "BETA_MODE": "true", "BETA_ALLOWED_USER_IDS": "invite-a,invite-b",
        "BETA_TEST_MANIFEST_PATH": beta.manifest_path, "WEB_CONCURRENCY": "1", "COOKIE_SAMESITE": "lax",
        "FRONTEND_URL": BETA_FRONTEND_ORIGIN, "BACKEND_URL": BETA_BACKEND_ORIGIN,
        "MONGODB_URI": URI, "MONGODB_DB_NAME": "cyphr_beta_validation_fixture", "MONGODB_COLLECTION_NAME": "documents",
        "JWT_SECRET_KEY": "synthetic-readiness-signing-fixture-12345", "LLM_FREELLM_ENABLED": "false",
    }.items():
        monkeypatch.setenv(key, value)


@pytest.mark.parametrize(("key", "value", "reason"), [
    ("BETA_MODE", "yes", "BETA_MODE must be"),
    ("BETA_MODE", "false", "require invite-only beta mode"),
    ("ENVIRONMENT", "development", "production HTTPS settings"),
    ("FRONTEND_URL", "https://cyphr.cfd", "dedicated frontend and API"),
    ("BACKEND_URL", "https://api.cyphr.cfd", "dedicated frontend and API"),
    ("MONGODB_DB_NAME", "vault_ai", "dedicated cyphr_beta_"),
    ("MONGODB_DB_NAME", "cyphr_beta_", "dedicated cyphr_beta_"),
    ("MONGODB_COLLECTION_NAME", "prod_chunks", "isolated documents"),
    ("WEB_CONCURRENCY", "2", "WEB_CONCURRENCY > 1"),
    ("WEB_CONCURRENCY", "0", "one worker"),
    ("COOKIE_SAMESITE", "none", "SameSite=lax"),
    ("BETA_ALLOWED_USER_IDS", "", "invited accounts"),
    ("BETA_TEST_MANIFEST_PATH", "", "matching manifest"),
    ("EMBEDDING_DIMENSIONS", "384", "approved Jina model and dimensions"),
])
def test_invalid_deployment_settings_block_startup(beta_env, monkeypatch, key, value, reason):
    Settings.from_env().validate_startup()
    monkeypatch.setenv(key, value)
    with pytest.raises((ValueError, RuntimeError), match=reason):
        Settings.from_env().validate_startup()


def test_manifest_must_cover_all_invited_accounts(beta_env):
    beta = Settings.from_env().beta
    with pytest.raises(ValueError, match="exactly the invited accounts"):
        FreeLLMBeta(None, None, replace(beta, users=beta.users | {"missing"}), require_worker=True)


def seed_ledger():
    return {"_id": STATE_ID, "revision": 0, "paused": True, "days": {}, "active": {},
            "next_start": 0, "cooldown": 0}


def test_worker_claim_is_exclusive_and_survives_close(event_db):
    async def scenario(db, other):
        first = FreeLLMQuota(db.freellm_quota, BetaSettings(), require_worker=True)
        second = FreeLLMQuota(other.freellm_quota, BetaSettings(), require_worker=True)
        with pytest.raises(RuntimeError, match="worker start blocked"):
            await first.claim_worker()
        assert await db.freellm_quota.count_documents({}) == 0
        await db.freellm_quota.insert_one({**seed_ledger(), "paused": False})
        with pytest.raises(RuntimeError, match="worker start blocked"):
            await first.claim_worker()
        await db.freellm_quota.update_one({"_id": STATE_ID}, {"$set": {"paused": True}})
        results = await asyncio.gather(first.claim_worker(), second.claim_worker(), return_exceptions=True)
        assert sum(isinstance(result, RuntimeError) for result in results) == 1
        winner = first if results[0] is None else second
        await winner.close()
        assert (await db.freellm_quota.find_one({"_id": STATE_ID}))["worker_id"] == winner.worker_id
        with pytest.raises(RuntimeError, match="worker start blocked"):
            await FreeLLMQuota(other.freellm_quota, BetaSettings(), require_worker=True).claim_worker()

    event_db(scenario)


def test_unconfirmed_cooldown_requires_operator_recovery(event_db, caplog):
    async def scenario(db, other):
        records = db.freellm_quota
        await records.insert_one(seed_ledger())
        quota = FreeLLMQuota(records, BetaSettings(), require_worker=True)
        await quota.claim_worker()
        await records.update_one({"_id": STATE_ID}, {"$set": {"paused": False}, "$inc": {"revision": 1}})
        ticket, _ = await quota.reserve("invite-a", 600)
        failing = AsyncMock(side_effect=AutoReconnect("opaque test detail"))
        quota.records = SimpleNamespace(aggregate=records.aggregate, update_one=failing)
        assert not await quota.observe_cooldown(ticket, 90)
        assert failing.await_count == 2
        assert (await quota.usage("invite-a"))["availability"] == "unavailable"
        await quota.close()

        restart = FreeLLMQuota(other.freellm_quota, BetaSettings(), require_worker=True)
        with pytest.raises(RuntimeError, match="worker start blocked"):
            await restart.claim_worker()
        with pytest.raises(HTTPException) as denied:
            await restart.reserve("invite-b", 100)
        assert denied.value.status_code == 503
        saved = await records.find_one({"_id": STATE_ID})
        assert saved["active"][ticket]["tokens"] == 600 and saved["cooldown"] == 0

        # Simulate the manual action after prior process termination and review.
        await records.update_one({"_id": STATE_ID, "worker_id": quota.worker_id}, {
            "$set": {"paused": True}, "$unset": {"worker_id": ""}, "$inc": {"revision": 1},
        })
        await restart.claim_worker()
        assert (await restart.usage("invite-a"))["tokens_used"] == 600
        assert (await restart.usage("invite-a"))["availability"] == "disabled"
        with pytest.raises(HTTPException) as old_worker:
            await quota.usage("invite-a")
        assert old_worker.value.status_code == 503

    event_db(scenario)
    assert "opaque test detail" not in caplog.text


def test_lost_claim_acknowledgment_leaves_worker_locked(event_db):
    async def scenario(db, other):
        records = db.freellm_quota
        await records.insert_one(seed_ledger())

        async def lose_ack(*args):
            await records.update_one(*args)
            raise AutoReconnect("opaque test detail")

        lost = FreeLLMQuota(SimpleNamespace(update_one=lose_ack), BetaSettings(), require_worker=True)
        other_worker = FreeLLMQuota(other.freellm_quota, BetaSettings(), require_worker=True)
        for quota in (lost, other_worker):
            with pytest.raises(RuntimeError, match="worker start blocked") as error:
                await quota.claim_worker()
            assert str(error.value) == WORKER_FAILURE and quota.worker_id is None

    event_db(scenario)


def test_beta_lifespan_host_cookies_and_cors(beta_env, event_db, monkeypatch):
    async def scenario(db, _):
        name = f"cyphr_beta_{db.name}"
        db = db.client[name]
        monkeypatch.setenv("MONGODB_DB_NAME", name)
        await db.freellm_quota.insert_one(seed_ledger())
        app, overlapping = create_app(), create_app()
        try:
            with pytest.raises(RuntimeError, match="invited password accounts"):
                async with app.router.lifespan_context(app):
                    pytest.fail("Missing accounts completed startup")
            secret = "wholly-synthetic-qa-passphrase"
            for suffix in ("a", "b"):
                await db.users.insert_one({"user_id": f"invite-{suffix}", "auth_provider": "password",
                                           "email": f"invite-{suffix}@example.com", "fullname": "Beta Fixture",
                                           "hashed_password": hash_password(secret)})
                await db.knowledge_bases.insert_one({"user_id": f"invite-{suffix}", "kb_id": f"kb-{suffix}",
                                                    "name": "Default", "is_default": True, "status": "active"})
            async with app.router.lifespan_context(app):
                with pytest.raises(RuntimeError, match="worker start blocked"):
                    async with overlapping.router.lifespan_context(overlapping):
                        pytest.fail("An overlapping worker completed startup")
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url=BETA_BACKEND_ORIGIN) as client:
                    origin = {"Origin": BETA_FRONTEND_ORIGIN}
                    policy = await client.get("/api/auth/policy", headers=origin)
                    assert policy.json() == {"invite_only": True}
                    cookie = policy.headers["set-cookie"].lower()
                    assert "secure" in cookie and "samesite=lax" in cookie and "domain=" not in cookie
                    assert policy.headers["access-control-allow-origin"] == BETA_FRONTEND_ORIGIN
                    assert policy.headers["access-control-allow-credentials"] == "true"
                    denied = await client.post("/api/login", headers={"Origin": "https://cyphr.cfd"}, json={})
                    assert denied.status_code == 403 and "access-control-allow-origin" not in denied.headers
                    csrf = (await client.get("/api/csrf", headers=origin)).json()["csrf_token"]
                    login = await client.post("/api/login", headers={**origin, "X-CSRF-Token": csrf}, json={
                        "email": "invite-a@example.com", "password": secret,
                    })
                    assert login.status_code == 200
                    access = next(value.lower() for value in login.headers.get_list("set-cookie")
                                  if value.startswith("access_token="))
                    assert all(flag in access for flag in ("httponly", "secure", "samesite=lax", "path=/"))
                    assert "domain=" not in access and "partitioned" not in access
                    for method in ("GET", "OPTIONS"):
                        alias = await client.request(method, "https://mirror.onrender.com/api/csrf", headers={
                            **origin, "Access-Control-Request-Method": "GET",
                        })
                        assert alias.status_code == 400 and "set-cookie" not in alias.headers
                    health = await client.get("https://mirror.onrender.com/health")
                    assert health.json() == {"status": "ok", "service": "CYPHR-RAG"}
                    assert "set-cookie" not in health.headers
        finally:
            await db.client.drop_database(db)

    event_db(scenario)


def test_offline_invites_and_manifest_from_managed_ingestion(event_db, tmp_path):
    path = Path(__file__).resolve().parents[2] / "infra" / "beta" / "prepare.py"
    spec = spec_from_file_location("prepare_beta", path)
    prepare = module_from_spec(spec)
    spec.loader.exec_module(prepare)
    corpus = json.loads(prepare.CORPUS.read_bytes())
    invites = [RegisterRequest(email=f"BETA-QA-{index}@example.com", fullname="Synthetic QA",
                               password=f"synthetic-qa-unique-passphrase-{index}") for index in range(3)]
    bundle = prepare.account_records(invites)
    assert len(bundle["users"]) == len(bundle["knowledge_bases"]) == 3
    assert all("password" not in user and user["email"] == user["email"].lower() for user in bundle["users"])
    with pytest.raises(ValueError):
        prepare.account_records([invites[0]] * 3)
    for name, lines in corpus["documents"].items():
        target = tmp_path / name
        prepare.write_private(target, prepare.source_pdf(lines))
        assert target.stat().st_mode & 0o777 == 0o600
        with pytest.raises(FileExistsError):
            prepare.write_private(target, b"overwrite")

    async def scenario(db, _):
        store = SimpleNamespace(collection=db.documents, document_registry=db.document_registry)
        provider = SimpleNamespace(provider_id="jina", model_id="jina-embeddings-v3", dimensions=768,
                                   embed_documents=AsyncMock(return_value=[[1.0] + [0.0] * 767]))
        embeddings = SimpleNamespace(get_embedding_provider=lambda: provider, settings=SimpleNamespace(batch_size=1))
        ingestion = IngestionService(store, embeddings, IngestionSettings(1, 1))
        for kb in bundle["knowledge_bases"]:
            for filename in corpus["documents"]:
                await ingestion.process_and_store_document(filename, (tmp_path / filename).read_bytes(),
                                                           kb["user_id"], kb["kb_id"])
        publication = {"registry": await db.document_registry.find().to_list(length=6),
                       "chunks": await db.documents.find().to_list(length=6)}
        result = prepare.build_manifest(corpus, bundle, publication, tmp_path)
        out = tmp_path / "manifest.json"
        prepare.write_private(out, json.dumps(result).encode())
        settings = BetaSettings(enabled=True, users=frozenset(result["accounts"]), manifest_path=str(out))
        beta = FreeLLMBeta(SimpleNamespace(db=db), None, settings, require_worker=True)
        assert all(len(corpus.documents) == 2 and len(corpus.questions) == 3 for corpus in beta.accounts.values())
        assert provider.embed_documents.await_count == 6

        expected = publication["chunks"][0].copy()
        for key, value in {"user_id": "other-scope", "page_end": 2, "text": "Unreviewed text",
                           "ingestion_attempt": "stale-attempt"}.items():
            publication["chunks"][0] = {**expected, key: value}
            with pytest.raises(ValueError, match="provenance differs"):
                prepare.build_manifest(corpus, bundle, publication, tmp_path)
        publication["chunks"][0] = expected
        publication["registry"][0]["status"] = "failed"
        with pytest.raises(ValueError, match="provenance differs"):
            prepare.build_manifest(corpus, bundle, publication, tmp_path)

    event_db(scenario)
