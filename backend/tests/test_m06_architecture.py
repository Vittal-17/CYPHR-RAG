"""Architecture and ASGI contracts recorded before the M-06 extraction."""

import ast
import hashlib
import json
import os
import subprocess
import sys
from collections import defaultdict
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app.core import lifecycle
from embeddings import EmbeddingError, JinaEmbeddingProvider
from main import create_app

BACKEND = Path(__file__).resolve().parents[1]

# Recorded at 105c853 using the local FastAPI runtime.
EXPECTED_ROUTES = {
    ("/api/auth/bearer-fallback", "POST", "issue_bearer_fallback"),
    ("/api/auth/github/callback", "GET", "github_callback"),
    ("/api/auth/github/login", "GET", "github_login"),
    ("/api/auth/google/callback", "GET", "google_callback"),
    ("/api/auth/google/login", "GET", "google_login"),
    ("/api/auth/oauth/exchange", "POST", "exchange_oauth_code"),
    ("/api/chats", "GET", "get_chats"),
    ("/api/chats/new", "POST", "create_new_chat"),
    ("/api/chats/{chat_id}", "DELETE", "delete_chat"),
    ("/api/chats/{chat_id}", "GET", "get_chat"),
    ("/api/chats/{chat_id}/title", "PATCH", "update_chat_title"),
    ("/api/csrf", "GET", "get_csrf"),
    ("/api/documents", "GET", "get_documents"),
    ("/api/documents/{doc_ref}", "DELETE", "delete_document"),
    ("/api/kbs", "GET", "list_knowledge_bases"),
    ("/api/kbs", "POST", "create_knowledge_base"),
    ("/api/kbs/{kb_id}", "DELETE", "delete_knowledge_base"),
    ("/api/kbs/{kb_id}", "GET", "get_knowledge_base"),
    ("/api/kbs/{kb_id}", "PATCH", "update_knowledge_base"),
    ("/api/llm/providers", "GET", "get_llm_providers"),
    ("/api/login", "POST", "login"),
    ("/api/logout", "POST", "logout"),
    ("/api/me", "GET", "get_me"),
    ("/api/register", "POST", "register"),
    ("/chat", "POST", "chat"),
    ("/health", "GET", "health_check"),
    ("/upload", "POST", "upload_document"),
}
BETA_ROUTES = {
    ("/api/auth/policy", "GET", "auth_policy"),
    ("/api/llm/freellm/usage", "GET", "get_freellm_usage"),
}
EXPECTED_OPENAPI_SHA256 = "9d7d0bd0bbb63fdaf80fff6664cbf1efcc30287cc165ab30d346fcc62e68bdd8"


def api_routes(routes):
    for route in routes:
        if isinstance(route, APIRoute):
            yield route
        elif (router := getattr(route, "original_router", None)) is not None:
            yield from api_routes(router.routes)


def test_route_inventory_schemas_and_middleware_match_baseline():
    app = create_app()
    routes = list(api_routes(app.routes))
    actual = {(route.path, method, route.name) for route in routes for method in route.methods}
    assert actual == EXPECTED_ROUTES | BETA_ROUTES
    assert sum(len(route.methods) for route in routes) == len(EXPECTED_ROUTES | BETA_ROUTES)
    contract = app.openapi()
    for path, method, name in BETA_ROUTES:
        operation = contract["paths"].pop(path)
        assert set(operation) == {method.lower()}
        assert operation[method.lower()]["operationId"].startswith(name + "_")
    chat = contract["paths"]["/chat"]["post"]
    [key] = chat.pop("parameters")
    assert key["in"] == "header" and key["name"] == "idempotency-key" and not key["required"]
    request = contract["components"]["schemas"]["ChatRequest"]
    version = request["properties"].pop("expected_version")
    assert "expected_version" not in request["required"]
    assert {"minimum": 0, "maximum": 2**53 - 1, "type": "integer"} in version["anyOf"]
    for path in ("/api/chats", "/api/documents"):
        params = contract["paths"][path]["get"]["parameters"]
        pages = {param["name"]: param for param in params if param["name"] in {"limit", "offset"}}
        assert pages.keys() == {"limit", "offset"}
        assert all(param["in"] == "query" and not param["required"] for param in pages.values())
        params[:] = [param for param in params if param["name"] not in pages]
    openapi = json.dumps(contract, sort_keys=True, separators=(",", ":"))
    assert hashlib.sha256(openapi.encode()).hexdigest() == EXPECTED_OPENAPI_SHA256
    assert [entry.cls.__name__ for entry in app.user_middleware] == [
        "CORSMiddleware", "SecurityHeadersMiddleware", "CSRFMiddleware", "InnerErrorHandlingMiddleware",
    ]


def test_imports_do_not_require_env_or_create_mongo_client():
    paths = [
        *BACKEND.glob("*.py"),
        *(BACKEND / "app").rglob("*.py"),
        *(BACKEND / "migrations").glob("*.py"),
    ]
    modules = [
        ".".join(path.relative_to(BACKEND).with_suffix("").parts)
        for path in paths if path.stem not in {"verify_security", "__init__"}
    ]
    script = """
import importlib
import sys
from unittest.mock import patch

with (
    patch("dotenv.load_dotenv", side_effect=AssertionError("dotenv loaded at import")),
    patch("motor.motor_asyncio.AsyncIOMotorClient", side_effect=AssertionError("client created at import")),
):
    for module in sys.argv[1:]:
        importlib.import_module(module)
    from main import app
    assert app.state.runtime is None
"""
    result = subprocess.run(
        [sys.executable, "-c", script, *modules],
        cwd=BACKEND, env={"PATH": os.defpath}, capture_output=True, text=True, timeout=15,
    )
    assert result.returncode == 0, result.stderr


def test_standalone_pdf_extraction_loads_dotenv_only_for_default_limit(tmp_path):
    dotenv_path = tmp_path / ".env"
    dotenv_path.write_text("MAX_PDF_PAGES=1\n")
    script = r"""
import io
import os
import sys
from unittest.mock import patch

from pypdf import PdfWriter
import pytest

with patch("dotenv.main.find_dotenv", return_value=sys.argv[1]):
    from services import extract_text_from_pdf

    writer = PdfWriter()
    for _ in range(2):
        writer.add_blank_page(width=72, height=72)
    pdf = io.BytesIO()
    writer.write(pdf)

    with pytest.raises(ValueError, match=r"^PDF contains no extractable text\.$"):
        extract_text_from_pdf(pdf.getvalue(), max_pages=2)
    assert "MAX_PDF_PAGES" not in os.environ

    with pytest.raises(ValueError, match=r"^PDF has too many pages\. Maximum is 1\.$"):
        extract_text_from_pdf(pdf.getvalue())
"""
    result = subprocess.run(
        [sys.executable, "-c", script, str(dotenv_path)],
        cwd=BACKEND, env={"PATH": os.defpath}, capture_output=True, text=True, timeout=15,
    )
    assert result.returncode == 0, result.stderr


def test_backend_dependencies_are_acyclic_and_flow_inward():
    paths = [*BACKEND.glob("*.py"), *(BACKEND / "app").rglob("*.py")]
    modules = {
        ".".join(path.relative_to(BACKEND).with_suffix("").parts): path
        for path in paths if path.stem not in {"verify_security", "__init__"}
    }
    graph = defaultdict(set)
    for module, path in modules.items():
        # Inspect local imports as well as module-level imports.
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import):
                imports = {name.name for name in node.names}
            elif isinstance(node, ast.ImportFrom) and node.module:
                imports = {node.module, *(f"{node.module}.{name.name}" for name in node.names)}
            else:
                continue
            graph[module].update(imports & modules.keys())

    for module, edges in list(graph.items()):
        assert "main" not in edges, (module, edges)
        if not module.startswith("app.api.") and module != "main":
            assert not any(edge.startswith("app.api.") for edge in edges), (module, edges)
        if module.startswith("app.domains."):
            assert not edges & {"app.core.context", "app.core.dependencies", "app.core.lifecycle", "services"}
        if module in {"auth", "config", "database", "embeddings", "llm_providers", "provider_privacy"}:
            assert not any(edge.startswith("app.") for edge in edges), (module, edges)

    checked = set()

    def visit(module, chain):
        assert module not in chain, (*chain, module)
        if module not in checked:
            for edge in graph[module]:
                visit(edge, (*chain, module))
            checked.add(module)

    for module in modules:
        visit(module, ())


@pytest.fixture
def startup_app(monkeypatch):
    monkeypatch.setenv("MONGODB_URI", "mongodb://127.0.0.1:27028/cyphr_m06_test")
    monkeypatch.setenv("JWT_SECRET_KEY", "synthetic-m06-regression-key-at-least-32-chars")
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("FRONTEND_URL", "http://localhost:5173")
    monkeypatch.setenv("WEB_CONCURRENCY", "1")
    monkeypatch.setattr("dotenv.load_dotenv", lambda: None)
    return create_app()


def test_lifespan_initializes_and_closes_owned_resources(startup_app):
    mongo = Mock(check_connection=AsyncMock(), ensure_indexes=AsyncMock())
    with (
        patch.object(lifecycle, "MongoStore", return_value=mongo),
        patch.object(lifecycle.EmbeddingClients, "close", new_callable=AsyncMock) as close_embeddings,
        patch.object(lifecycle.ProviderClients, "close_provider_clients", new_callable=AsyncMock) as close_llm,
    ):
        with TestClient(startup_app) as client:
            runtime = startup_app.state.runtime
            assert runtime.mongo is mongo
            assert client.get("/health").json() == {"status": "ok", "service": "CYPHR-RAG"}
        mongo.check_connection.assert_awaited_once()
        mongo.ensure_indexes.assert_awaited_once()
        close_embeddings.assert_awaited_once()
        close_llm.assert_awaited_once()
        mongo.close.assert_called_once()
    assert startup_app.state.runtime is None


def test_lifespan_closes_resources_on_failed_startup(startup_app):
    mongo = Mock(
        check_connection=AsyncMock(),
        ensure_indexes=AsyncMock(side_effect=RuntimeError("index verification failed")),
    )
    with patch.object(lifecycle, "MongoStore", return_value=mongo):
        with pytest.raises(RuntimeError, match="index verification failed"):
            with TestClient(startup_app):
                pytest.fail("The application accepted requests before verifying indexes")
    mongo.close.assert_called_once()
    assert startup_app.state.runtime is None


def test_application_owns_independent_limiter_and_runtime_state(startup_app):
    with patch.object(lifecycle, "MongoStore", side_effect=lambda _: Mock(
        check_connection=AsyncMock(), ensure_indexes=AsyncMock(),
    )):
        second = create_app()
        with TestClient(startup_app), TestClient(second):
            a, b = startup_app.state.runtime, second.state.runtime
            state, nonce = a.identity.create_oauth_state("google")
            assert not b.identity.consume_oauth_state("google", state, tx_nonce=nonce)
            assert a.identity.consume_oauth_state("google", state, tx_nonce=nonce)
            assert a.mongo is not b.mongo
            assert a.llm.client_cache is not b.llm.client_cache
            assert a.embeddings is not b.embeddings
            assert startup_app.state.limiter is not second.state.limiter


@pytest.mark.parametrize("bad_value", [True, False, float("nan"), float("inf"), float("-inf")])
def test_embedding_validation_rejects_bool_and_nonfinite_values(bad_value):
    provider = object.__new__(JinaEmbeddingProvider)
    provider.dimensions = 2
    provider.validate_embedding([0.0, 1.0])
    with pytest.raises(EmbeddingError):
        provider.validate_embedding([0.0, bad_value])
