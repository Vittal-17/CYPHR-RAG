"""Document lifecycle regressions using synthetic PDFs/providers and loopback MongoDB."""

import asyncio
import io
import json
import os
import threading
import uuid
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
import services
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from pymongo.errors import AutoReconnect
from pymongo.operations import SearchIndexModel

from app.core.dependencies import get_current_user
from app.core.lifecycle import Runtime
from app.domains import ingestion
from app.domains.document_registry import DELETED, DELETING, FAILED, INGESTING, READY
from app.domains.retrieval import ABSTENTION
from config import MongoSettings, Settings, get_motor_client_options
from database import MongoStore, ensure_document_registry_indexes
from main import create_app
from migrations.m04_document_registry import migrate_document_registry, recover_ingestion


ORIGIN = "http://localhost:5173"
SCOPE = {"user_id": "m04-alice", "kb_id": "m04-alice-default"}
VECTOR = [1.0] + [0.0] * 767
MONGO_URI = "mongodb://127.0.0.1:27028"
ATLAS_URI = "mongodb://127.0.0.1:27029/?directConnection=true"


def pdf_bytes(text="A local sample document", *, pages=1, encrypted=False, page_texts=None):
    writer = PdfWriter()
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    })
    resources = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
    for content in page_texts if page_texts is not None else [text] * pages:
        page = writer.add_blank_page(width=160, height=120)
        page[NameObject("/Resources")] = resources
        stream = DecodedStreamObject()
        escaped = content.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        stream.set_data(f"BT /F1 12 Tf 10 90 Td ({escaped}) Tj ET".encode())
        page.replace_contents(stream)
    if encrypted:
        writer.encrypt("synthetic")
    with io.BytesIO() as output:
        writer.write(output)
        return output.getvalue()


@pytest.fixture
def settings(monkeypatch):
    for name, value in {
        "PYTHON_DOTENV_DISABLED": "1", "ENVIRONMENT": "development", "FRONTEND_URL": ORIGIN,
        "MONGODB_URI": MONGO_URI, "JWT_SECRET_KEY": "m04-synthetic-signing-key-only-for-tests",
    }.items():
        monkeypatch.setenv(name, value)
    base = Settings.from_env()
    return replace(base, max_pdf_size_mb=1, ingestion=replace(base.ingestion, max_pdf_size_bytes=1024 * 1024))


@asynccontextmanager
async def local_store(uri=MONGO_URI):
    name = f"cyphr_m04_test_{uuid.uuid4().hex}"
    store = MongoStore(MongoSettings(uri, name, "documents", get_motor_client_options()))
    try:
        await store.client.admin.command("ping")
        await ensure_document_registry_indexes(store.document_registry)
        await store.knowledge_bases_collection.insert_one({
            **SCOPE, "name": "Default", "name_canonical": "default", "is_default": True,
        })
        yield store
    finally:
        await store.client.drop_database(name)
        store.close()


def fake_provider():
    return MagicMock(
        provider_id="jina", model_id="jina-embeddings-v3", dimensions=768,
        embed_query=AsyncMock(return_value=VECTOR),
        embed_documents=AsyncMock(side_effect=lambda batch: [VECTOR] * len(batch)),
    )


@asynccontextmanager
async def api_client(settings, store, provider):
    runtime = Runtime(settings, store)
    app = create_app(runtime=runtime)
    app.state.limiter.enabled = False
    app.dependency_overrides[get_current_user] = lambda: {"user_id": SCOPE["user_id"]}
    with patch.object(runtime.embeddings, "get_embedding_provider", return_value=provider):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://localhost:8000", headers={"Origin": ORIGIN},
        ) as client:
            csrf = await client.get("/api/csrf")
            client.headers["X-CSRF-Token"] = csrf.json()["csrf_token"]
            yield client, runtime


def post_pdf(client, payload, filename="document.pdf", **kwargs):
    return client.post("/upload", files={"file": (filename, payload, "application/pdf")}, **kwargs)


def test_standalone_rejects_invalid_explicit_doc_ids_without_persistent_changes(settings):
    async def scenario():
        async with local_store() as store:
            runtime = Runtime(settings, store)
            provider = fake_provider()
            initial_kb = await store.knowledge_bases_collection.find_one(SCOPE)
            initial_indexes = await store.document_registry.index_information()
            payload = pdf_bytes()
            with (
                patch.object(services, "standalone_store", return_value=store),
                patch.object(services, "standalone_embeddings", return_value=runtime.embeddings),
                patch.object(runtime.embeddings, "get_embedding_provider", return_value=provider),
            ):
                for invalid_id in (" doc-1 ", "", " ", "../doc-1", "a@example.com", "a" * 129, 42):
                    with pytest.raises(ValueError, match="Invalid doc_id"):
                        await services.process_and_store_document("sample.pdf", payload, **SCOPE, doc_id=invalid_id)
                    with pytest.raises(ValueError, match="Invalid doc_id"):
                        await runtime.ingestion.process_and_store_document("sample.pdf", payload, **SCOPE, doc_id=invalid_id)
                    assert await store.document_registry.count_documents({}) == 0
                    assert await store.collection.count_documents({}) == 0
                    assert await store.knowledge_bases_collection.find_one(SCOPE) == initial_kb
                    assert await store.document_registry.index_information() == initial_indexes
            provider.embed_documents.assert_not_awaited()

    asyncio.run(scenario())


def test_upload_validates_pdf_and_returns_registry_metadata(settings):
    async def scenario():
        async with local_store() as store:
            provider = fake_provider()
            limits = replace(settings, ingestion=replace(settings.ingestion, max_pdf_pages=2))
            async with api_client(limits, store, provider) as (client, _):
                for payload, status, detail in (
                    (b"invalid", 400, "Invalid or corrupted"),
                    (b"%PDF-1.4\ncorrupt", 400, "Invalid or corrupted"),
                    (pdf_bytes(encrypted=True), 400, "Encrypted PDF"),
                    (pdf_bytes(pages=3), 413, "too many pages"),
                    (b"%PDF-" + b"x" * (1024 * 1024), 413, "too large"),
                ):
                    result = await post_pdf(client, payload)
                    assert result.status_code == status, result.text
                    assert detail in result.json()["detail"]

                async def oversized_body():
                    yield b"--test\r\nContent-Disposition: form-data; name=\"file\"; filename=\"test.pdf\"\r\n\r\n"
                    for _ in range(18):
                        yield b"x" * 65536
                    yield b"\r\n--test--\r\n"

                streamed = await client.post(
                    "/upload", headers={"Content-Type": "multipart/form-data; boundary=test"}, content=oversized_body(),
                )
                assert streamed.status_code == 413, streamed.text
                provider.embed_documents.assert_not_awaited()

                result = await post_pdf(client, pdf_bytes(pages=2), "incoming/unsafe?.PDF")
                assert result.status_code == 200, result.text
                document = result.json()
                assert document["filename"] == "unsafe_.PDF"
                assert document["page_count"] == 2 and document["status"] == READY
                assert (await client.get("/api/documents")).json() == [{
                    "doc_id": document["doc_id"], "filename": "unsafe_.PDF",
                    "kb_id": SCOPE["kb_id"], "status": READY, "page_count": 2,
                }]
                assert (await client.delete(f"/api/documents/{document['doc_id']}")).status_code == 200
                assert (await client.get("/api/documents")).json() == []
                assert await store.collection.count_documents(SCOPE) == 0
                assert await store.document_registry.count_documents({**SCOPE, "status": DELETED}) == 1

    asyncio.run(scenario())


def test_duplicate_claim_delete_race_and_reupload(settings):
    async def scenario():
        async with local_store() as store:
            async with api_client(settings, store, fake_provider()) as (client, runtime):
                provider = runtime.embeddings.get_embedding_provider()
                started = asyncio.Event()
                finish = asyncio.Event()

                async def embed(batch):
                    started.set()
                    await finish.wait()
                    return [VECTOR] * len(batch)

                provider.embed_documents.side_effect = embed
                payload = pdf_bytes()
                first = asyncio.create_task(post_pdf(client, payload, "same.pdf"))
                await asyncio.wait_for(started.wait(), 5)
                pending = await store.document_registry.find_one({**SCOPE, "status": INGESTING})
                doc_id = pending["doc_id"]
                assert (await client.get("/api/documents")).json() == []
                assert (await post_pdf(client, payload, "renamed.pdf")).status_code == 409
                assert (await client.delete(f"/api/documents/{doc_id}")).status_code == 409
                finish.set()
                assert (await first).json()["doc_id"] == doc_id
                replay = await post_pdf(client, payload, "renamed.pdf")
                assert replay.json()["doc_id"] == doc_id and replay.json()["filename"] == "same.pdf"
                provider.embed_documents.assert_awaited_once()
                another = await post_pdf(client, pdf_bytes("Other content"), "same.pdf")
                assert another.json()["doc_id"] != doc_id
                assert (await client.delete("/api/documents/same.pdf")).status_code == 409

                started.clear()
                finish.clear()
                delete_many = store.collection.delete_many

                async def delayed_delete(scope):
                    started.set()
                    await finish.wait()
                    return await delete_many(scope)

                with patch.object(store.collection, "delete_many", side_effect=delayed_delete):
                    deletion = asyncio.create_task(client.delete(f"/api/documents/{doc_id}"))
                    await asyncio.wait_for(started.wait(), 5)
                    assert await store.document_registry.count_documents({**SCOPE, "doc_id": doc_id, "status": DELETING}) == 1
                    assert [row["doc_id"] for row in (await client.get("/api/documents")).json()] == [another.json()["doc_id"]]
                    assert (await post_pdf(client, payload)).status_code == 409
                    finish.set()
                    assert (await deletion).status_code == 200

                replacement = await post_pdf(client, payload)
                assert replacement.json()["doc_id"] != doc_id
                assert await store.collection.count_documents(SCOPE) == 2

    asyncio.run(scenario())


def test_partial_write_and_offline_recovery_use_attempt_and_lease(settings):
    async def scenario():
        async with local_store() as store:
            async with api_client(settings, store, fake_provider()) as (client, _):
                insert_many = store.collection.insert_many

                async def partially_insert(chunks):
                    await insert_many(chunks[:1])
                    raise AutoReconnect("synthetic uncertain write")

                payload = pdf_bytes("A complete page.", pages=2)
                with patch.object(store.collection, "insert_many", side_effect=partially_insert):
                    assert (await post_pdf(client, payload)).status_code == 500
                record = await store.document_registry.find_one({**SCOPE, "status": INGESTING})
                chunk = await store.collection.find_one(SCOPE)
                assert await store.collection.count_documents(SCOPE) == 1
                assert (await client.get("/api/documents")).json() == []
                assert (await post_pdf(client, payload)).status_code == 409
                args = {**SCOPE, "doc_id": record["doc_id"], "expected_attempt": record["attempt"],
                        "expected_lease": record["lease_id"], "writers_stopped": True, "writes_drained": True}
                with pytest.raises(ValueError, match="stopped writers"):
                    await recover_ingestion(store, **{**args, "writers_stopped": False})
                assert (await recover_ingestion(store, **{**args, "user_id": "m04-bob"}))["status"] == "conflict_or_not_found"
                assert (await recover_ingestion(store, **{**args, "expected_attempt": "m04-wrong"}))["status"] == "conflict_or_not_found"
                assert (await recover_ingestion(store, **args))["status"] == "ok"
                assert (await recover_ingestion(store, **args))["status"] == "conflict_or_not_found"
                assert await store.collection.count_documents(SCOPE) == 0
                assert await store.document_registry.count_documents({**SCOPE, "status": FAILED}) == 1
                assert not (await store.knowledge_bases_collection.find_one(SCOPE)).get("active_write_leases")
                retried = await post_pdf(client, payload)
                assert retried.json()["doc_id"] == record["doc_id"]
                assert await store.collection.count_documents({**SCOPE, "chunk_id": chunk["chunk_id"]}) == 1
                assert await store.collection.count_documents(SCOPE) == 2

    asyncio.run(scenario())


def test_health_during_200_page_parse_and_parser_slots_survive_cancellation(settings):
    async def scenario():
        async with local_store() as store:
            async with api_client(settings, store, fake_provider()) as (client, runtime):
                began = threading.Event()
                unblock = threading.Event()
                parsed = ingestion._prepare_pdf
                loop = asyncio.get_running_loop()
                payload = pdf_bytes(pages=200)

                def slow_parse(*args):
                    began.set()
                    assert unblock.wait(5)
                    return parsed(*args)

                with patch("app.domains.ingestion._prepare_pdf", side_effect=slow_parse):
                    upload = asyncio.create_task(post_pdf(client, payload))
                    try:
                        assert await asyncio.to_thread(began.wait, 3)
                        start = loop.time()
                        assert (await client.get("/health")).status_code == 200
                        assert loop.time() - start < 0.1
                        upload.cancel()
                        with pytest.raises(asyncio.CancelledError):
                            await upload
                        assert runtime.ingestion._parsers._value == 1
                        assert await store.document_registry.count_documents({**SCOPE, "status": INGESTING}) == 1
                        assert (await client.get("/api/documents")).json() == []
                    finally:
                        unblock.set()
                for _ in range(100):
                    if runtime.ingestion._parsers._value == 2:
                        break
                    await asyncio.sleep(0.01)
                assert runtime.ingestion._parsers._value == 2
                runtime.embeddings.get_embedding_provider().embed_documents.assert_not_awaited()

    asyncio.run(scenario())


def test_embedding_deadline_and_chunk_bound(settings):
    async def scenario():
        async with local_store() as store:
            limits = replace(settings, ingestion=replace(settings.ingestion, max_chunks_per_document=1))
            async with api_client(limits, store, fake_provider()) as (client, runtime):
                provider = runtime.embeddings.get_embedding_provider()
                too_many = await post_pdf(client, pdf_bytes("A complete page.", pages=2))
                assert too_many.status_code == 413
                assert "too many text chunks" in too_many.json()["detail"]
                provider.embed_documents.assert_not_awaited()

                async def stall(_):
                    await asyncio.sleep(10)

                provider.embed_documents.side_effect = stall
                with patch.object(ingestion, "INGESTION_TIMEOUT_SECONDS", 0.2):
                    response = await post_pdf(client, pdf_bytes())
                assert response.status_code == 504, response.text
                assert await store.document_registry.count_documents({**SCOPE, "status": FAILED}) == 2
                assert await store.collection.count_documents(SCOPE) == 0
                assert not (await store.knowledge_bases_collection.find_one(SCOPE)).get("active_write_leases")

    asyncio.run(scenario())


def test_additive_migration_preserves_chunks_citations_and_verifies_cutover(settings):
    async def scenario():
        async with local_store() as store:
            chunk = {**SCOPE, "doc_id": "legacy-id", "chunk_id": "legacy-chunk", "filename": "old/nested.pdf",
                     "text": "Legacy text", "page": 3, "chunk_index": 0, "embedding": VECTOR}
            await store.collection.insert_one(chunk)
            chat = {**SCOPE, "chat_id": "legacy-chat", "messages": [{
                "role": "assistant", "citations": [{"doc_id": chunk["doc_id"], "chunk_id": chunk["chunk_id"], "page": 3}],
            }]}
            await store.chats_collection.insert_one(chat)
            assert (await migrate_document_registry(store)) == {"status": "dry_run", "counts": {"legacy_to_backfill": 1}}
            with pytest.raises(ValueError):
                await migrate_document_registry(store, apply=True)
            assert await store.document_registry.count_documents({}) == 0
            options = {"apply": True, "writers_stopped": True, "writes_drained": True}
            assert (await migrate_document_registry(store, **options))["status"] == "ok"
            assert (await migrate_document_registry(store, **options)) == {"status": "ok", "counts": {}}
            assert await store.collection.find_one(SCOPE) == chunk
            assert await store.chats_collection.find_one(SCOPE) == chat
            assert await store.document_registry_migrated()
            store.registry_cutover = True

            await store.collection.insert_one({**SCOPE, "doc_id": "stray-id", "chunk_id": "stray-chunk",
                                                "filename": "stray.pdf", "page": 1, "text": "Unregistered"})
            async with api_client(settings, store, fake_provider()) as (client, _):
                rows = (await client.get("/api/documents")).json()
                assert [row["doc_id"] for row in rows] == ["legacy-id"]
                assert (await client.delete("/api/documents/legacy-id")).status_code == 200
                assert await store.collection.find_one({"doc_id": "legacy-id"}) is None

    asyncio.run(scenario())


def test_batches_are_bounded_and_failure_after_staging_sweeps_chunks(settings):
    async def scenario():
        async with local_store() as store:
            limits = replace(
                settings, ingestion=replace(settings.ingestion, max_pdf_pages=600),
                embedding=replace(settings.embedding, batch_size=500),
            )
            provider = fake_provider()
            async with api_client(limits, store, provider) as (client, _):
                insert_many = store.collection.insert_many
                batch_sizes = []

                async def insert_batch(chunks):
                    batch_sizes.append(len(chunks))
                    return await insert_many(chunks)

                with patch.object(store.collection, "insert_many", new=insert_batch):
                    response = await post_pdf(client, pdf_bytes("A complete page.", pages=501))
                    assert response.status_code == 200, response.text
                    assert batch_sizes == [500, 1]
                    assert [len(call.args[0]) for call in provider.embed_documents.await_args_list] == [500, 1]

                provider.embed_documents.side_effect = [[VECTOR] * 500, RuntimeError("synthetic later failure")]
                batch_sizes.clear()
                with patch.object(store.collection, "insert_many", new=insert_batch):
                    failed = await post_pdf(client, pdf_bytes("Different document.", pages=501))
                    assert failed.status_code == 500, failed.text
                    assert batch_sizes == [500]
                failed_record = await store.document_registry.find_one({**SCOPE, "status": FAILED})
                assert await store.collection.count_documents({**SCOPE, "doc_id": failed_record["doc_id"]}) == 0
                assert await store.collection.count_documents(SCOPE) == 501

    asyncio.run(scenario())


def test_real_atlas_filters_registry_state_scope_and_attempt(settings):
    if os.getenv("M03_ATLAS_LOCAL_URI") != ATLAS_URI:
        pytest.skip("Requires the allowlisted loopback Atlas Local instance on port 27029.")
    async def scenario():
        async with local_store(ATLAS_URI) as store:
            store.registry_cutover = True
            provenance = {"embedding_provider": "jina", "embedding_model": "jina-embeddings-v3", "embedding_dimensions": 768}
            for label, state, owner, registered, published, marked in (
                ("ready", READY, SCOPE["user_id"], True, "attempt", True),
                ("ingesting", INGESTING, SCOPE["user_id"], True, "attempt", True),
                ("failed", FAILED, SCOPE["user_id"], True, "attempt", True),
                ("deleting", DELETING, SCOPE["user_id"], True, "attempt", True),
                ("deleted", DELETED, SCOPE["user_id"], True, "attempt", True),
                ("foreign", READY, "m04-bob", True, "attempt", True),
                ("stale", READY, SCOPE["user_id"], True, "different-attempt", True),
                ("orphan", None, SCOPE["user_id"], False, None, True),
                ("unregistered-legacy", None, SCOPE["user_id"], False, None, False),
                ("legacy", READY, SCOPE["user_id"], True, None, False),
            ):
                identity = {**SCOPE, "user_id": owner, "doc_id": f"m04-{label}", "filename": f"{label}.pdf"}
                if registered:
                    await store.document_registry.insert_one({
                        **identity, "status": state, "published_attempt": published, "legacy": not marked,
                    })
                await store.collection.insert_one({
                    **identity, **provenance, "chunk_id": f"chunk-{label}", "page": 1,
                    "embedding": VECTOR, "text": f"sample-{label}-marker",
                    **({"registry_managed": True, "ingestion_attempt": "attempt"} if marked else {}),
                })

            spec_path = Path(__file__).resolve().parents[2] / "infra" / "atlas" / "vector_index.json"
            spec = json.loads(spec_path.read_text())
            await store.collection.create_search_index(SearchIndexModel(
                name=spec["name"], type=spec["type"], definition=spec["definition"],
            ))
            async with asyncio.timeout(45):
                while True:
                    indexes = await store.collection.list_search_indexes(spec["name"]).to_list(length=1)
                    if indexes and indexes[0].get("queryable"):
                        break
                    await asyncio.sleep(0.25)
            runtime = Runtime(settings, store)
            provider = fake_provider()
            mock_answer = MagicMock(choices=[MagicMock(message=MagicMock(content="Synthetic response"))])
            llm = MagicMock()
            llm.chat.completions.create = AsyncMock(return_value=mock_answer)
            with (patch.object(runtime.embeddings, "get_embedding_provider", return_value=provider),
                  patch.object(runtime.llm, "get_provider_client", return_value=(llm, "gemini", "synthetic"))):
                for _ in range(20):
                    await runtime.retrieval.generate_chat_response("List complete details", **SCOPE)
                    call = llm.chat.completions.create.call_args
                    prompt = call.kwargs["messages"][1]["content"] if call else ""
                    if "sample-ready-marker" in prompt and "sample-legacy-marker" in prompt:
                        break
                    await asyncio.sleep(0.25)
                assert "sample-ready-marker" in prompt and "sample-legacy-marker" in prompt
                for hidden in ("ingesting", "failed", "deleting", "deleted", "foreign", "stale", "orphan", "unregistered-legacy"):
                    assert f"sample-{hidden}-marker" not in prompt
                llm.chat.completions.create.reset_mock()
                targeted = await runtime.retrieval.generate_chat_response("Find result", target_doc_id="m04-ingesting", **SCOPE)
                assert targeted == ABSTENTION
                llm.chat.completions.create.assert_not_awaited()

    asyncio.run(scenario())
