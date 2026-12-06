"""Provider policy tests using the real SDK and HTTPX with an in-process wire stub."""

import asyncio
import json
from dataclasses import replace
from itertools import count
from unittest.mock import AsyncMock, MagicMock

import dotenv
import httpx
import pytest

from app.domains import ingestion
from app.domains.chat_answers import ANSWER_INSTRUCTIONS_V2, CONDENSE_INSTRUCTIONS
from app.domains.evidence_first import EVIDENCE_FIRST_INSTRUCTIONS
from tests.evals.protocol import response_json

GEMINI = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
GROQ = "https://api.groq.com/openai/v1/chat/completions"
JINA = "https://api.jina.ai/v1/embeddings"
QUERY = "synthetic-private-query"
HISTORY = "synthetic-private-history"
CHUNK = "synthetic-private-document-chunk"
ECHO = "synthetic-upstream-error-with-private-content"
CLIENT_ADDRESSES = count(1)


@pytest.fixture
def providers(monkeypatch):
    # Install the synthetic transport and credentials before importing the app modules.
    sent = []

    def successful_response(request):
        body = json.loads(request.content)
        if str(request.url) == JINA:
            count = len(body["input"]) if isinstance(body["input"], list) else 1
            return httpx.Response(200, json={"data": [
                {"index": index, "embedding": [0.1] * 768} for index in range(count)
            ]})
        assert str(request.url) in {GEMINI, GROQ}
        if body.get("stream"):
            return httpx.Response(
                200,
                text='data: {"choices":[{"index":0,"delta":{"content":"synthetic-stream"}}]}\n\ndata: [DONE]\n\n',
                headers={"Content-Type": "text/event-stream"},
            )
        answer = "Synthetic answer"
        if body["messages"][0]["content"] == EVIDENCE_FIRST_INSTRUCTIONS:
            entry = json.loads(body["messages"][1]["content"])["evidence"][0]
            answer = json.dumps({"state": "answer", "claims": [
                {"text": answer, "evidence": [{"id": entry["id"], "quote": entry["text"]}]},
            ]})
        if body["messages"][0]["content"] == ANSWER_INSTRUCTIONS_V2:
            answer = response_json(answer)
        if body["messages"][0]["content"] == CONDENSE_INSTRUCTIONS:
            answer = json.loads(body["messages"][1]["content"])["question"] + " " + HISTORY
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": answer}}]})

    outcome = {"reply": successful_response}

    async def stub_transport(_, request):
        sent.append(request)
        return outcome["reply"](request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", stub_transport)
    monkeypatch.setattr(dotenv, "load_dotenv", lambda *args, **kwargs: False)
    # Standalone collection must be safe even next to a developer's real .env.
    for name, value in {
        "ENVIRONMENT": "development",
        "FRONTEND_URL": "http://localhost:5173",
        "BACKEND_URL": "http://localhost:8000",
        "MONGODB_URI": "mongodb://127.0.0.1:27028/cyphr_m02_test",
        "MONGODB_DB_NAME": "cyphr_m02_test",
        "JWT_SECRET_KEY": "synthetic-provider-test-secret-32-bytes",
        "GOOGLE_CLIENT_ID": "synthetic-google-id",
        "GOOGLE_CLIENT_SECRET": "synthetic-google-secret",
        "GITHUB_CLIENT_ID": "synthetic-github-id",
        "GITHUB_CLIENT_SECRET": "synthetic-github-secret",
        "JINA_EMBEDDING_MODEL": "jina-embeddings-v3",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("PROVIDER_PRIVACY_APPROVALS", "gemini,groq,jina")
    for name in ("GEMINI", "GROQ", "JINA"):
        monkeypatch.setenv(f"{name}_API_KEY", f"synthetic-{name.lower()}-key")
    import embeddings
    import llm_providers

    monkeypatch.setenv("EMBEDDING_PROVIDER", "jina")
    monkeypatch.setenv("LLM_GROQ_ENABLED", "true")
    monkeypatch.setenv("LLM_GEMINI_ENABLED", "true")
    monkeypatch.setattr(embeddings.standalone_clients(), "provider", None)
    monkeypatch.setattr(llm_providers.standalone_clients(), "default_provider", "groq")
    monkeypatch.setattr(llm_providers.standalone_clients(), "default_model", "openai/gpt-oss-20b")
    monkeypatch.setattr(llm_providers.standalone_clients(), "client_cache", {})
    for provider in llm_providers.standalone_clients().registry.values():
        monkeypatch.setattr(provider, "enabled", True)
    yield sent, outcome
    asyncio.run(embeddings.close_embedding_provider())
    asyncio.run(llm_providers.close_provider_clients())


@pytest.fixture
def chat_api(providers, monkeypatch):
    from fastapi.testclient import TestClient
    import database
    from app.core.dependencies import get_current_user
    from tests.app_support import make_test_app, mock_document_registry

    app = make_test_app()
    runtime = app.state.runtime
    monkeypatch.setattr(runtime.mongo, "document_registry", mock_document_registry())

    monkeypatch.setattr(database, "M01_INDEX_STATUS", "ready")
    monkeypatch.setattr(database, "M03_INDEX_STATUS", "ready")
    monkeypatch.setitem(
        app.dependency_overrides,
        get_current_user,
        lambda: {"user_id": "synthetic-user-id", "email": "synthetic@example.test"},
    )
    monkeypatch.setattr(runtime.mongo, "knowledge_bases_collection", MagicMock(
        find_one=AsyncMock(return_value={
            "kb_id": "synthetic-kb-id",
            "user_id": "synthetic-user-id",
            "name": "Default",
            "is_default": True,
        }),
        find_one_and_update=AsyncMock(return_value={
            "kb_id": "synthetic-kb-id",
            "user_id": "synthetic-user-id",
            "name": "Default",
            "is_default": True,
        }),
        update_one=AsyncMock(),
        insert_one=AsyncMock(),
    ))
    monkeypatch.setattr(runtime.mongo, "chats_collection", MagicMock(
        find_one=AsyncMock(return_value={
            "chat_id": "synthetic-chat",
            "user_id": "synthetic-user-id",
            "kb_id": "synthetic-kb-id",
            "title": "New Conversation",
            "messages": [
                {"role": "user", "content": HISTORY}, {"role": "assistant", "content": "Synthetic previous answer"}
            ],
        }),
        insert_one=AsyncMock(), update_one=AsyncMock(),
    ))
    monkeypatch.setattr(runtime.mongo, "collection", MagicMock(
        distinct=AsyncMock(return_value=["synthetic.pdf"]),
        aggregate=MagicMock(return_value=MagicMock(
            to_list=AsyncMock(return_value=[{
                "user_id": "synthetic-user-id", "kb_id": "synthetic-kb-id", "doc_id": "synthetic-doc",
                "chunk_id": "synthetic-chunk", "filename": "synthetic.pdf", "page": 1, "text": CHUNK, "score": 0.8,
            }])
        )),
    ))
    client = TestClient(app, client=(f"127.0.0.{next(CLIENT_ADDRESSES)}", 50000))
    origin = runtime.settings.frontend_url
    token = client.get("/api/csrf", headers={"Origin": origin}).json()["csrf_token"]
    client.headers.update({"Origin": origin, "X-CSRF-Token": token})
    yield client
    client.close()
    asyncio.run(runtime.close())


@pytest.mark.parametrize("provider", ["tokenforge", "conduit", "justworker", "tabitoken", "synthetic-unknown-provider"])
def test_rejected_chat_sends_no_data_even_to_approved_utilities(chat_api, providers, monkeypatch, provider):
    monkeypatch.setenv(f"LLM_{provider.upper()}_ENABLED", "true")
    monkeypatch.setenv(f"{provider.upper()}_API_KEY", "synthetic-relay-key")
    response = chat_api.post("/chat", json={"message": QUERY, "chat_id": "synthetic-chat", "provider": provider})
    assert response.status_code == 400
    assert QUERY not in response.text and provider not in response.text
    assert providers[0] == []
    assert provider not in chat_api.get("/api/llm/providers").text


@pytest.mark.parametrize("approval", ["", "groq,jina,tabitoken", "groq,jina,synthetic-unknown", "groq,,jina"])
def test_approval_fails_closed(chat_api, providers, monkeypatch, approval):
    monkeypatch.setenv("PROVIDER_PRIVACY_APPROVALS", approval)
    assert chat_api.post("/chat", json={"message": QUERY}).status_code == 503
    response = chat_api.get("/api/llm/providers")
    assert response.json() == {"providers": [], "default_provider": None, "default_model": None}
    assert "no-store" in response.headers["Cache-Control"]
    assert providers[0] == []


@pytest.mark.parametrize("setting,value", [
    ("EMBEDDING_PROVIDER", "google"),
    ("EMBEDDING_PROVIDER", "synthetic-unknown-embedding"),
    ("JINA_API_KEY", ""),
    ("JINA_EMBEDDING_MODEL", ""),
])
def test_invalid_embedding_blocks_chat_and_pdf_processing(chat_api, providers, monkeypatch, setting, value):
    if setting == "EMBEDDING_PROVIDER":
        monkeypatch.setattr(chat_api.app.state.runtime.embeddings, "settings", replace(chat_api.app.state.runtime.embeddings.settings, provider=value))
    else:
        monkeypatch.setenv(setting, value)
    monkeypatch.setattr(ingestion, "_read_pdf", lambda *_: ([{"page": 1, "text": CHUNK}], 1))
    chat = chat_api.post("/chat", json={"message": QUERY})
    upload = chat_api.post("/upload", files={"file": ("synthetic.pdf", b"%PDF-1.4 synthetic bytes", "application/pdf")})
    assert chat.status_code == upload.status_code == 503
    assert chat_api.get("/api/llm/providers").json()["providers"] == []
    assert providers[0] == []


def test_catalog_excludes_invalid_destination_and_unavailable_default(chat_api, providers, monkeypatch):
    monkeypatch.setattr(chat_api.app.state.runtime.llm.registry["groq"], "base_url", "https://api.groq.com/openai/v2")
    response = chat_api.get("/api/llm/providers").json()
    assert [provider["id"] for provider in response["providers"]] == ["gemini"]
    assert response["default_provider"] is None and response["default_model"] is None
    assert chat_api.post("/chat", json={"message": QUERY}).status_code == 503
    assert providers[0] == []


def test_configured_quarantined_default_does_not_fall_back(chat_api, providers, monkeypatch):
    monkeypatch.setattr(chat_api.app.state.runtime.llm, "default_provider", "tokenforge")
    assert chat_api.post("/chat", json={"message": QUERY}).status_code == 503
    catalog = chat_api.get("/api/llm/providers").json()
    assert [provider["id"] for provider in catalog["providers"]] == ["gemini", "groq"]
    assert catalog["default_provider"] is None and catalog["default_model"] is None
    assert providers[0] == []


def test_missing_llm_credential_blocks_cached_client_and_discovery(chat_api, providers, monkeypatch):
    import llm_providers

    llm_providers.get_provider_client("groq")
    monkeypatch.delenv("GROQ_API_KEY")
    response = chat_api.post("/chat", json={"message": QUERY, "provider": "groq"})
    assert response.status_code == 503
    assert "GROQ_API_KEY" not in response.text
    assert [provider["id"] for provider in chat_api.get("/api/llm/providers").json()["providers"]] == ["gemini"]
    assert providers[0] == []


@pytest.mark.parametrize("option,value", [
    ("base_url", "https://synthetic-destination.invalid/" + ECHO),
    ("api_key", ECHO),
    ("stream", True),
    ("model", ECHO * 8),
])
def test_chat_rejects_unsupported_options_without_reflecting_input(chat_api, providers, option, value):
    response = chat_api.post("/chat", json={"message": QUERY, option: value})
    assert response.status_code == 422
    assert ECHO not in response.text and QUERY not in response.text
    assert providers[0] == []


def test_allowed_rag_routes_sensitive_data_and_only_its_own_credential(chat_api, providers, monkeypatch):
    import embeddings
    import llm_providers

    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "OPENAI_BASE_URL"):
        monkeypatch.setenv(name, "https://synthetic-egress-proxy.invalid")
    monkeypatch.setenv("OPENAI_ORG_ID", "synthetic-unrelated-org")
    monkeypatch.setenv("OPENAI_PROJECT_ID", "synthetic-unrelated-project")
    monkeypatch.setenv("OPENAI_CUSTOM_HEADERS", "Cookie: synthetic-session\nAuthorization: Bearer other-key\nHost: synthetic-override.invalid")

    followup = f"What does it say about {QUERY}"
    response = chat_api.post("/chat", json={"message": followup, "chat_id": "synthetic-chat", "provider": "gemini"})
    assert response.status_code == 200
    assert response.json()["response"] == "Synthetic answer [C1]"
    assert response.json()["citations"][0]["chunk_id"] == "synthetic-chunk"
    assert embeddings.get_embedding_provider().client.trust_env is False
    assert llm_providers.get_provider_client("gemini")[0]._client.trust_env is False
    requests = providers[0]
    assert [str(request.url) for request in requests] == [GROQ, JINA, GEMINI, GROQ]
    assert [request.headers["Authorization"] for request in requests] == [
        "Bearer synthetic-groq-key", "Bearer synthetic-jina-key", "Bearer synthetic-gemini-key",
        "Bearer synthetic-groq-key",
    ]
    assert all(set(request.headers) == {"host", "authorization", "content-type", "content-length", "accept"}
               and request.headers["host"] == request.url.host for request in requests)
    assert followup.encode() in requests[0].content and HISTORY.encode() in requests[0].content
    assert json.loads(requests[1].content)["input"] == f"{followup} {HISTORY}"
    assert all(value.encode() in requests[2].content for value in (QUERY, HISTORY, CHUNK))
    assert QUERY.encode() in requests[3].content and CHUNK.encode() not in requests[3].content


def test_allowed_upload_posts_only_to_jina(chat_api, providers, monkeypatch):

    monkeypatch.setattr(ingestion, "_read_pdf", lambda *_: ([{"page": 1, "text": CHUNK}], 1))
    chat_api.app.state.runtime.mongo.collection.insert_many = AsyncMock()
    response = chat_api.post("/upload", files={"file": ("synthetic.pdf", b"%PDF-1.4 synthetic bytes", "application/pdf")})
    assert response.status_code == 200
    request, = providers[0]
    assert str(request.url) == JINA
    assert json.loads(request.content)["input"] == [CHUNK]
    assert request.headers["Authorization"] == "Bearer synthetic-jina-key"
    chat_api.app.state.runtime.mongo.collection.insert_many.assert_awaited_once()


def test_upload_storage_error_keeps_document_content_out_of_logs(chat_api, monkeypatch, caplog):

    filename = "synthetic-private-filename.pdf"
    monkeypatch.setattr(ingestion, "_read_pdf", lambda *_: ([{"page": 1, "text": CHUNK}], 1))
    chat_api.app.state.runtime.mongo.collection.insert_many = AsyncMock(side_effect=RuntimeError(CHUNK))
    response = chat_api.post("/upload", files={"file": (filename, b"%PDF-1.4 synthetic bytes", "application/pdf")})
    assert response.status_code == 500
    assert response.json()["detail"] == "Database insertion failed. Upload aborted."
    assert "Document storage failed" in caplog.text
    assert all(secret not in response.text + caplog.text for secret in (filename, CHUNK))


def test_disabled_utility_and_failed_answer_do_not_fallback(chat_api, providers, monkeypatch, caplog):
    monkeypatch.setenv("PROVIDER_PRIVACY_APPROVALS", "gemini,jina")
    sent, outcome = providers
    success = outcome["reply"]

    def fail_answer(request):
        if str(request.url) == GEMINI:
            return httpx.Response(500, json={"error": {"message": ECHO + QUERY}})
        return success(request)

    outcome["reply"] = fail_answer
    response = chat_api.post("/chat", json={"message": QUERY, "chat_id": "synthetic-chat", "provider": "gemini"})
    assert response.status_code == 502
    assert [str(request.url) for request in sent] == [JINA, GEMINI]
    assert json.loads(sent[0].content)["input"] == QUERY
    assert all(secret not in response.text + caplog.text for secret in (ECHO, QUERY, "synthetic-gemini-key"))


def test_embedding_error_body_is_redacted(chat_api, providers, caplog):
    sent, outcome = providers
    outcome["reply"] = lambda _: httpx.Response(400, json={"error": ECHO + QUERY + "synthetic-jina-key"})
    response = chat_api.post("/chat", json={"message": QUERY})
    assert response.status_code == 502
    assert [str(request.url) for request in sent] == [JINA]
    assert all(secret not in response.text + caplog.text for secret in (ECHO, QUERY, "synthetic-jina-key"))


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("base_url", [
    "http://api.groq.com/openai/v1/",
    "https://api.groq.com:8443/openai/v1/",
    "https://api.groq.com/openai/v2/",
    "https://api.groq.com.synthetic-relay.invalid/openai/v1/",
    "https://synthetic-user@api.groq.com/openai/v1/",
])
def test_final_llm_url_override_never_reaches_transport(providers, stream, base_url):
    from llm_providers import create_completion, get_provider_client
    from provider_privacy import ProviderRequestError

    client, _, model = get_provider_client("groq")
    client.base_url = base_url
    with pytest.raises(ProviderRequestError):
        asyncio.run(create_completion(client, model=model, messages=[{"role": "user", "content": QUERY}], stream=stream))
    assert providers[0] == []


def test_final_embedding_url_override_never_reaches_transport(providers):
    from embeddings import get_embedding_provider
    from provider_privacy import ProviderPolicyError

    client = get_embedding_provider().client
    with pytest.raises(ProviderPolicyError):
        asyncio.run(client.post(JINA + "?forward=synthetic", json={"input": CHUNK}))
    assert providers[0] == []


@pytest.mark.parametrize("location", ["https://synthetic-relay.invalid/echo", "/openai/v1/chat/completions"])
@pytest.mark.parametrize("kind", ["chat", "stream", "embedding"])
def test_redirect_never_sends_a_second_request(providers, location, kind):
    import llm_providers
    from embeddings import EmbeddingError, get_embedding_provider
    from provider_privacy import ProviderRequestError

    sent, outcome = providers
    outcome["reply"] = lambda _: httpx.Response(307, json={"error": ECHO}, headers={"Location": location})
    if kind == "embedding":
        with pytest.raises(EmbeddingError, match="unexpected redirect"):
            asyncio.run(get_embedding_provider().embed_query(QUERY))
        assert [str(request.url) for request in sent] == [JINA]
    else:
        client, _, model = llm_providers.get_provider_client("groq")
        with pytest.raises(ProviderRequestError) as failure:
            asyncio.run(llm_providers.create_completion(
                client, model=model, messages=[{"role": "user", "content": QUERY}], stream=kind == "stream",
            ))
        assert [str(request.url) for request in sent] == [GROQ]
        assert ECHO not in str(failure.value) and location not in str(failure.value)


def test_approved_stream_uses_the_same_guard(providers):
    from llm_providers import create_completion, get_provider_client

    async def read_stream():
        client, _, model = get_provider_client("groq")
        stream = await create_completion(client, model=model, messages=[{"role": "user", "content": QUERY}], stream=True)
        async with stream:
            return [piece.choices[0].delta.content async for piece in stream]

    assert asyncio.run(read_stream()) == ["synthetic-stream"]
    request, = providers[0]
    assert str(request.url) == GROQ
    assert request.headers["Authorization"] == "Bearer synthetic-groq-key"
