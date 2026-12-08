"""Conversation integrity regressions against a disposable local MongoDB database."""

import asyncio
import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from pymongo.errors import AutoReconnect
from pymongo.operations import SearchIndexModel

from app.core.dependencies import get_current_user
from app.core.lifecycle import Runtime
from app.domains.document_registry import READY, FAILED
from database import ensure_chat_turn_index
from main import create_app
from migrations.m05_conversation_versions import migrate_conversations
from provider_privacy import ProviderRequestError
from tests.evals.protocol import completion as model_completion, response_json
from tests.test_m04_ingestion import ATLAS_URI, ORIGIN, SCOPE, VECTOR, fake_provider, local_store, settings  # noqa: F401


ANSWER = "Synthetic answer\n\n### 📚 Sources:\n- **reference.pdf** (Page 2)"


@asynccontextmanager
async def chat_client(settings, store, *, user_id=SCOPE["user_id"]):
    await ensure_chat_turn_index(store.chats_collection)
    runtime = Runtime(settings, store)
    app = create_app(runtime=runtime)
    app.state.limiter.enabled = False
    app.dependency_overrides[get_current_user] = lambda: {"user_id": user_id}
    with (
        patch.object(runtime.llm, "resolve_provider"),
        patch.object(runtime.embeddings, "resolve_embedding"),
        patch.object(runtime.retrieval, "generate_chat_response", new=AsyncMock(return_value=ANSWER)) as generate,
        patch.object(runtime.retrieval, "generate_auto_title", new=AsyncMock(return_value="Synthetic title")),
    ):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://localhost:8000", headers={"Origin": ORIGIN},
        ) as client:
            token = (await client.get("/api/csrf")).json()["csrf_token"]
            client.headers["X-CSRF-Token"] = token
            yield client, generate


def send(client, message="first question", *, key=None, **fields):
    headers = {} if key is None else {"Idempotency-Key": key}
    return client.post("/chat", json={"message": message, **fields}, headers=headers)


def test_concurrent_distinct_turns_reject_stale_history_and_preserve_order(settings):
    async def scenario():
        async with local_store() as store, chat_client(settings, store) as (client, generate):
            initial = (await send(client)).json()
            chat_id = initial["chat_id"]
            path = f"/api/chats/{chat_id}"
            started, finish = asyncio.Event(), asyncio.Event()

            async def respond(message, *args, **kwargs):
                if message == "slow follow-up":
                    started.set()
                    await finish.wait()
                return ANSWER

            generate.side_effect = respond
            async with asyncio.timeout(10):
                slow = asyncio.create_task(send(client, "slow follow-up", chat_id=chat_id, key="slow"))
                await started.wait()
                fast = await send(client, "fast follow-up", chat_id=chat_id, key="fast", expected_version=1)
                assert fast.status_code == 200 and fast.json()["version"] == 2
                finish.set()
                assert (await slow).status_code == 409
            assert generate.await_args_list[-2].kwargs["chat_history"] == generate.await_args_list[-1].kwargs["chat_history"]
            assert (await send(client, "retry", chat_id=chat_id, expected_version=1)).status_code == 409
            assert generate.await_count == 3
            third = await send(client, "slow follow-up", chat_id=chat_id, expected_version=2, key="slow")
            assert third.status_code == 200 and third.json()["version"] == 3
            record = (await client.get(path)).json()
            assert record["version"] == 3 and "turn_receipts" not in record
            messages = record["messages"]
            assert [row["role"] for row in messages] == ["user", "assistant"] * 3
            assert [row["sequence"] for row in messages] == list(range(6))
            assert len({row["id"] for row in messages}) == 6
            assert [row["content"] for row in messages] == ["first question", ANSWER, "fast follow-up", ANSWER, "slow follow-up", ANSWER]

    asyncio.run(scenario())


def test_same_key_races_replay_once_and_reject_changed_payloads(settings):
    async def scenario():
        async with local_store() as store, chat_client(settings, store) as (client, generate):
            barrier = asyncio.Barrier(2)

            async def answer(*args, **kwargs):
                await barrier.wait()
                return ANSWER

            generate.side_effect = answer
            async with asyncio.timeout(10):
                left, right = await asyncio.gather(send(client, key="first-key"), send(client, key="first-key"))
                assert left.status_code == right.status_code == 200
                assert left.json() == right.json()
                chat_id = left.json()["chat_id"]
                left, right = await asyncio.gather(
                    send(client, "follow-up", chat_id=chat_id, key="follow"),
                    send(client, "follow-up", chat_id=chat_id, key="follow"),
                )
                assert left.status_code == right.status_code == 200
                assert left.json() == right.json()
            generate.side_effect = None
            assert await store.chats_collection.count_documents(SCOPE) == 1
            for fields in ({"message": "different"}, {"provider": "gemini"}, {"model": "changed"}, {"expected_version": 0}):
                assert (await send(client, key="first-key", **fields)).status_code == 409
            assert (await send(client, chat_id=chat_id, key="first-key")).status_code == 409
            assert (await send(client, key="../bad-key")).status_code == 422
            assert (await send(client, expected_version=True)).status_code == 422
            assert generate.await_count == 4
            assert (await client.get(f"/api/chats/{chat_id}")).json()["version"] == 2

    asyncio.run(scenario())


def test_provider_failure_and_generation_cancellation_leave_no_orphan(settings):
    async def scenario():
        async with local_store() as store, chat_client(settings, store) as (client, generate):
            generate.side_effect = ProviderRequestError("Synthetic provider failure")
            assert (await send(client, key="retry-after-provider")).status_code == 502
            assert await store.chats_collection.count_documents(SCOPE) == 0

            started = asyncio.Event()

            async def wait(*args, **kwargs):
                started.set()
                await asyncio.Event().wait()

            generate.side_effect = wait
            async with asyncio.timeout(10):
                pending = asyncio.create_task(send(client, key="retry-after-provider"))
                await started.wait()
                pending.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await pending
            assert await store.chats_collection.count_documents(SCOPE) == 0
            assert not (await store.knowledge_bases_collection.find_one(SCOPE)).get("active_write_leases")

            generate.side_effect = None
            saved = await send(client, key="retry-after-provider")
            assert saved.status_code == 200
            chat_id = saved.json()["chat_id"]
            generate.side_effect = ProviderRequestError("Synthetic provider failure")
            assert (await send(client, "follow-up", chat_id=chat_id)).status_code == 502
            stored = await store.chats_collection.find_one({**SCOPE, "chat_id": chat_id})
            assert stored["version"] == 1 and len(stored["messages"]) == 2

    asyncio.run(scenario())


def test_uncertain_insert_and_append_are_resolved_by_same_key(settings):
    async def scenario():
        async with local_store() as store, chat_client(settings, store) as (client, generate):
            insert_one, update_one = store.chats_collection.insert_one, store.chats_collection.update_one

            async def lost_insert(doc):
                await insert_one(doc)
                raise AutoReconnect("synthetic lost acknowledgement")

            with patch.object(store.chats_collection, "insert_one", side_effect=lost_insert):
                assert (await send(client, key="lost-insert")).status_code == 500
            assert len((await store.knowledge_bases_collection.find_one(SCOPE))["active_write_leases"]) == 1
            replay = await send(client, key="lost-insert")
            assert replay.status_code == 200 and replay.json()["response"] == ANSWER
            assert generate.await_count == 1
            chat_id = replay.json()["chat_id"]

            async def lost_update(*args, **kwargs):
                await update_one(*args, **kwargs)
                raise AutoReconnect("synthetic lost acknowledgement")

            payload = {"message": "next", "chat_id": chat_id, "expected_version": 1, "key": "lost-append"}
            with patch.object(store.chats_collection, "update_one", side_effect=lost_update):
                assert (await send(client, **payload)).status_code == 500
            appended = await send(client, **payload)
            assert appended.status_code == 200 and appended.json()["version"] == 2
            assert generate.await_count == 2

            payload.update(message="third", expected_version=2, key="failed-append")
            with patch.object(store.chats_collection, "update_one", side_effect=AutoReconnect("synthetic uncommitted request")):
                assert (await send(client, **payload)).status_code == 500
            assert (await client.get(f"/api/chats/{chat_id}")).json()["version"] == 2
            assert (await send(client, **payload)).json()["version"] == 3
            assert await store.chats_collection.count_documents(SCOPE) == 1

            written = asyncio.Event()

            async def cancel_after_write(*args, **kwargs):
                await update_one(*args, **kwargs)
                written.set()
                await asyncio.Event().wait()

            payload.update(message="fourth", expected_version=3, key="cancelled-append")
            with patch.object(store.chats_collection, "update_one", side_effect=cancel_after_write):
                async with asyncio.timeout(10):
                    pending = asyncio.create_task(send(client, **payload))
                    await written.wait()
                    pending.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await pending
            assert (await send(client, **payload)).json()["version"] == 4
            assert (await send(client, key="lost-insert")).json() == replay.json()
            stored = await store.chats_collection.find_one({**SCOPE, "chat_id": chat_id})
            assert stored["version"] == 4 and len(stored["messages"]) == 8

    asyncio.run(scenario())


def test_title_chat_and_kb_deletion_races(settings):
    async def scenario():
        async with local_store() as store, chat_client(settings, store) as (client, generate):
            created = await client.post("/api/chats/new")
            chat_id = created.json()["chat_id"]
            path = f"/api/chats/{chat_id}"
            started, finish = asyncio.Event(), asyncio.Event()

            async def pause(*args, **kwargs):
                started.set()
                await finish.wait()
                return ANSWER

            generate.side_effect = pause

            async def with_paused_post(mutation, chat_id, key):
                started.clear()
                finish.clear()
                async with asyncio.timeout(10):
                    pending = asyncio.create_task(send(client, chat_id=chat_id, key=key))
                    await started.wait()
                    try:
                        assert (await mutation()).status_code == 200
                    finally:
                        finish.set()
                    return await pending

            result = await with_paused_post(lambda: client.patch(path + "/title", json={"title": "My title"}), chat_id, "title-race")
            assert result.status_code == 409
            record = (await client.get(path)).json()
            assert record["version"] == 1 and record["title"] == "My title" and record["messages"] == []
            assert (await send(client, chat_id=chat_id, key="committed")).status_code == 200
            result = await with_paused_post(lambda: client.delete(path), chat_id, "delete-race")
            assert result.status_code == 404
            assert (await client.get(path)).status_code == 404
            assert (await client.get("/api/chats")).json() == []
            tombstone = await store.chats_collection.find_one({**SCOPE, "chat_id": chat_id})
            assert "messages" not in tombstone and "title" not in tombstone and len(tombstone["turn_receipts"]) == 1
            assert set(tombstone["turn_receipts"][0]) == {"key"}
            assert (await send(client, chat_id=chat_id, key="committed")).status_code == 409

            first = await send(client, key="keyed-first")
            assert (await client.delete(f"/api/chats/{first.json()['chat_id']}")).status_code == 200
            assert (await send(client, key="keyed-first")).status_code == 409
            kb_id = (await client.post("/api/kbs", json={"name": "Disposable"})).json()["kb_id"]
            started.clear()
            finish.clear()
            async with asyncio.timeout(10):
                pending = asyncio.create_task(send(client, kb_id=kb_id, key="kb-first"))
                await started.wait()
                try:
                    assert (await client.delete(f"/api/kbs/{kb_id}")).status_code == 200
                finally:
                    finish.set()
                assert (await pending).status_code == 404
            assert await store.chats_collection.count_documents({"kb_id": kb_id}) == 0

    asyncio.run(scenario())


def test_receipts_and_conversations_are_scoped_to_user_and_kb(settings):
    async def scenario():
        async with local_store() as store, chat_client(settings, store) as (alice, _):
            other_kb = (await alice.post("/api/kbs", json={"name": "Second"})).json()["kb_id"]
            first = await send(alice, key="shared")
            separate = await send(alice, "different question", key="shared", kb_id=other_kb)
            assert first.status_code == separate.status_code == 200
            chat_id = first.json()["chat_id"]
            assert separate.json()["chat_id"] != chat_id
            assert (await send(alice, chat_id=chat_id, kb_id=other_kb)).status_code == 404
            async with chat_client(settings, store, user_id="m05-bob") as (bob, _):
                different = await send(bob, "Bob's question", key="shared")
                assert different.status_code == 200 and different.json()["chat_id"] != chat_id
                assert (await bob.get(f"/api/chats/{chat_id}")).status_code == 404
                assert (await bob.delete(f"/api/chats/{chat_id}")).status_code == 404
                assert (await send(bob, key="shared", kb_id=other_kb)).status_code == 404

    asyncio.run(scenario())


def test_additive_legacy_migration_preserves_order_ids_and_citations(settings):
    async def scenario():
        async with local_store() as store, chat_client(settings, store) as (client, generate):
            legacy = {**SCOPE, "chat_id": "legacy", "title": "Legacy", "messages": [
                {"id": "legacy-user", "role": "user", "content": "original"},
                {"role": "assistant", "content": ANSWER, "citations": [{"doc_id": "original-doc", "page": 2}]},
            ]}
            await store.chats_collection.insert_one(legacy)
            original = await store.chats_collection.find_one({"chat_id": "legacy"})
            response = await client.get("/api/chats/legacy")
            assert response.json()["version"] == 0 and response.json()["messages"] == original["messages"]
            assert await migrate_conversations(store) == {"pending": 1, "unsupported": 0, "updated": 0}
            with pytest.raises(ValueError, match="stopped writers"):
                await migrate_conversations(store, apply=True)
            args = {"apply": True, "writers_stopped": True, "writes_drained": True}
            assert await migrate_conversations(store, **args) == {"pending": 0, "unsupported": 0, "updated": 1}
            assert await migrate_conversations(store, **args) == {"pending": 0, "unsupported": 0, "updated": 0}
            assert await store.chats_collection.find_one({"chat_id": "legacy"}) == {**original, "version": 0}
            next_turn = await send(client, "continue", chat_id="legacy", expected_version=0)
            assert next_turn.status_code == 200
            assert generate.await_args.kwargs["chat_history"] == original["messages"]
            record = await store.chats_collection.find_one({"chat_id": "legacy"})
            assert record["messages"][:2] == original["messages"]
            assert [row["sequence"] for row in record["messages"][2:]] == [2, 3]

    asyncio.run(scenario())


def test_optional_pagination_preserves_order_scope_and_document_visibility(settings):
    async def scenario():
        async with local_store() as store, chat_client(settings, store) as (client, _):
            for label in ("one", "two", "three"):
                assert (await send(client, label, key=label)).status_code == 200
            chat_list = (await client.get("/api/chats")).json()
            expected = [row["chat_id"] for row in sorted(chat_list, key=lambda row: row["chat_id"])]
            # Tie the timestamps to verify the stable secondary sort key.
            timestamp = (await store.chats_collection.find_one(SCOPE))["created_at"]
            await store.chats_collection.update_many(SCOPE, {"$set": {"created_at": timestamp}})
            page = (await client.get("/api/chats", params={"limit": 1, "offset": 1})).json()
            assert [row["chat_id"] for row in page] == expected[1:2]
            assert (await client.get("/api/chats?limit=201")).status_code == 422

            await store.collection.insert_many([
                {**SCOPE, "doc_id": f"doc-{label}", "filename": f"{label}.pdf", "page": 2}
                for label in ("a-legacy", "b-ready", "c-failed")
            ])
            await store.document_registry.insert_many([
                {**SCOPE, "doc_id": "doc-b-ready", "filename": "b-ready.pdf", "status": READY, "page_count": 4},
                {**SCOPE, "doc_id": "doc-c-failed", "filename": "c-failed.pdf", "status": FAILED},
                {**SCOPE, "user_id": "m05-bob", "doc_id": "doc-foreign", "filename": "foreign.pdf", "status": READY},
            ])
            docs = (await client.get("/api/documents")).json()
            assert [row["doc_id"] for row in docs] == ["doc-a-legacy", "doc-b-ready"]
            assert (await client.get("/api/documents?limit=1&offset=1")).json() == docs[1:]
            assert (await client.get("/api/documents?limit=1")).json() == docs[:1]
            assert (await client.get("/api/documents?offset=-1")).status_code == 422
            store.registry_cutover = True
            assert (await client.get("/api/documents?limit=1")).json() == docs[1:]

    asyncio.run(scenario())


def test_atlas_ready_citation_is_committed_and_replayed(settings):
    if os.getenv("M03_ATLAS_LOCAL_URI") != ATLAS_URI:
        pytest.skip("Requires the allowlisted loopback Atlas Local instance on port 27029.")

    async def scenario():
        async with local_store(ATLAS_URI) as store:
            store.registry_cutover = True
            await ensure_chat_turn_index(store.chats_collection)
            for label, status in (("ready", READY), ("failed", FAILED)):
                identity = {**SCOPE, "doc_id": f"doc-{label}", "filename": f"{label}.pdf"}
                await store.document_registry.insert_one({**identity, "status": status, "published_attempt": "a"})
                await store.collection.insert_one({
                    **identity, "chunk_id": f"chunk-{label}", "page": 2, "page_start": 2, "page_end": 3, "text": f"synthetic {label} marker",
                    "registry_managed": True, "ingestion_attempt": "a", "embedding": VECTOR,
                    "embedding_provider": "jina", "embedding_model": "jina-embeddings-v3", "embedding_dimensions": 768,
                })
            spec = json.loads((Path(__file__).resolve().parents[2] / "infra/atlas/vector_index.json").read_text())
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
            completion = model_completion(response_json("Synthetic ready marker."))
            complete = AsyncMock(return_value=completion)
            llm = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=complete)))
            question = "Find relevant evidence"
            with (
                patch.object(runtime.llm, "get_provider_client", return_value=(llm, "gemini", "synthetic")),
                patch.object(runtime.embeddings, "get_embedding_provider", return_value=fake_provider()),
                patch.object(runtime.retrieval, "generate_auto_title", new=AsyncMock(return_value="Synthetic title")),
            ):
                for _ in range(20):
                    answer = await runtime.retrieval.generate_chat_response(question, **SCOPE)
                    if "[C1]" in answer:
                        break
                    await asyncio.sleep(0.25)
                assert "[C1]" in answer
                request = {"chat_id": None, "message": question, "provider": None, "model": None,
                           "expected_version": 0, "idempotency_key": "atlas-turn", "check_providers": lambda: None}
                saved = await runtime.conversations.generate(SCOPE, **request)
                prompt = complete.call_args.kwargs["messages"][1]["content"]
                assert "synthetic ready marker" in prompt and "synthetic failed marker" not in prompt
                assert saved["response"] == "Synthetic ready marker. [C1]" and saved["state"] == "answer"
                assert saved["citations"] == [{
                    "id": "C1", "doc_id": "doc-ready", "chunk_id": "chunk-ready", "filename": "ready.pdf",
                    "page_start": 2, "page_end": 3, "snippet": "synthetic ready marker",
                }]
                chat = await runtime.conversations.get(SCOPE, saved["chat_id"])
                assert chat["messages"][1]["content"] == saved["response"]
                assert chat["messages"][1]["citations"] == saved["citations"]
                await store.collection.delete_one({**SCOPE, "chunk_id": "chunk-ready"})
                complete.reset_mock()
                assert await runtime.conversations.generate(SCOPE, **request) == saved
                complete.assert_not_awaited()

    asyncio.run(scenario())


def test_rejected_completion_and_evidence_abstention_are_distinguishable(settings):
    from app.domains.chat_answers import ABSTENTION, ChatAnswer

    async def scenario():
        async with local_store() as store, chat_client(settings, store) as (client, generate):
            generate.side_effect = lambda *args, **kwargs: ChatAnswer.abstain("protocol_rejection")
            rejected = (await send(client, "malformed reply")).json()
            assert rejected["state"] == "abstain" and rejected["error"] == {
                "code": "invalid_output", "retryable": True,
            }

            generate.side_effect = lambda *args, **kwargs: ChatAnswer.abstain()
            empty = (await send(client, "no evidence", chat_id=rejected["chat_id"])).json()
            assert empty["state"] == "abstain" and "error" not in empty
            assert ABSTENTION in empty["response"]

            turns = (await client.get(f"/api/chats/{rejected['chat_id']}")).json()["messages"]
            assert turns[1]["error"] == {"code": "invalid_output", "retryable": True}
            assert "error" not in turns[3]

    asyncio.run(scenario())
