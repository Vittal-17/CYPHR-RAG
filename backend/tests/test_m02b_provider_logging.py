"""Exercise real SDK, HTTPX, and HTTPCore logging with a synthetic byte stream."""

import asyncio
import json
import logging
from collections import deque

import dotenv
import httpcore
import pytest
from httpcore._backends.auto import AutoBackend

PROMPT = "synthetic-log-private-prompt"
HISTORY = "synthetic-log-private-history"
CHUNK = "synthetic-log-private-document"
KEY = "synthetic-log-private-provider-key"
BODY = "synthetic-log-private-upstream-body"
OVERRIDE = "synthetic-log-private-url-override"
REASON = "synthetic-log-private-reason-phrase"
SECRETS = (PROMPT, HISTORY, CHUNK, KEY, BODY, OVERRIDE, REASON)
MESSAGES = [
    {"role": "system", "content": CHUNK},
    {"role": "assistant", "content": HISTORY},
    {"role": "user", "content": PROMPT},
]
GROQ_HOST = "api.groq.com"
JINA_HOST = "api.jina.ai"


@pytest.fixture(params=["sdk-environment", "explicit-debug"])
def diagnostics(request, monkeypatch, caplog):
    # Load no repository .env and replace real sockets before SDK/client creation.
    monkeypatch.setattr(dotenv, "load_dotenv", lambda *args, **kwargs: False)
    monkeypatch.setenv("PROVIDER_PRIVACY_APPROVALS", "groq,jina")
    monkeypatch.setenv("GROQ_API_KEY", KEY)
    monkeypatch.setenv("JINA_API_KEY", KEY)
    monkeypatch.setenv("JINA_EMBEDDING_MODEL", "jina-embeddings-v3")
    monkeypatch.setenv("OPENAI_LOG", "debug" if request.param == "sdk-environment" else "")
    replies = deque()
    connections = []
    written = []

    class WireStream(httpcore.AsyncMockStream):
        async def write(self, buffer, timeout=None):
            written.append(buffer)

    async def connect_tcp(_, host, port, **kwargs):
        connections.append((host, port))
        assert (host, port) in {(GROQ_HOST, 443), (JINA_HOST, 443)}
        return WireStream([replies.popleft()])

    monkeypatch.setattr(AutoBackend, "connect_tcp", connect_tcp)
    caplog.set_level(logging.INFO)
    caplog.set_level(logging.WARNING, logger="openai")
    caplog.set_level(logging.INFO, logger="httpx")
    caplog.set_level(logging.WARNING, logger="httpcore")
    from openai._utils._logs import setup_logging
    import embeddings
    import llm_providers

    if request.param == "sdk-environment":
        setup_logging()
        assert logging.getLogger("openai._base_client").isEnabledFor(logging.DEBUG)
    else:
        for name in ("openai._base_client", "httpx", "httpcore.connection", "httpcore.http11"):
            caplog.set_level(logging.DEBUG, logger=name)
    caplog.handler.setLevel(logging.DEBUG)

    monkeypatch.setenv("EMBEDDING_PROVIDER", "jina")
    monkeypatch.setattr(llm_providers.standalone_clients().registry["groq"], "enabled", True)
    monkeypatch.setattr(llm_providers.standalone_clients(), "client_cache", {})
    yield replies, connections, written

    asyncio.run(llm_providers.close_provider_clients())


def wire_response(status, body, content_type="application/json", extra_headers=""):
    payload = body.encode()
    return (
        f"HTTP/1.1 {status} {REASON}\r\n"
        f"Content-Type: {content_type}\r\n"
        f"Content-Length: {len(payload)}\r\n"
        f"X-Request-Id: {PROMPT}\r\n"
        f"X-Private-Echo: {KEY} {HISTORY} {CHUNK} {BODY}\r\n"
        f"{extra_headers}"
        "Connection: close\r\n\r\n"
    ).encode() + payload


def assert_safe_logs(caplog):
    raw_records = repr([(r.msg, r.args, r.exc_info, r.stack_info) for r in caplog.records])
    assert not any(secret in caplog.text or secret in raw_records for secret in SECRETS)


def test_completion_diagnostics_exclude_sensitive_fields(diagnostics, caplog):
    from llm_providers import create_completion, get_provider_client

    replies, connections, written = diagnostics
    replies.append(wire_response(200, json.dumps({"choices": [{"message": {"content": BODY}}]})))

    async def complete():
        client, _, model = get_provider_client("groq")
        return await create_completion(client, model=model, messages=MESSAGES)

    response = asyncio.run(complete())
    assert response.choices[0].message.content == BODY
    assert connections == [(GROQ_HOST, 443)] and not replies
    assert all(secret.encode() in b"".join(written) for secret in (KEY, PROMPT, HISTORY, CHUNK))
    assert_safe_logs(caplog)
    assert "Provider response provider=groq operation=llm status=200" in caplog.text


def test_completion_error_body_is_safe_to_log(diagnostics, caplog):
    from llm_providers import create_completion, get_provider_client
    from provider_privacy import ProviderRequestError

    replies, connections, _ = diagnostics
    replies.append(wire_response(400, json.dumps({"error": {"message": BODY}})))

    async def complete():
        client, _, model = get_provider_client("groq")
        try:
            await create_completion(client, model=model, messages=MESSAGES)
        except ProviderRequestError:
            logging.getLogger(__name__).exception("Synthetic completion error")

    asyncio.run(complete())
    assert connections == [(GROQ_HOST, 443)]
    assert_safe_logs(caplog)
    assert "Provider response provider=groq operation=llm status=400" in caplog.text


def test_stream_diagnostics_exclude_sensitive_fields(diagnostics, caplog):
    from llm_providers import create_completion, get_provider_client

    replies, connections, _ = diagnostics
    event = json.dumps({"choices": [{"index": 0, "delta": {"content": BODY}}]})
    replies.append(wire_response(200, f"data: {event}\n\ndata: [DONE]\n\n", "text/event-stream"))

    async def consume():
        client, _, model = get_provider_client("groq")
        async with await create_completion(client, model=model, messages=MESSAGES, stream=True) as stream:
            return [item.choices[0].delta.content async for item in stream]

    assert asyncio.run(consume()) == [BODY]
    assert connections == [(GROQ_HOST, 443)]
    assert_safe_logs(caplog)


def test_stream_error_body_is_safe_to_log(diagnostics, caplog):
    from llm_providers import create_completion, get_provider_client
    from provider_privacy import ProviderRequestError

    replies, connections, _ = diagnostics
    event = json.dumps({"error": {"message": BODY}})
    replies.append(wire_response(200, f"data: {event}\n\n", "text/event-stream"))

    async def consume():
        client, _, model = get_provider_client("groq")
        try:
            async with await create_completion(client, model=model, messages=MESSAGES, stream=True) as stream:
                await anext(stream)
        except Exception as exc:
            logging.getLogger(__name__).exception("Synthetic stream error")
            return exc

    error = asyncio.run(consume())
    assert connections == [(GROQ_HOST, 443)]
    assert_safe_logs(caplog)
    assert isinstance(error, ProviderRequestError)


def test_embedding_retry_keeps_only_safe_diagnostics(diagnostics, caplog):
    from embeddings import JinaEmbeddingProvider

    replies, connections, written = diagnostics
    replies.append(wire_response(429, json.dumps({"error": BODY}), extra_headers="Retry-After: 0\r\n"))
    replies.append(wire_response(200, json.dumps({"data": [{"index": 0, "embedding": [0.25] * 768}]})))

    async def embed():
        provider = JinaEmbeddingProvider()
        try:
            return await provider.embed_documents([CHUNK])
        finally:
            await provider.close()

    assert asyncio.run(embed()) == [[0.25] * 768]
    assert connections == [(JINA_HOST, 443), (JINA_HOST, 443)] and not replies
    assert all(b"".join(written).count(secret.encode()) == 2 for secret in (KEY, CHUNK))
    assert_safe_logs(caplog)
    assert "Provider response provider=jina operation=embedding status=429" in caplog.text
    assert "Jina 429 Rate Limit" in caplog.text
    assert "Provider response provider=jina operation=embedding status=200" in caplog.text


def test_rejected_request_never_logs_override_or_opens_connection(diagnostics, caplog):
    from llm_providers import create_completion, get_provider_client
    from provider_privacy import ProviderRequestError, ProviderSelectionError

    _, connections, written = diagnostics

    async def reject():
        with pytest.raises(ProviderSelectionError):
            get_provider_client(OVERRIDE)
        client, _, model = get_provider_client("groq")
        with pytest.raises(ProviderRequestError):
            await create_completion(client, model=model, messages=MESSAGES, extra_query={"routing": OVERRIDE})

    asyncio.run(reject())
    assert connections == written == []
    assert_safe_logs(caplog)
    assert "Blocked outbound provider request by privacy policy." in caplog.text


def test_dependency_exception_parameters_are_removed_before_handlers(diagnostics, caplog):
    from io import StringIO

    dependency_logger = logging.getLogger("httpcore.synthetic.child")
    output = StringIO()
    handler = logging.StreamHandler(output)
    dependency_logger.addHandler(handler)
    try:
        try:
            raise RuntimeError(BODY)
        except RuntimeError:
            dependency_logger.error("provider diagnostic %s", KEY, exc_info=True, stack_info=True)
    finally:
        dependency_logger.removeHandler(handler)
        handler.close()

    assert output.getvalue() == "Provider dependency diagnostic details withheld.\n"
    assert_safe_logs(caplog)
    record = next(record for record in caplog.records if record.name == dependency_logger.name)
    assert record.args == () and record.exc_info is None and record.stack_info is None


def test_provider_request_does_not_invoke_raw_transport_trace(diagnostics, caplog):
    from provider_privacy import DESTINATIONS, provider_http_client

    replies, connections, _ = diagnostics
    replies.append(wire_response(200, json.dumps({"data": BODY})))
    traces = []

    async def trace(event, details):
        traces.append((event, details))

    async def send():
        async with provider_http_client("embedding", "jina", timeout=1.0) as client:
            request = client.build_request(
                "POST", DESTINATIONS["jina"].endpoint, json={"input": CHUNK}, extensions={"trace": trace}
            )
            return await client.send(request)

    assert asyncio.run(send()).json() == {"data": BODY}
    assert traces == [] and connections == [(JINA_HOST, 443)]
    assert_safe_logs(caplog)
