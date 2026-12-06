"""Production beta ASGI verification against authorization-enabled local Atlas binaries."""

import asyncio
import json
import os
from dataclasses import replace
from runpy import run_path
from uuid import uuid4

import httpx
import pytest
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.errors import OperationFailure
from pymongo.operations import SearchIndexModel
from pymongo.write_concern import WriteConcern

from app.api.schemas import RegisterRequest
from app.domains.chat_answers import ANSWER_INSTRUCTIONS_V2
from app.domains.freellm_quota import STATE_ID
from config import BETA_BACKEND_ORIGIN, BETA_FRONTEND_ORIGIN, BetaSettings, MongoSettings, Settings
from database import MongoStore
from main import Runtime, create_app
from tests.evals.adapters import INDEX_PATH
from tests.evals.protocol import response_json
from tests.test_beta_ready import seed_ledger
from tests.test_m09p_freellm import ENDPOINT, response


pytestmark = pytest.mark.skipif(
    os.getenv("CYPHR_TEST_BETA_AUTH_ATLAS") != "1",
    reason="requires the disposable strict-auth Atlas Local fixture on port 27031",
)
BETA_DIR = INDEX_PATH.parents[1] / "beta"
LOCAL = "mongodb://127.0.0.1:27031/?directConnection=true"
ROOT_URI = "mongodb://cyphr_local_root:local-only-disposable-auth@127.0.0.1:27031/?directConnection=true&authSource=admin"
VECTOR = [1.0] + [0.0] * 767
ORIGIN = {"Origin": BETA_FRONTEND_ORIGIN}


async def forbidden(operation):
    with pytest.raises(OperationFailure) as denial:
        await operation
    assert denial.value.code == 13


async def install_roles(root, name, canary):
    roles = json.loads((BETA_DIR / "mongo-roles.json").read_bytes())
    db = root[name]
    for collection in roles["cyphr_beta_runtime"]:
        await db.create_collection(collection)
    await root[canary].canary.insert_one({"_id": "synthetic"})
    for role, namespaces in roles.items():
        privileges = [{"resource": {"db": name, "collection": collection}, "actions": actions}
                      for collection, actions in namespaces.items()]
        await db.command("createRole", role, privileges=privileges, roles=[])
        password = uuid4().hex
        await db.command("createUser", role, pwd=password, roles=[{"role": role, "db": name}])
        yield role, LOCAL.replace("mongodb://", f"mongodb://{role}:{password}@") + f"&authSource={name}"


async def verify_denials(runtime_client, provision, search, operator, name, canary):
    db = runtime_client[name]
    for role, client in (
        ("runtime", runtime_client), ("provisioner", provision.client),
        ("search_admin", search.client), ("quota_operator", operator.client),
    ):
        status = await client.admin.command("connectionStatus")
        assert status["authInfo"]["authenticatedUserRoles"] == [{"role": f"cyphr_beta_{role}", "db": name}]
        await forbidden(client[canary].canary.find_one())

    await forbidden(db.users.insert_one({"user_id": "uninvited"}))
    await forbidden(db.users.update_one({}, {"$set": {"fullname": "unauthorized"}}))
    await forbidden(db.documents.insert_one({"chunk_id": "forbidden"}))
    await forbidden(db.documents.update_one({}, {"$set": {"text": "forbidden"}}))
    await forbidden(db.documents.delete_one({}))
    await forbidden(db.document_registry.update_one({}, {"$set": {"status": "READY"}}))
    await forbidden(db.knowledge_bases.insert_one({"kb_id": "forbidden"}))
    await forbidden(db.knowledge_bases.delete_one({}))
    await forbidden(db.command("listSearchIndexes", "documents"))
    await forbidden(db.freellm_quota.delete_one({"_id": STATE_ID}))
    await forbidden(db.freellm_quota.insert_one({"_id": "forbidden"}))
    await forbidden(db.freellm_quota.update_one({"_id": "forbidden"}, {"$set": {"days": {}}}, upsert=True))
    await forbidden(db.freellm_quota.drop())

    await forbidden(provision.users.update_one({}, {"$set": {"fullname": "unauthorized"}}))
    await forbidden(provision.knowledge_bases.update_one({}, {"$set": {"name": "unauthorized"}}))
    await forbidden(provision.documents.create_index("forbidden"))
    await forbidden(provision.freellm_quota.find_one())
    await forbidden(search.list_collection_names())
    await forbidden(search.users.find_one())
    await forbidden(search.documents.insert_one({"chunk_id": "forbidden"}))
    await forbidden(operator.documents.find_one())
    await forbidden(operator.freellm_quota.delete_one({"_id": STATE_ID}))


async def seed_corpus(provision, search, operator, provision_uri, tmp_path, corpus, prepare, invites):
    bundle = prepare["account_records"](invites)
    await provision.users.insert_many(bundle["users"])
    await provision.knowledge_bases.insert_many(bundle["knowledge_bases"])
    store = MongoStore(replace(MongoSettings.from_env(), uri=provision_uri))
    settings = replace(Settings.from_env(), beta=BetaSettings())
    provisioner = Runtime(settings, store)
    try:
        for filename, lines in corpus["documents"].items():
            pdf = prepare["source_pdf"](lines)
            prepare["write_private"](tmp_path / filename, pdf)
            for kb in bundle["knowledge_bases"]:
                await provisioner.ingestion.process_and_store_document(filename, pdf, kb["user_id"], kb["kb_id"])
        # Scoped cleanup is available to the provisioner for a failed in-flight publication.
        assert (await provision.documents.delete_one({"ingestion_attempt": "never-published"})).acknowledged
    finally:
        await provisioner.close()

    rows = {key: await provision[collection].find({}, {"embedding": 0}).to_list(length=7)
            for key, collection in (("registry", "document_registry"), ("chunks", "documents"))}
    manifest = prepare["build_manifest"](corpus, bundle, rows, tmp_path)
    path = tmp_path / "approved-manifest.json"
    prepare["write_private"](path, json.dumps(manifest).encode())
    await operator.freellm_quota.insert_one(seed_ledger())

    spec = json.loads(INDEX_PATH.read_bytes())
    await search.documents.create_search_index(SearchIndexModel(
        name=spec["name"], type=spec["type"], definition=spec["definition"],
    ))
    await forbidden(search.documents.update_search_index(spec["name"], spec["definition"]))
    await forbidden(search.documents.drop_search_index(spec["name"]))
    scope = {key: bundle["knowledge_bases"][0][key] for key in ("kb_id", "user_id")}
    pipeline = [{"$vectorSearch": {"index": spec["name"], "path": "embedding", "queryVector": VECTOR,
                                  "numCandidates": 20, "limit": 6, "filter": scope}},
                {"$project": {"_id": 0, "user_id": 1, "kb_id": 1}}]
    async with asyncio.timeout(25):
        while True:
            indexes = await search.command("listSearchIndexes", "documents")
            indexed = [row for row in indexes["cursor"]["firstBatch"] if row["name"] == spec["name"]]
            if indexed and indexed[0]["status"] == "READY" and indexed[0]["queryable"]:
                hits = await search.documents.aggregate(pipeline).to_list(length=6)
                if len(hits) == 2:
                    assert hits == [scope, scope]
                    break
            await asyncio.sleep(0.25)
    return bundle, rows["chunks"], path


async def sign_in(client, invite):
    csrf = (await client.get("/api/csrf")).json()["csrf_token"]
    login = await client.post("/api/login", headers={"X-CSRF-Token": csrf},
                              json={"email": invite.email, "password": invite.password})
    assert login.status_code == 200, login.text
    client.headers["X-CSRF-Token"] = login.json()["csrf_token"]
    return login.json()


async def check_workflow(app, operator, invites, bundle, chunks, query):
    auth = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=auth, base_url=BETA_BACKEND_ORIGIN, headers=ORIGIN) as first, \
            httpx.AsyncClient(transport=auth, base_url=BETA_BACKEND_ORIGIN, headers=ORIGIN) as second:
        login = await sign_in(first, invites[0])
        await sign_in(second, invites[1])
        user_id = bundle["users"][0]["user_id"]
        kb_id, other_kb = [kb["kb_id"] for kb in bundle["knowledge_bases"][:2]]
        assert login["default_kb_id"] == (await first.get("/api/me")).json()["default_kb_id"] == kb_id
        async with httpx.AsyncClient(transport=auth, base_url=BETA_BACKEND_ORIGIN, headers=ORIGIN) as cookie_free:
            body = {"bootstrap_proof": login["bootstrap_proof"]}
            fallback = await cookie_free.post("/api/auth/bearer-fallback", json=body)
            assert fallback.status_code == 200
            assert (await cookie_free.post("/api/auth/bearer-fallback", json=body)).status_code == 401
        assert len((await first.get("/api/kbs")).json()) == 1
        assert (await first.get(f"/api/kbs/{other_kb}")).status_code == 404
        docs = (await first.get("/api/documents")).json()
        assert len(docs) == 2 and {doc["kb_id"] for doc in docs} == {kb_id}
        for method, url, body in [
            ("POST", "/upload", {"files": {"file": ("forbidden.pdf", b"%PDF-1.4")}}),
            ("POST", "/api/kbs", {"json": {"name": "Forbidden"}}),
            ("PATCH", f"/api/kbs/{kb_id}", {"json": {"name": "Forbidden"}}),
            ("DELETE", f"/api/kbs/{kb_id}", {}),
            ("DELETE", f"/api/documents/{docs[0]['doc_id']}", {}),
            ("POST", "/api/register", {"json": invites[2].model_dump(mode="json")}),
            ("GET", "/api/auth/google/login", {}),
        ]:
            assert (await first.request(method, url, **body)).status_code == 403
        assert (await first.post("/api/chats/new", json={"kb_id": other_kb})).status_code == 404

        ledger = await operator.freellm_quota.find_one({"_id": STATE_ID})
        assert ledger["paused"] and ledger["worker_id"]
        owner_match = {key: ledger[key] for key in ("_id", "revision", "worker_id", "paused")}
        assert (await operator.freellm_quota.update_one(
            owner_match, {"$set": {"paused": False}, "$inc": {"revision": 1}},
        )).matched_count == 1

        created = await first.post("/api/chats/new")
        assert created.status_code == 200, created.text
        ident = created.json()["chat_id"]
        request = {"chat_id": ident, "expected_version": 0, "message": query}
        key = {"Idempotency-Key": "restricted-beta-turn"}
        generated = await first.post("/chat", headers=key, json=request)
        assert generated.status_code == 200, generated.text
        answer = generated.json()
        citation, = answer["citations"]
        source = next(chunk for chunk in chunks if chunk["user_id"] == user_id and
                      chunk["filename"] == "paper-moon-workshop.pdf")
        assert answer["state"] == "answer" and f"[{citation['id']}]" in answer["response"]
        assert {field: citation[field] for field in ("doc_id", "chunk_id", "page_start", "page_end")} == {
            field: source[field] for field in ("doc_id", "chunk_id", "page_start", "page_end")
        }
        assert answer["chat_id"] == ident
        assert (await first.post("/chat", headers=key, json=request)).json() == answer
        assert (await first.post("/chat", headers=key, json={**request, "message": "changed"})).status_code == 409
        assert (await second.get(f"/api/chats/{ident}")).status_code == 404

        change = await first.patch(f"/api/chats/{ident}/title", json={"title": "Scoped beta test"})
        assert change.status_code == 200
        saved = (await first.get(f"/api/chats/{ident}")).json()
        assert saved["title"] == "Scoped beta test" and saved["version"] == 2
        assert [turn["role"] for turn in saved["messages"]] == ["user", "assistant"]
        assert saved["messages"][-1]["citations"] == answer["citations"]
        assert saved["messages"][-1]["provider"] == "freellm"
        assert (await first.post("/chat", json=request)).status_code == 409

        store = app.state.runtime.mongo
        assert await store.document_registry.distinct("doc_id", {
            "user_id": user_id, "kb_id": kb_id, "filename": source["filename"],
            "status": "READY", "legacy": {"$ne": True}, "published_attempt": source["ingestion_attempt"],
        }) == [citation["doc_id"]]
        assert not (await store.knowledge_bases_collection.find_one({"kb_id": kb_id})).get("active_write_leases")
        settled = await operator.freellm_quota.find_one({"_id": STATE_ID})
        day, = settled["days"].values()
        assert not settled["active"]
        assert day["total"] == day["users"][user_id] == {"tokens": 100, "requests": 1}
        url = "/api/llm/freellm/usage"
        own = (await first.get(url)).json()
        assert (own["tokens_used"], own["requests_used"], own["tokens_limit"], own["requests_limit"]) == (100, 1, 1_000_000, 1000)
        assert (await second.get(url)).json()["tokens_used"] == 0
        assert (await first.delete(f"/api/chats/{ident}")).status_code == 200
        assert (await first.post("/chat", headers=key, json=request)).status_code == 409
        empty_id = (await first.post("/api/chats/new")).json()["chat_id"]
        assert (await first.delete(f"/api/chats/{empty_id}")).status_code == 200
        assert (await first.post("/api/logout")).status_code == 200
        assert (await first.get("/api/me")).status_code == 401


def test_exact_beta_roles_and_production_workflow(tmp_path, monkeypatch):
    prepare = run_path(str(BETA_DIR / "prepare.py"))
    corpus = json.loads((BETA_DIR / "corpus-v1.json").read_bytes())
    query = corpus["questions"][0]
    invites = [RegisterRequest(email=f"invited-{index}@example.com", fullname="Local Role Fixture",
                               password=f"local-only-synthetic-role-password-{index}") for index in range(3)]
    passages, attempts = [], []

    async def mock_wire(_, request):
        payload = json.loads(request.content)
        assert request.method == "POST"
        if str(request.url) == "https://api.jina.ai/v1/embeddings":
            assert payload["model"] == "jina-embeddings-v3" and payload["dimensions"] == 768
            if payload["task"] == "retrieval.passage":
                passages.extend(payload["input"])
                return httpx.Response(200, json={"data": [{"index": idx, "embedding": VECTOR}
                                                           for idx in range(len(payload["input"]))]})
            assert payload["task"] == "retrieval.query" and payload["input"] == query
            return httpx.Response(200, json={"data": [{"index": 0, "embedding": VECTOR}]})
        assert str(request.url) == ENDPOINT and request.headers["Authorization"] == "Bearer free"
        attempts.append(payload)
        instructions, untrusted = payload["messages"]
        assert instructions == {"role": "system", "content": ANSWER_INSTRUCTIONS_V2}
        data = json.loads(untrusted["content"])
        assert data["question"] == query and not data["history"]
        evidence = next(row for row in data["evidence"] if row["filename"] == "paper-moon-workshop.pdf")
        claim = corpus["documents"][evidence["filename"]][0]
        assert claim in evidence["text"]
        return response(choices=[{"message": {"content": response_json(claim, (evidence["id"],))},
                                  "finish_reason": "stop"}], usage={"prompt_tokens": 90, "completion_tokens": 10,
                                                                   "total_tokens": 100})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", mock_wire)
    for key, value in {
        "ENVIRONMENT": "production", "WEB_CONCURRENCY": "1", "COOKIE_SAMESITE": "lax",
        "FRONTEND_URL": BETA_FRONTEND_ORIGIN, "BACKEND_URL": BETA_BACKEND_ORIGIN,
        "MONGODB_COLLECTION_NAME": "documents", "JWT_SECRET_KEY": "local-synthetic-signing-fixture-only",
        "PROVIDER_PRIVACY_APPROVALS": "freellm,jina", "JINA_API_KEY": "local-synthetic-jina-key",
        "FREELLM_USER_TOKENS_PER_DAY": "1000000", "FREELLM_USER_REQUESTS_PER_DAY": "1000",
        "FREELLM_DEPLOYMENT_TOKENS_PER_DAY": "3000000", "FREELLM_DEPLOYMENT_REQUESTS_PER_DAY": "3000",
    }.items():
        monkeypatch.setenv(key, value)

    async def scenario():
        name = f"cyphr_beta_role_test_{uuid4().hex}"
        canary = f"cyphr_role_canary_{uuid4().hex}"
        root = AsyncIOMotorClient(ROOT_URI, serverSelectionTimeoutMS=3000)
        anonymous = AsyncIOMotorClient(LOCAL, serverSelectionTimeoutMS=3000)
        clients = {}
        try:
            await root.admin.command("ping")
            await forbidden(anonymous[name].users.find_one())
            async for role, uri in install_roles(root, name, canary):
                clients[role] = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=3000)
                if role == "cyphr_beta_provisioner":
                    provision_uri = uri
                elif role == "cyphr_beta_runtime":
                    runtime_uri = uri
            provision, search, operator = [clients[f"cyphr_beta_{suffix}"][name]
                                           for suffix in ("provisioner", "search_admin", "quota_operator")]
            await verify_denials(clients["cyphr_beta_runtime"], provision, search, operator, name, canary)
            monkeypatch.setenv("MONGODB_URI", runtime_uri)
            monkeypatch.setenv("MONGODB_DB_NAME", name)
            preflight = MongoStore(MongoSettings.from_env())
            try:
                await preflight.ensure_indexes()
                assert preflight.readiness.m01 == preflight.readiness.m03 == "ready"
            finally:
                preflight.close()

            operator = operator.with_options(write_concern=WriteConcern(w="majority", wtimeout=5000))
            bundle, chunks, manifest = await seed_corpus(provision, search, operator, provision_uri,
                                                         tmp_path, corpus, prepare, invites)
            for key, value in {
                "BETA_MODE": "true", "BETA_ALLOWED_USER_IDS": ",".join(user["user_id"] for user in bundle["users"]),
                "BETA_TEST_MANIFEST_PATH": str(manifest), "LLM_FREELLM_ENABLED": "true",
            }.items():
                monkeypatch.setenv(key, value)
            app = create_app()
            async with app.router.lifespan_context(app):
                with pytest.raises(RuntimeError, match="worker start blocked"):
                    overlap = create_app()
                    async with overlap.router.lifespan_context(overlap):
                        pytest.fail("overlapping process completed startup")
                await check_workflow(app, operator, invites, bundle, chunks, query)
            with pytest.raises(RuntimeError, match="worker start blocked"):
                async with app.router.lifespan_context(app):
                    pytest.fail("replacement started without operator recovery")
            previous = await operator.freellm_quota.find_one({"_id": STATE_ID})
            assert (await operator.freellm_quota.update_one(
                {"_id": STATE_ID, "revision": previous["revision"], "worker_id": previous["worker_id"]},
                {"$set": {"paused": True}, "$inc": {"revision": 1}},
            )).matched_count == 1
            match = {"_id": STATE_ID, "worker_id": previous["worker_id"], "paused": True}
            clear = {"$unset": {"worker_id": "", "worker_started_at": ""}, "$inc": {"revision": 1}}
            assert not (await operator.freellm_quota.update_one({**match, "revision": previous["revision"]}, clear)).matched_count
            assert (await operator.freellm_quota.update_one({**match, "revision": previous["revision"] + 1}, clear)).matched_count == 1
            async with app.router.lifespan_context(app):
                replacement = await operator.freellm_quota.find_one({"_id": STATE_ID})
                assert replacement["worker_id"] != previous["worker_id"] and replacement["paused"]
                assert replacement["days"] == previous["days"] and replacement["next_start"] == previous["next_start"]
            assert len(passages) == 6 and len(attempts) == 1
        finally:
            for client in clients.values():
                client.close()
            anonymous.close()
            try:
                await root[name].command("dropAllUsersFromDatabase")
                await root[name].command("dropAllRolesFromDatabase")
                await root.drop_database(name)
                await root.drop_database(canary)
            finally:
                root.close()

    asyncio.run(scenario())
