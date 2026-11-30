"""Real loopback MongoDB and mock wire tests for the FreeLLM beta."""

import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.errors import AutoReconnect

from app.domains.chat_answers import ANSWER_INSTRUCTIONS_V2, Evidence, data_messages, validate_completion
from app.domains import freellm_beta
from app.domains.freellm_beta import FreeLLMBeta, approved_chunk_hash, retry_after, sha256_text
from app.domains.freellm_quota import DAY_MS, STATE_ID, FreeLLMQuota
from config import BetaSettings, LLMSettings, Settings
from llm_providers import ProviderClients
from main import Runtime, create_app
from provider_privacy import ProviderPolicyError, ProviderRequestError, ProviderSelectionError, provider_http_client
from tests.evals.protocol import response_json


URI = "mongodb://127.0.0.1:27028/?directConnection=true"
FRONTEND = "http://localhost:5173"
ENDPOINT = "https://api.apisfreellm.com/v1/chat/completions"
SCOPE = {"user_id": "invite-a", "kb_id": "kb-a"}
QUERY = "Which synthetic token opens the latch?"
PASSAGE = "The fictional latch opens with the copper token."
ROW = {**SCOPE, "doc_id": "doc-a", "chunk_id": "chunk-a", "filename": "fixture.pdf", "page_start": 1, "page_end": 2,
       "text": PASSAGE, "registry_managed": True, "ingestion_attempt": "ready-attempt"}
ENTRY = Evidence.from_row("C1", ROW, SCOPE)
MESSAGES = data_messages(ANSWER_INSTRUCTIONS_V2, question=QUERY, history=[], evidence=[ENTRY.prompt_data()])


def configured(tmp_path, monkeypatch):
    config = tmp_path / "beta.json"
    config.write_text(json.dumps({"version": 1, "accounts": {user: {
        "kb_id": scope["kb_id"], "questions": [sha256_text(QUERY)], "documents": {
            ROW["doc_id"]: {"attempt": ROW["ingestion_attempt"], "chunks": [approved_chunk_hash({**ROW, **scope}, scope)]},
        }} for user, scope in ((SCOPE["user_id"], SCOPE), ("invite-b", {"user_id": "invite-b", "kb_id": "kb-b"}))}}))
    monkeypatch.setenv("PROVIDER_PRIVACY_APPROVALS", "freellm,jina")
    monkeypatch.setenv("JINA_API_KEY", "synthetic-test-fixture")
    return BetaSettings(enabled=True, users=frozenset({"invite-a", "invite-b"}), manifest_path=str(config))


@pytest.fixture
def event_db():
    async def run(scenario):
        client = AsyncIOMotorClient(URI, serverSelectionTimeoutMS=2500)
        other = AsyncIOMotorClient(URI, serverSelectionTimeoutMS=2500)
        db = client[f"cyphr_m09p_test_{uuid4().hex}"]
        try:
            await client.admin.command("ping")
            await scenario(db, other[db.name])
        finally:
            try:
                await client.drop_database(db)
            finally:
                client.close()
                other.close()

    return lambda scenario: asyncio.run(run(scenario))


def test_provider_registry_and_immutable_transport(monkeypatch):
    monkeypatch.setenv("PROVIDER_PRIVACY_APPROVALS", "gemini,groq,jina,freellm")
    monkeypatch.setenv("GROQ_API_KEY", "test-groq")
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini")
    providers = ProviderClients(LLMSettings("groq", "openai/gpt-oss-20b", True, True, True))
    assert [row["id"] for row in providers.get_public_provider_catalog()["providers"]] == ["gemini", "groq"]
    assert providers.get_public_provider_catalog(beta=True) == {
        "providers": [{"id": "freellm", "name": "FreeLLM", "models": [{"id": "free-ai", "name": "Free AI"}]}],
        "default_provider": "freellm", "default_model": "free-ai",
    }
    for retired in ("tokenforge", "conduit", "justworker", "tabitoken"):
        with pytest.raises(ProviderSelectionError):
            providers.resolve_provider(retired)
    with pytest.raises(ProviderPolicyError):
        providers.get_provider_client("freellm", "free-ai")
    with pytest.raises(ProviderSelectionError):
        providers.resolve_provider("freellm", "unapproved", beta=True)
    disabled = ProviderClients(LLMSettings("groq", "openai/gpt-oss-20b", True, True))
    assert disabled.get_public_provider_catalog(beta=True)["providers"] == []
    with pytest.raises(ValueError, match="ten"):
        BetaSettings(enabled=True, users=frozenset(map(str, range(11))))

    sent = []

    async def wire(_, request):
        sent.append(request)
        return httpx.Response(302, headers={"Location": "https://other.invalid/secrets"})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", wire)

    async def requests():
        with pytest.raises(ProviderPolicyError, match="quota admission"):
            provider_http_client("llm", "freellm", timeout=0.2)
        async with provider_http_client("llm", "freellm", timeout=0.2, before_send=lambda: None) as client:
            assert not client.trust_env and not client.follow_redirects
            for method, url in (("GET", ENDPOINT), ("POST", ENDPOINT + "?x=1"), ("POST", ENDPOINT.replace("https", "http")),
                                ("POST", ENDPOINT.replace("/v1/", "/other/"))):
                with pytest.raises(ProviderPolicyError):
                    await client.request(method, url, content=b"x")
            with pytest.raises(ProviderRequestError):
                await client.post(ENDPOINT, content=b"x", headers={"Authorization": "Bearer fabricated", "Cookie": "drop"})
        assert len(sent) == 1
        assert sent[0].headers["Authorization"] == "Bearer free" and "cookie" not in sent[0].headers

    asyncio.run(requests())


def test_atomic_admission_concurrency_pacing_and_restart(event_db):
    async def scenario(db, other):
        first, second = (FreeLLMQuota(store.freellm_quota, BetaSettings()) for store in (db, other))
        started = asyncio.get_running_loop().time()
        jobs = [(first if i % 2 else second).reserve(f"invite-{i}", 100) for i in range(8)]
        results = await asyncio.gather(*jobs, return_exceptions=True)
        tickets = [(i, result[0]) for i, result in enumerate(results) if isinstance(result, tuple)]
        assert len(tickets) == 1
        assert all(isinstance(x, tuple) or x.status_code == 429 for x in results)
        index, initial = tickets[0]
        await asyncio.sleep(max(0, started + 1.65 - asyncio.get_running_loop().time()))
        with pytest.raises(HTTPException) as own:
            await second.reserve(f"invite-{index}", 100)
        assert own.value.status_code == 429
        concurrent, _ = await second.reserve("next-user", 200)
        assert asyncio.get_running_loop().time() - started >= 1
        await asyncio.sleep(1.55)
        with pytest.raises(HTTPException) as full:
            await first.reserve("third-user", 100)
        assert full.value.status_code == 429
        fresh_worker = FreeLLMQuota(other.freellm_quota, BetaSettings())
        assert (await fresh_worker.usage("next-user"))["tokens_remaining"] == 999_800
        await fresh_worker.settle(initial, usage=17)
        await first.settle(initial, usage=5)  # Already settled.
        assert (await first.usage(f"invite-{index}"))["tokens_remaining"] == 999_983
        await fresh_worker.settle(concurrent)  # Missing usage retains the full reserve.
        assert (await first.usage("next-user"))["tokens_remaining"] == 999_800

    event_db(scenario)


@pytest.mark.parametrize(("user_requests", "deployment_requests", "user_tokens", "deployment_tokens", "user"),
                         [(1, 5, 500, 1000, "a"), (5, 1, 500, 1000, "b"),
                          (5, 5, 100, 1000, "a"), (5, 5, 500, 100, "b")])
def test_quota_checks_both_daily_limits(event_db, user_requests, deployment_requests, user_tokens, deployment_tokens, user):
    async def scenario(db, other):
        settings = BetaSettings(user_tokens=user_tokens, deployment_tokens=deployment_tokens,
                                user_requests=user_requests, deployment_requests=deployment_requests)
        quota = FreeLLMQuota(db.freellm_quota, settings)
        ticket, _ = await quota.reserve("a", 80)
        await quota.settle(ticket, usage=100)  # Higher than the reserved estimate is still charged.
        operator = other.freellm_quota
        await operator.update_one({"_id": STATE_ID}, {"$inc": {"revision": 1}, "$set": {"next_start": 0}})
        restarted = FreeLLMQuota(operator, settings)
        with pytest.raises(HTTPException, match="00:00 UTC") as blocked:
            await restarted.reserve(user, 1)
        assert blocked.value.status_code == 429
        assert blocked.value.headers["X-FreeLLM-Limit-Reason"] == ("account" if user == "a" else "deployment")
        assert int(blocked.value.headers["Retry-After"]) > 0
        assert (await restarted.usage("a"))["tokens_remaining"] == user_tokens - 100
        assert (await restarted.usage("b"))["tokens_remaining"] == user_tokens

    event_db(scenario)


def test_utc_rollover_reconciles_previous_day_and_leases_remain_global(event_db):
    async def scenario(db, _):
        quota = FreeLLMQuota(db.freellm_quota, BetaSettings())
        state = await quota._snapshot()
        now = state["clock"]
        previous = str(now // DAY_MS - 1)
        today = str(now // DAY_MS)
        await db.freellm_quota.update_one({"_id": STATE_ID}, {"$set": {
            "days": {previous: {"users": {"a": {"requests": 6, "tokens": 500}}, "total": {"requests": 6, "tokens": 500}}},
            "active": {"yesterday": {"user": "a", "day": previous, "tokens": 100, "expires": now + 86_400_000}},
        }})
        usage = await quota.usage("a")
        reset = datetime.fromisoformat(usage["reset_at"])
        assert reset.time().isoformat() == "00:00:00" and reset.tzinfo == timezone.utc
        assert reset.date() > datetime.fromtimestamp(now / 1000, timezone.utc).date()
        assert usage["requests_remaining"] == 1000 and usage["tokens_remaining"] == 1_000_000
        assert usage["availability"] == "busy"
        await quota.settle("yesterday", usage=15)
        after = await db.freellm_quota.find_one({"_id": STATE_ID})
        assert after["days"][previous]["total"] == {"requests": 6, "tokens": 415}
        ticket, _ = await quota.reserve("a", 200)
        await quota.settle(ticket, usage=30)
        after = await db.freellm_quota.find_one({"_id": STATE_ID})
        assert after["days"] == {today: {"users": {"a": {"requests": 1, "tokens": 30}},
                                          "total": {"requests": 1, "tokens": 30}}}

    event_db(scenario)


def test_store_failure_and_operator_pause_fail_closed(event_db):
    async def scenario(db, _):
        quota = FreeLLMQuota(db.freellm_quota, BetaSettings())
        await quota.usage("a")
        await db.freellm_quota.update_one({"_id": STATE_ID}, {"$inc": {"revision": 1}, "$set": {"paused": True}})
        with pytest.raises(HTTPException, match="paused"):
            await quota.reserve("a", 90)
        quota._snapshot = AsyncMock(side_effect=AutoReconnect("test opaque database details"))
        with pytest.raises(HTTPException) as failure:
            await quota.reserve("a", 90)
        assert failure.value.status_code == 503 and "opaque" not in failure.value.detail

    event_db(scenario)


def make_beta(db, settings):
    mongo = SimpleNamespace(db=db, document_registry=db.document_registry)
    return FreeLLMBeta(mongo, ProviderClients(LLMSettings("groq", "openai/gpt-oss-20b", True, True, True)), settings)


async def publish(db):
    await db.document_registry.insert_one({**SCOPE, "status": "READY", "doc_id": ROW["doc_id"], "published_attempt": ROW["ingestion_attempt"]})


def response(code=200, *, choices=None, model="free-ai", usage=None, headers=None):
    data = json.dumps({"model": model, "choices": choices, "usage": usage,
                       "related_apis": [{"url": "https://untrusted.invalid"}]}).encode()
    return httpx.Response(code, stream=httpx.ByteStream(data), headers=headers)


def test_approved_scope_pins_query_publication_passages_and_wire(event_db, tmp_path, monkeypatch):
    settings = configured(tmp_path, monkeypatch)
    sent = []

    async def wire(_, request):
        sent.append(request)
        return response(choices=[{"finish_reason": "stop", "message": {"content": response_json(PASSAGE, ("C1",))}}],
                        usage={"prompt_tokens": 60, "completion_tokens": 12, "total_tokens": 72})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", wire)

    async def scenario(db, _):
        beta = make_beta(db, settings)
        await publish(db)
        kwargs = {"temperature": 0.2, "max_tokens": 2048}
        for scope, query in (({**SCOPE, "user_id": "outsider"}, QUERY), ({**SCOPE, "kb_id": "other"}, QUERY),
                             (SCOPE, QUERY + " extra")):
            with pytest.raises(HTTPException, match="approved"):
                await beta.complete(scope, query, [ROW], MESSAGES, **kwargs)
        for row in ({**ROW, "text": "modified"}, {**ROW, "page_end": 1}, {**ROW, "filename": "changed.pdf"},
                    {**ROW, "ingestion_attempt": "unpublished"}, {**ROW, "kb_id": "other"}, {**ROW, "registry_managed": False}):
            with pytest.raises(HTTPException, match="approved"):
                await beta.complete(SCOPE, QUERY, [row], MESSAGES, **kwargs)
        with pytest.raises(HTTPException, match="approved"):
            await beta.complete(SCOPE, QUERY, [ROW], data_messages(ANSWER_INSTRUCTIONS_V2, question=QUERY,
                                history=[{"role": "user", "content": "private history"}], evidence=[ENTRY.prompt_data()]), **kwargs)
        for fields in ({"status": "FAILED"}, {"status": "READY", "published_attempt": "replaced"}):
            await db.document_registry.update_one(SCOPE, {"$set": fields})
            with pytest.raises(HTTPException, match="approved"):
                await beta.complete(SCOPE, QUERY, [ROW], MESSAGES, **kwargs)
        assert not sent
        await db.document_registry.update_one(SCOPE, {"$set": {"published_attempt": ROW["ingestion_attempt"]}})
        result = await beta.complete(SCOPE, QUERY, [ROW], MESSAGES, **kwargs)
        answer = validate_completion(result, {"C1": ENTRY})
        assert answer.state == "answer" and answer.citations[0].page_end == 2
        assert len(sent) == 1
        assert str(sent[0].url) == ENDPOINT and sent[0].headers["Authorization"] == "Bearer free"
        assert json.loads(sent[0].content)["messages"] == MESSAGES
        assert (await beta.quota.usage("invite-a"))["tokens_remaining"] == 1_000_000 - 72

    event_db(scenario)


@pytest.mark.parametrize("result, expected", [
    ({"refusal": "Sorry", "finish": "stop", "usage": None}, "provider_refusal"),
    ({"content": '{"state":"abstain"}', "finish": "length", "usage": None}, "protocol_rejection"),
    ({"content": '{"state":"answer","claims":[{"text":"forged","evidence":["C9"]}]}', "finish": "stop",
      "usage": {"prompt_tokens": 4, "completion_tokens": 1, "total_tokens": 100}}, "protocol_rejection"),
    ({"content": '{"state":"abstain"}', "finish": "stop", "usage": None}, "model_abstention"),
    ({"finish": "stop", "usage": {"prompt_tokens": 6, "completion_tokens": 2, "total_tokens": 8}}, "protocol_rejection"),
])
def test_production_validator_and_usage_boundaries(event_db, tmp_path, monkeypatch, result, expected):
    settings = configured(tmp_path, monkeypatch)

    async def wire(_, request):
        return response(choices=[{"finish_reason": result["finish"], "message": {
            key: result[key] for key in ("refusal", "content") if key in result}}], usage=result["usage"])

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", wire)

    async def scenario(db, _):
        beta = make_beta(db, settings)
        await publish(db)
        raw = await beta.complete(SCOPE, QUERY, [ROW], MESSAGES, temperature=0.2, max_tokens=2048)
        assert validate_completion(raw, {"C1": ENTRY}).abstention_reason == expected
        usage = await beta.quota.usage("invite-a")
        assert usage["requests_remaining"] == 999
        if expected == "protocol_rejection" and result["usage"] and "content" not in result:
            assert usage["tokens_remaining"] == 999_992
        else:
            assert usage["tokens_remaining"] < 997_000  # Full conservative reservation.

    event_db(scenario)


def test_http_429_wait_persists_and_never_retries(event_db, tmp_path, monkeypatch):
    settings = configured(tmp_path, monkeypatch)
    calls = []

    async def wire(_, request):
        calls.append(request)
        return response(429, headers={"Retry-After": "42"})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", wire)

    async def scenario(db, other):
        beta = make_beta(db, settings)
        await publish(db)
        with pytest.raises(HTTPException) as stopped:
            await beta.complete(SCOPE, QUERY, [ROW], MESSAGES, temperature=0.2, max_tokens=2048)
        assert stopped.value.status_code == 429
        assert stopped.value.headers == {"Retry-After": "42", "X-FreeLLM-Limit-Reason": "upstream"}
        restarted = FreeLLMQuota(other.freellm_quota, settings)
        peer = await restarted.usage("invite-b")
        assert peer["availability"] == "throttled" and 40 <= peer["retry_after_seconds"] <= 42
        assert peer["requests_remaining"] == 1000
        with pytest.raises(HTTPException) as denied:
            await restarted.reserve("invite-b", 100)
        assert denied.value.status_code == 429
        assert len(calls) == 1 and (await restarted.usage("invite-a"))["requests_remaining"] == 999
        assert retry_after("invalid") == 60
        assert retry_after("0") == 1
        assert retry_after("Sat, 01 Jan 2000 00:00:00 GMT") == 1

    event_db(scenario)


@pytest.mark.parametrize("cancel", [True, False])
def test_cancelled_or_timed_out_wire_keeps_debit_and_lease(event_db, tmp_path, monkeypatch, cancel):
    settings = configured(tmp_path, monkeypatch)

    async def scenario(db, other):
        beta = make_beta(db, settings)
        await publish(db)
        entered = asyncio.Event()

        async def wire(_, request):
            entered.set()
            if cancel:
                await asyncio.Event().wait()
            raise httpx.ReadTimeout("upstream input must not appear in an error")

        monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", wire)
        task = asyncio.create_task(beta.complete(SCOPE, QUERY, [ROW], MESSAGES, temperature=0.2, max_tokens=2048))
        await asyncio.wait_for(entered.wait(), 5)
        if cancel:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            with pytest.raises(ProviderRequestError, match="No provider retry"):
                await task
        fresh = FreeLLMQuota(other.freellm_quota, settings)
        usage = await fresh.usage("invite-a")
        assert usage["availability"] == "busy" and usage["requests_remaining"] == 999
        assert usage["tokens_remaining"] < 997_000
        state = await other.freellm_quota.find_one({"_id": STATE_ID})
        assert len(state["active"]) == 1
        lease_id = next(iter(state["active"]))
        await db.freellm_quota.update_one({"_id": STATE_ID}, {"$inc": {"revision": 1},
                                          "$set": {f"active.{lease_id}.expires": 0, "next_start": 0}})
        assert (await fresh.usage("invite-a"))["availability"] == "ready"
        assert (await fresh.usage("invite-a"))["tokens_remaining"] == usage["tokens_remaining"]

    event_db(scenario)


def test_invite_only_api_preserves_history_and_quota_isolation(event_db, tmp_path, monkeypatch):
    from dataclasses import replace

    from database import ensure_default_kb, MongoStore
    from tests.test_m04_ingestion import VECTOR

    beta_settings = configured(tmp_path, monkeypatch)
    monkeypatch.setenv("MONGODB_URI", URI)
    monkeypatch.setenv("JWT_SECRET_KEY", "synthetic-beta-regression-signing-fixture")
    monkeypatch.setenv("FRONTEND_URL", FRONTEND)
    monkeypatch.setenv("ENVIRONMENT", "development")
    sent = []

    async def wire(_, request):
        sent.append(request)
        return response(choices=[{"finish_reason": "stop", "message": {"content": response_json(PASSAGE)}}],
                        usage={"prompt_tokens": 50, "completion_tokens": 15, "total_tokens": 65})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", wire)

    async def scenario(db, _):
        settings = Settings.from_env()
        runtime = Runtime(replace(settings, mongo=replace(settings.mongo, db_name=db.name), beta=beta_settings,
                                  llm=LLMSettings("groq", "openai/gpt-oss-20b", True, True, True)),
                          MongoStore(replace(settings.mongo, db_name=db.name)))
        app = create_app(runtime=runtime)
        runtime.mongo.readiness.m01 = runtime.mongo.readiness.m03 = "ready"
        app.state.limiter.enabled = False
        try:
            provider = SimpleNamespace(provider_id="jina", model_id="jina-embeddings-v3", dimensions=768,
                                       embed_query=AsyncMock(return_value=VECTOR))
            runtime.retrieval.embeddings.get_embedding_provider = lambda: provider
            runtime.retrieval.retrieve_candidates = AsyncMock(return_value=[{**ROW, "score": 0.95}])
            await publish(db)
            await ensure_default_kb("invite-b", kbs_col=db.knowledge_bases)
            await db.knowledge_bases.insert_one({**SCOPE, "is_default": True, "status": "active"})
            history = {"role": "assistant", "content": "Old answer", "provider": "tokenforge", "model": "legacy",
                       "citations": [{"filename": "historical.pdf", "page": 2}]}
            await db.chats.insert_one({**SCOPE, "chat_id": "old", "title": "New Conversation", "version": 1, "messages": [history]})
            identity = {}

            for user in ("invite-a", "invite-b", "outsider"):
                await db.users.insert_one({"user_id": user, "email": f"{user}@example.com", "fullname": user})
                await runtime.identity._create_persisted_session(user, f"session-{user}")
                identity[user] = {"Authorization": "Bearer " + runtime.security.create_access_token(
                    data={"sub": user, "sid": f"session-{user}"},
                )}

            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost:8000") as client:
                async def bearer(method, path, headers, **kwargs):
                    client.cookies.clear()
                    return await client.request(method, path, headers=headers, **kwargs)

                assert (await client.get("/api/auth/policy")).json() == {"invite_only": True}
                assert (await client.get("/api/auth/google/login")).status_code == 403
                outside_origin = await client.get("/api/auth/policy", headers={"Origin": "https://cyphr.cfd"})
                assert "Access-Control-Allow-Origin" not in outside_origin.headers
                csrf = (await client.get("/api/csrf", headers={"Origin": FRONTEND})).json()["csrf_token"]
                signup = await client.post("/api/register", headers={"Origin": FRONTEND, "X-CSRF-Token": csrf}, json={
                    "email": "new@example.com", "fullname": "New Test User", "password": "SyntheticPass123!",
                })
                assert signup.status_code == 403 and "invitation" in signup.json()["detail"]
                client.cookies.clear()
                assert (await client.get("/api/llm/freellm/usage")).status_code == 401
                assert (await client.get("/api/llm/freellm/usage", headers=identity["outsider"])).status_code == 403
                inv1, inv2 = identity["invite-a"], identity["invite-b"]
                catalog = (await client.get("/api/llm/providers", headers=inv1)).json()
                assert catalog["default_provider"] == "freellm" and catalog["default_model"] == "free-ai"
                denied = await bearer("POST", "/chat", inv1, json={"message": QUERY, "provider": "groq"})
                assert denied.status_code == 503
                denied = await bearer("POST", "/chat", inv1, json={"message": QUERY + " private"})
                assert denied.status_code == 403 and runtime.retrieval.retrieve_candidates.await_count == 0
                assert (await bearer("DELETE", "/api/documents/doc-a", inv1)).status_code == 403
                assert (await bearer("POST", "/upload", inv1, files={"file": ("private.pdf", b"test")})).status_code == 403
                assert (await client.get("/api/chats/old", headers=inv2)).status_code == 404
                headers = {**inv1, "Idempotency-Key": "beta-turn-1"}
                body = {"chat_id": "old", "message": QUERY}
                reply = await bearer("POST", "/chat", headers, json=body)
                assert reply.status_code == 200, reply.json()
                assert reply.json()["citations"][0]["chunk_id"] == ROW["chunk_id"]
                assert (await bearer("POST", "/chat", headers, json=body)).json() == reply.json()
                assert len(sent) == 1 and json.loads(sent[0].content)["messages"] == MESSAGES
                saved = (await client.get("/api/chats/old", headers=inv1)).json()["messages"]
                assert saved[0] == history and saved[-1]["provider"] == "freellm" and saved[-1]["model"] == "free-ai"
                usage = await client.get("/api/llm/freellm/usage", headers=inv1)
                peer = await client.get("/api/llm/freellm/usage?user_id=invite-a", headers=inv2)
                assert usage.headers["Cache-Control"] == "no-store"
                assert usage.json()["tokens_remaining"] == 999_935
                assert usage.json()["account_id"] == "invite-a"
                assert usage.json()["tokens_limit"] == 1_000_000 and usage.json()["tokens_used"] == 65
                assert usage.json()["requests_limit"] == 1000 and usage.json()["requests_used"] == 1
                assert peer.json()["tokens_remaining"] == 1_000_000 and peer.json()["requests_remaining"] == 1000
                assert peer.json()["account_id"] == "invite-b" and peer.json()["limit_reason"] is None
        finally:
            await runtime.close()

    event_db(scenario)


def test_expired_dispatch_window_refunds_only_a_provably_unsent_attempt(event_db):
    async def scenario(db, other):
        quota = FreeLLMQuota(db.freellm_quota, BetaSettings())
        original_save = quota._save

        async def slow_ack(state, *, ticket=None):
            saved = await original_save(state, ticket=ticket)
            if ticket and saved:
                await asyncio.sleep(0.51)
            return saved

        quota._save = slow_ack
        with pytest.raises(HTTPException) as expired:
            await quota.reserve("invite-a", 900)
        assert expired.value.status_code == 503
        fresh = FreeLLMQuota(other.freellm_quota, BetaSettings())
        usage = await fresh.usage("invite-a")
        assert usage["tokens_remaining"] == 1_000_000 and usage["requests_remaining"] == 1_000
        assert (await other.freellm_quota.find_one({"_id": STATE_ID}))["active"] == {}

    event_db(scenario)


def test_custom_allowance_detects_minimum_and_request_specific_reserve(event_db):
    async def scenario(db, _):
        settings = BetaSettings(user_tokens=500, user_requests=20, deployment_tokens=850, deployment_requests=30)
        quota = FreeLLMQuota(db.freellm_quota, settings, minimum_reserve=75)
        initial = await quota.usage("invite-a")
        assert initial["tokens_limit"] == initial["tokens_remaining"] == 500
        assert initial["requests_limit"] == initial["requests_remaining"] == 20
        ticket, _ = await quota.reserve("invite-a", 425)
        await quota.settle(ticket, usage=425)
        with pytest.raises(HTTPException, match="cannot cover") as denial:
            await quota.reserve("invite-a", 76)
        assert denial.value.headers["X-FreeLLM-Limit-Reason"] == "insufficient_reserve"
        await db.freellm_quota.update_one({"_id": STATE_ID}, {"$inc": {"revision": 1}, "$set": {"next_start": 0}})
        assert (await quota.usage("invite-a"))["availability"] == "ready"
        ticket, _ = await quota.reserve("invite-a", 75)
        await quota.settle(ticket, usage=1)
        exhausted = await quota.usage("invite-a")
        assert exhausted["tokens_remaining"] == 74 and exhausted["tokens_used"] == 426
        assert exhausted["availability"] == "exhausted" and exhausted["limit_reason"] == "insufficient_reserve"
        assert (await quota.usage("invite-b"))["tokens_remaining"] == 500

    event_db(scenario)


def test_late_transport_check_prevents_dispatch_after_slow_request_hook(event_db, tmp_path, monkeypatch):
    settings = configured(tmp_path, monkeypatch)
    sent = []

    async def wire(_, request):
        sent.append(request)
        return response()

    async def delayed_hook(_):
        await asyncio.sleep(0.52)

    def delayed_client(*args, **kwargs):
        client = provider_http_client(*args, **kwargs)
        client.event_hooks["request"].append(delayed_hook)
        return client

    monkeypatch.setattr(freellm_beta, "provider_http_client", delayed_client)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", wire)

    async def scenario(db, other):
        beta = make_beta(db, settings)
        await publish(db)
        with pytest.raises(ProviderPolicyError, match="unavailable"):
            await beta.complete(SCOPE, QUERY, [ROW], MESSAGES, temperature=0.2, max_tokens=2048)
        own = await FreeLLMQuota(other.freellm_quota, settings).usage("invite-a")
        assert not sent
        assert own["tokens_used"] == own["requests_used"] == 0

    event_db(scenario)


def test_cancelled_429_persists_shared_cooldown_with_full_debit(event_db, tmp_path, monkeypatch):
    settings = configured(tmp_path, monkeypatch)

    async def wire(_, request):
        return response(429, headers={"Retry-After": "42"})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", wire)

    async def scenario(db, other):
        beta = make_beta(db, settings)
        await publish(db)
        started, proceed = asyncio.Event(), asyncio.Event()
        original = beta.quota._persist_cooldown

        async def delayed(ticket, delay):
            started.set()
            await proceed.wait()
            return await original(ticket, delay)

        beta.quota._persist_cooldown = delayed
        task = asyncio.create_task(beta.complete(SCOPE, QUERY, [ROW], MESSAGES, temperature=0.2, max_tokens=2048))
        await asyncio.wait_for(started.wait(), 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert beta.quota.pending_cooldowns
        assert (await beta.quota.usage("invite-b"))["limit_reason"] == "upstream"
        proceed.set()
        await asyncio.wait_for(beta.quota.close(), 5)
        fresh = FreeLLMQuota(other.freellm_quota, settings)
        assert (await fresh.usage("invite-b"))["limit_reason"] == "upstream"
        assert (await fresh.usage("invite-a"))["requests_used"] == 1
        assert (await fresh.usage("invite-a"))["tokens_used"] > 0
        assert (await other.freellm_quota.find_one({"_id": STATE_ID}))["active"] == {}
        assert await fresh.observe_cooldown("already-expired", 1)
        assert (await fresh.usage("invite-b"))["retry_after_seconds"] >= 40

    event_db(scenario)


def test_usage_settlement_applies_once_despite_unrelated_revisions(event_db):
    async def scenario(db, other):
        first = FreeLLMQuota(db.freellm_quota, BetaSettings())
        second = FreeLLMQuota(other.freellm_quota, BetaSettings())
        ticket, _ = await first.reserve("invite-a", 900)
        snapshot = first._snapshot
        changed = 0

        async def stale_revision():
            nonlocal changed
            state = await snapshot()
            await other.freellm_quota.update_one({"_id": STATE_ID}, {"$inc": {"revision": 1}})
            changed += 1
            return state

        first._snapshot = stale_revision
        await asyncio.gather(first.settle(ticket, usage=20), second.settle(ticket, usage=20))
        used = await second.usage("invite-a")
        assert changed == 1 and used["requests_used"] == 1 and used["tokens_used"] == 20
        first._save = AsyncMock(return_value=False)
        await other.freellm_quota.update_one({"_id": STATE_ID}, {"$inc": {"revision": 1}, "$set": {"next_start": 0}})
        with pytest.raises(HTTPException) as blocked:
            await first.reserve("invite-b", 100)
        assert blocked.value.status_code == 503 and first._save.await_count == 3
        assert (await second.usage("invite-b"))["requests_used"] == 0

    event_db(scenario)


@pytest.mark.parametrize("failures", [1, 2])
def test_cooldown_write_recovery_is_bounded_and_fails_closed(event_db, failures):
    async def scenario(db, other):
        quota = FreeLLMQuota(db.freellm_quota, BetaSettings())
        ticket, _ = await quota.reserve("invite-a", 900)
        records = quota.records
        writes = 0

        async def flaky(*args):
            nonlocal writes
            writes += 1
            if writes <= failures:
                raise AutoReconnect("private error details")
            return await records.update_one(*args)

        quota.records = SimpleNamespace(aggregate=records.aggregate, update_one=flaky)
        assert await quota.observe_cooldown(ticket, 42) is (failures == 1)
        used = await quota.usage("invite-a")
        assert used["tokens_used"] == 900 and writes == 2
        assert used["availability"] == ("throttled" if failures == 1 else "unavailable")
        with pytest.raises(HTTPException) as failure:
            await quota.reserve("invite-b", 900)
        assert failure.value.status_code == (429 if failures == 1 else 503)
        assert (await other.freellm_quota.find_one({"_id": STATE_ID}))["active"] == ({} if failures == 1 else {
            ticket: (await records.find_one({"_id": STATE_ID}))["active"][ticket],
        })

    event_db(scenario)
