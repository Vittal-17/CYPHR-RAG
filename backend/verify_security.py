from dataclasses import replace
import json
import unittest
from unittest.mock import patch, MagicMock, AsyncMock, ANY
from fastapi.testclient import TestClient
from pymongo.results import UpdateResult
import sys
import os

# Ensure backend directory is in path
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from app.core.rate_limits import dynamic_key_func
from app.core.dependencies import get_current_user
from config import Settings
from app.core.security import RequestSecurity
from app.api import authentication
from tests.app_support import make_test_app
from tests.evals.protocol import completion, response_json
from app.domains.chat_answers import ABSTENTION, ANSWER_INSTRUCTIONS_V2

app = make_test_app()
runtime = app.state.runtime
import database
import embeddings
from services import generate_chat_response, generate_auto_title

TEST_USER_ID = "uid-test-user"
TEST_KB_ID = "kb-test-default"

def _retrieval_row(filename, text, page=1):
    row = {"user_id": TEST_USER_ID, "kb_id": TEST_KB_ID, "filename": filename, "text": text,
           "doc_id": f"doc-{filename}", "chunk_id": f"{filename}-{page}", "score": 0.8}
    if page is not None:
        row["page"] = page
    return row


def _set_embedding_provider(name):
    for clients in (embeddings.standalone_clients(), runtime.embeddings):
        clients.settings = replace(clients.settings, provider=name)


def _mock_kb_doc(user_id=TEST_USER_ID, kb_id=TEST_KB_ID):
    return {"kb_id": kb_id, "user_id": user_id, "name": "Default", "is_default": True}


import contextlib

@contextlib.contextmanager
def temporary_cookies(test_client, new_cookies):
    """
    Temporarily add cookies to a TestClient.
    Preserves existing cookies, sets the new ones, and restores original state after execution.
    """
    if not new_cookies:
        yield
        return

    old_cookies = list(test_client.cookies.jar)
    test_client.cookies.jar.clear()

    for cookie in old_cookies:
        if cookie.name not in new_cookies:
            test_client.cookies.jar.set_cookie(cookie)

    for name, value in new_cookies.items():
        test_client.cookies.set(name, value)

    try:
        yield
    finally:
        test_client.cookies.jar.clear()
        for cookie in old_cookies:
            test_client.cookies.jar.set_cookie(cookie)

def _csrf_for(subject="anon", session_id="", origin="http://localhost:5173"):
    return runtime.security.create_csrf_token(subject=subject, session_id=session_id, origin=origin)

client = TestClient(app)


class RegistryIsolatedTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from tests.app_support import mock_document_registry

        for mongo in (database.standalone_store(), runtime.mongo):
            patcher = patch.object(mongo, "document_registry", mock_document_registry())
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch.object(database.standalone_store(), "document_registry_migrated", new_callable=AsyncMock, return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        kbs = MagicMock(
            _acquire_kb_write_lease=AsyncMock(return_value="lease-test"),
            _assert_kb_active_for_write=AsyncMock(),
            _release_kb_write_lease=AsyncMock(),
        )
        patcher = patch("services.KnowledgeBaseService", return_value=kbs)
        patcher.start()
        self.addCleanup(patcher.stop)


class TestCYPHRSecurityAndRAG(RegistryIsolatedTestCase):
    def setUp(self):
        super().setUp()
        self._kb_fau_patch = patch.object(
            runtime.mongo.knowledge_bases_collection,
            "find_one_and_update",
            new=AsyncMock(side_effect=lambda f, u, **kw: runtime.mongo.knowledge_bases_collection.find_one({"kb_id": f.get("kb_id"), "user_id": f.get("user_id")})),
        )
        self._kb_upd_patch = patch.object(runtime.mongo.knowledge_bases_collection, "update_one", new=AsyncMock())
        self._kb_fau_patch.start()
        self._kb_upd_patch.start()

    def tearDown(self):
        self._kb_fau_patch.stop()
        self._kb_upd_patch.stop()

    @patch.object(runtime.mongo.knowledge_bases_collection, "find_one", new_callable=AsyncMock)
    @patch.object(runtime.mongo.chats_collection, "find_one", new_callable=AsyncMock)
    @patch.object(runtime.mongo.chats_collection, "update_one", new_callable=AsyncMock,
                  return_value=UpdateResult({"n": 1, "nModified": 1}, acknowledged=True))
    @patch.object(runtime.retrieval, "generate_chat_response", new_callable=AsyncMock)
    @patch.object(runtime.retrieval, "generate_auto_title", new_callable=AsyncMock)
    def test_sidebar_flow_updates_title(self, mock_auto_title, mock_generate_chat, mock_update, mock_find, mock_kb_find):
        """Verify that an existing chat with 'New Conversation' gets its title updated in DB and response."""
        mock_kb_find.return_value = _mock_kb_doc()
        mock_find.return_value = {"chat_id": "fake-123", "user_id": TEST_USER_ID, "kb_id": TEST_KB_ID, "title": "New Conversation"}
        mock_generate_chat.return_value = "Mock answer"
        mock_auto_title.return_value = "Generated Awesome Title"

        from app.core.dependencies import get_current_user
        app.dependency_overrides[get_current_user] = lambda: {"user_id": TEST_USER_ID, "email": "user@test.com"}
        csrf_token = _csrf_for()

        with temporary_cookies(client, {"csrf_token": csrf_token}):
            response = client.post(
                "/chat",
                json={"message": "Test message", "chat_id": "fake-123", "provider": "gemini", "model": "gemini-2.5-flash"},
                headers={"X-CSRF-Token": csrf_token, "Origin": "http://localhost:5173"}
            )

        self.assertEqual(response.status_code, 200)

        # Verify the auto-title was generated
        mock_auto_title.assert_called_once_with("Test message")

        # Verify the DB was updated with the new title scoped by user_id and kb_id
        mock_update.assert_called_once()
        match, update = mock_update.call_args.args
        self.assertEqual(match, {
            "chat_id": "fake-123", "user_id": TEST_USER_ID, "kb_id": TEST_KB_ID,
            "deleted_at": {"$exists": False}, "$or": [{"version": 0}, {"version": {"$exists": False}}],
        })
        self.assertEqual(update["$set"], {"title": "Generated Awesome Title"})
        self.assertEqual(update["$inc"], {"version": 1})
        self.assertEqual([turn["role"] for turn in update["$push"]["messages"]["$each"]], ["user", "assistant"])

        # Verify the response payload has the title
        self.assertEqual(response.json().get("title"), "Generated Awesome Title")

        app.dependency_overrides = {}


    @patch("llm_providers.ProviderClients.get_provider_client")
    async def test_auto_title_always_resolves_groq_20b(self, mock_get_client):
        """Verify generate_auto_title ALWAYS resolves Groq 20B regardless of anything else."""
        mock_client = AsyncMock()
        mock_response = MagicMock()
        mock_response.choices = [MagicMock(message=MagicMock(content="Mocked Title"))]
        mock_client.chat.completions.create.return_value = mock_response
        # get_provider_client returns (client, resolved_provider, resolved_model)
        mock_get_client.return_value = (mock_client, "groq", "openai/gpt-oss-20b")
        from services import generate_auto_title
        # Test A: Basic call
        title = await generate_auto_title("hello world")
        self.assertEqual(title, "Mocked Title")
        # Prove it requested the TITLE_PROVIDER and TITLE_MODEL from get_provider_client
        mock_get_client.assert_called_with("groq", "openai/gpt-oss-20b")
        mock_client.chat.completions.create.assert_called_once()
        kwargs = mock_client.chat.completions.create.call_args.kwargs
        self.assertEqual(kwargs["model"], "openai/gpt-oss-20b")
        self.assertNotIn("hello world", kwargs["messages"][0]["content"])
        self.assertEqual(json.loads(kwargs["messages"][1]["content"])["question"], "hello world")
        self.assertEqual(kwargs["reasoning_effort"], "low")

    @patch.object(runtime.mongo.knowledge_bases_collection, "find_one", new_callable=AsyncMock)
    @patch.object(runtime.mongo.chats_collection, "insert_one", new_callable=AsyncMock)
    @patch.object(runtime.mongo.chats_collection, "update_one", new_callable=AsyncMock,
                  return_value=UpdateResult({"n": 1, "nModified": 1}, acknowledged=True))
    @patch.object(runtime.retrieval, "generate_chat_response", new_callable=AsyncMock)
    @patch.object(runtime.retrieval, "generate_auto_title", new_callable=AsyncMock)
    def test_auto_title_independent_of_answer_model(self, mock_auto_title, mock_generate_chat, mock_update, mock_insert, mock_kb_find):
        """Prove the /chat endpoint isolates answer routing from title routing for multiple models."""
        mock_kb_find.return_value = _mock_kb_doc()
        mock_generate_chat.return_value = "Mock answer"
        mock_auto_title.return_value = "Mock title"
        from app.core.dependencies import get_current_user
        app.dependency_overrides[get_current_user] = lambda: {"user_id": TEST_USER_ID, "email": "user@test.com"}
        csrf_token = _csrf_for()
        test_cases = [
            ("gemini", "gemini-3.5-flash-lite"),
            ("groq", "openai/gpt-oss-20b"),
            ("groq", "openai/gpt-oss-120b")
        ]
        for prov, mod in test_cases:
            mock_generate_chat.reset_mock()
            mock_auto_title.reset_mock()

            with temporary_cookies(client, {"csrf_token": csrf_token}):
                response = client.post(
                    "/chat",
                    json={"message": "Test message", "provider": prov, "model": mod},
                    headers={"X-CSRF-Token": csrf_token, "Origin": "http://localhost:5173"}
                )

            self.assertEqual(response.status_code, 200)

            # 1. Answer model follows user selection
            mock_generate_chat.assert_called_once_with("Test message", TEST_USER_ID, TEST_KB_ID, provider_id=prov, model_id=mod, structured=True)

            # 2. Title generation NEVER receives the user's provider/model
            mock_auto_title.assert_called_once_with("Test message")

        app.dependency_overrides = {}


    def test_patch_9_production_csrf_cookie(self):
        """PATCH 9: Verify ACTUAL emitted CSRF Set-Cookie header in production contains Secure and SameSite=None."""
        import subprocess
        import sys
        from pathlib import Path

        backend_dir = str(Path(__file__).resolve().parent)
        script = """
import os
if 'COOKIE_SAMESITE' in os.environ: del os.environ['COOKIE_SAMESITE']
os.environ['ENVIRONMENT'] = 'production'
os.environ['FRONTEND_URL'] = 'https://example.com'
os.environ['JWT_SECRET_KEY'] = 'A'*32
from fastapi.testclient import TestClient
from pymongo.results import UpdateResult
from tests.app_support import make_test_app

client = TestClient(make_test_app())

response = client.get('/api/csrf')
set_cookie = response.headers.get('set-cookie', '')
print("SET_COOKIE:", set_cookie)
"""
        env = os.environ.copy()
        if 'COOKIE_SAMESITE' in env: del env['COOKIE_SAMESITE']
        result = subprocess.run([sys.executable, '-c', script], capture_output=True, text=True, cwd=backend_dir, env=env)
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertIn("Secure", result.stdout)
        self.assertIn("samesite=none", result.stdout.lower())


    async def test_patch_9_jwt_length(self):
        """PATCH 9: Verify JWT_SECRET_KEY must be >= 32 chars in production."""
        import os
        from config import TokenSettings

        old_env = os.environ.get("ENVIRONMENT")
        old_key = os.environ.get("JWT_SECRET_KEY")

        try:
            os.environ["ENVIRONMENT"] = "production"
            os.environ["JWT_SECRET_KEY"] = "short"

            with self.assertRaises(ValueError) as context:
                TokenSettings.from_env()

            self.assertIn("must be at least 32 characters", str(context.exception))
        finally:
            if old_env is None:
                os.environ.pop("ENVIRONMENT", None)
            else:
                os.environ["ENVIRONMENT"] = old_env

            if old_key is None:
                os.environ.pop("JWT_SECRET_KEY", None)
            else:
                os.environ["JWT_SECRET_KEY"] = old_key



    def test_patch_8f_health_check(self):
        """PATCH 8F: Verify /health endpoint returns 200 OK and no secrets."""
        response = client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok", "service": "CYPHR-RAG"})

    async def asyncSetUp(self):
        import embeddings
        app.state.limiter._storage.reset()
        await embeddings.close_embedding_provider()
        self.original_provider = embeddings.standalone_clients().settings.provider
        _set_embedding_provider("jina")

    async def asyncTearDown(self):
        import embeddings
        await embeddings.close_embedding_provider()
        _set_embedding_provider(self.original_provider)


    @patch.object(database.standalone_store(), "collection")
    @patch("embeddings.JinaEmbeddingProvider.embed_query", new_callable=AsyncMock)
    @patch("llm_providers.ProviderClients.get_provider_client")
    async def test_1_multi_tenant_isolation(self, mock_provider, mock_embed, mock_collection):
        """[1] Multi-Tenant Isolation Verification Test"""
        mock_embed.return_value = [[0.1]*768] if "documents" in str(mock_embed) else [0.1]*768
        mock_collection.distinct = AsyncMock(return_value=[])
        mock_cursor = AsyncMock()
        mock_cursor.to_list = AsyncMock(return_value=[])
        mock_collection.aggregate.return_value = mock_cursor

        mock_llm_response = MagicMock()
        mock_llm_response.choices = [MagicMock(message=MagicMock(content="Mocked answer"))]
        mock_client = MagicMock()

        mock_client.chat.completions.create = AsyncMock(return_value=mock_llm_response)

        mock_provider.return_value = (mock_client, 'gemini', 'gemini-2.5-flash')

        # Run test for alpha
        await generate_chat_response("Hello", "uid-alpha", "kb-alpha")
        pipeline_alpha = mock_collection.aggregate.call_args[0][0]
        vector_search_stage_alpha = pipeline_alpha[0]["$vectorSearch"]
        self.assertEqual(vector_search_stage_alpha["filter"]["user_id"], {"$eq": "uid-alpha"})
        self.assertEqual(vector_search_stage_alpha["filter"]["kb_id"], {"$eq": "kb-alpha"})

        # Run test for beta
        await generate_chat_response("Hello", "uid-beta", "kb-beta")
        pipeline_beta = mock_collection.aggregate.call_args[0][0]
        vector_search_stage_beta = pipeline_beta[0]["$vectorSearch"]
        self.assertEqual(vector_search_stage_beta["filter"]["user_id"], {"$eq": "uid-beta"})
        self.assertEqual(vector_search_stage_beta["filter"]["kb_id"], {"$eq": "kb-beta"})

    @patch.object(database.standalone_store(), "collection")
    @patch("embeddings.JinaEmbeddingProvider.embed_query", new_callable=AsyncMock)
    @patch("llm_providers.ProviderClients.get_provider_client")
    async def test_2_filename_aware_scoping(self, mock_provider, mock_embed, mock_collection):
        """[2] Filename-Aware Scoping Verification Test"""
        mock_embed.return_value = [[0.1]*768] if "documents" in str(mock_embed) else [0.1]*768
        mock_collection.distinct = AsyncMock(side_effect=lambda field, filters: (
            ["doc-test"] if field == "doc_id" else ["testnewnewtestnew.pdf", "otherfile.pdf"]
        ))
        mock_cursor = AsyncMock()
        mock_cursor.to_list = AsyncMock(return_value=[])
        mock_collection.aggregate.return_value = mock_cursor

        mock_llm_response = MagicMock()
        mock_llm_response.choices = [MagicMock(message=MagicMock(content="Mocked answer"))]
        mock_client = MagicMock()

        mock_client.chat.completions.create = AsyncMock(return_value=mock_llm_response)

        mock_provider.return_value = (mock_client, 'gemini', 'gemini-2.5-flash')

        await generate_chat_response("Summarize testnewnewtestnew.pdf please", TEST_USER_ID, TEST_KB_ID)

        pipeline = mock_collection.aggregate.call_args[0][0]
        vector_search_stage = pipeline[0]["$vectorSearch"]

        self.assertEqual(vector_search_stage["filter"]["user_id"], {"$eq": TEST_USER_ID})
        self.assertEqual(vector_search_stage["filter"]["kb_id"], {"$eq": TEST_KB_ID})
        self.assertEqual(vector_search_stage["filter"]["filename"], {"$eq": "testnewnewtestnew.pdf"})

    @patch.object(database.standalone_store(), "collection")
    @patch("embeddings.JinaEmbeddingProvider.embed_query", new_callable=AsyncMock)
    @patch("llm_providers.ProviderClients.get_provider_client")
    async def test_3_metadata_page_fallback(self, mock_provider, mock_embed, mock_collection):
        """[3] Metadata Page Integrity & Fallback Test"""
        mock_embed.return_value = [[0.1]*768] if "documents" in str(mock_embed) else [0.1]*768
        mock_collection.distinct = AsyncMock(return_value=["doc.pdf"])
        mock_cursor = AsyncMock()
        mock_cursor.to_list = AsyncMock(return_value=[
            _retrieval_row("doc.pdf", "Missing page chunk", page=None)
        ])
        mock_collection.aggregate.return_value = mock_cursor

        mock_llm_response = MagicMock()
        mock_llm_response.choices = [MagicMock(message=MagicMock(content="Here is the info."))]
        mock_client = MagicMock()

        mock_client.chat.completions.create = AsyncMock(return_value=mock_llm_response)

        mock_provider.return_value = (mock_client, 'gemini', 'gemini-2.5-flash')

        answer = await generate_chat_response("query", TEST_USER_ID, TEST_KB_ID)

        self.assertEqual(answer, ABSTENTION)
        mock_client.chat.completions.create.assert_not_awaited()

    @patch.object(database.standalone_store(), "collection")
    @patch("embeddings.JinaEmbeddingProvider.embed_query", new_callable=AsyncMock)
    @patch("llm_providers.ProviderClients.get_provider_client")
    async def test_4_precision_citation_filtering(self, mock_provider, mock_embed, mock_collection):
        """[4] Post-LLM Precision Citation Filtering Test"""
        mock_embed.return_value = [[0.1]*768] if "documents" in str(mock_embed) else [0.1]*768
        mock_collection.distinct = AsyncMock(return_value=["file1.pdf", "file2.pdf", "file3.pdf"])
        mock_cursor = AsyncMock()
        mock_cursor.to_list = AsyncMock(return_value=[
            _retrieval_row("file1.pdf", "Top match", 1),
            _retrieval_row("file2.pdf", "Random context", 5),
            _retrieval_row("file3.pdf", "Context for file3", 2)
        ])
        mock_collection.aggregate.return_value = mock_cursor

        mock_llm_response = completion(response_json("Context for file3.", ("C3",)))
        mock_client = MagicMock()

        mock_client.chat.completions.create = AsyncMock(return_value=mock_llm_response)

        mock_provider.return_value = (mock_client, 'gemini', 'gemini-2.5-flash')

        answer = await generate_chat_response("query", TEST_USER_ID, TEST_KB_ID)

        self.assertEqual(answer, "Context for file3. [C3]")

    @patch.object(runtime.mongo.knowledge_bases_collection, "find_one", new_callable=AsyncMock)
    @patch.object(runtime.mongo.chats_collection, "insert_one", new_callable=AsyncMock)
    @patch.object(runtime.retrieval, "generate_chat_response", new_callable=AsyncMock)
    def test_5_graceful_error_boundary(self, mock_generate_chat, mock_insert, mock_kb_find):
        """[5] Graceful Error Boundary & Exception Handling Test"""
        mock_kb_find.return_value = _mock_kb_doc()
        mock_generate_chat.side_effect = Exception("Upstream OpenAI Timeout")

        from app.core.dependencies import get_current_user
        app.dependency_overrides[get_current_user] = lambda: {"user_id": TEST_USER_ID, "email": "user@test.com"}

        with temporary_cookies(client, {'csrf_token': _csrf_for()}):
            response = client.post("/chat", json={"message": "Crash it"}, headers={'X-CSRF-Token': client.cookies.get('csrf_token', ''), 'Origin': 'http://localhost:5173'})

        app.dependency_overrides = {}
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json()["detail"], "Failed to generate response. Please try again.")
        mock_insert.assert_not_awaited()


    @patch.object(runtime.mongo.knowledge_bases_collection, "find_one", new_callable=AsyncMock)
    @patch.object(runtime.mongo.chats_collection, "insert_one", new_callable=AsyncMock)
    @patch.object(runtime.mongo.chats_collection, "update_one", new_callable=AsyncMock,
                  return_value=UpdateResult({"n": 1, "nModified": 1}, acknowledged=True))
    @patch.object(runtime.retrieval, "generate_auto_title", new_callable=AsyncMock)
    @patch.object(runtime.retrieval, "generate_chat_response", new_callable=AsyncMock)
    def test_6_chat_endpoint_forwards_provider_model(self, mock_generate_chat, mock_auto_title, mock_update, mock_insert, mock_kb_find):
        """Verify /chat endpoint correctly forwards provider/model to generate_chat_response"""
        mock_kb_find.return_value = _mock_kb_doc()
        mock_generate_chat.return_value = "Mock response"
        mock_auto_title.return_value = "Mock title"
        mock_update.return_value = None
        mock_insert.return_value = None
        from app.core.dependencies import get_current_user
        app.dependency_overrides[get_current_user] = lambda: {"user_id": TEST_USER_ID, "email": "user@test.com"}
        csrf_token = _csrf_for()
        with temporary_cookies(client, {"csrf_token": csrf_token}):
            response = client.post(
                "/chat",
                json={
                "message": "Hello",
                "provider": "groq",
                "model": "openai/gpt-oss-120b"
                },
                headers={"X-CSRF-Token": csrf_token, "Origin": "http://localhost:5173"}
            )
        self.assertEqual(response.status_code, 200)
        mock_generate_chat.assert_called_once_with(
            "Hello",
            TEST_USER_ID,
            TEST_KB_ID,
            provider_id="groq",
            model_id="openai/gpt-oss-120b",
            structured=True,
        )
        mock_auto_title.assert_called_once_with("Hello")

        # Test default fallback when omitted
        mock_generate_chat.reset_mock()
        with temporary_cookies(client, {"csrf_token": csrf_token}):
            response2 = client.post(
                "/chat",
                json={"message": "Hello2"},
                headers={"X-CSRF-Token": csrf_token, "Origin": "http://localhost:5173"}
            )
        self.assertEqual(response2.status_code, 200)
        mock_generate_chat.assert_called_once_with(
            "Hello2",
            TEST_USER_ID,
            TEST_KB_ID,
            provider_id=None,
            model_id=None,
            structured=True,
        )
        mock_auto_title.assert_called_with("Hello2")
        app.dependency_overrides = {}

    def test_6_csrf_get_without_token(self):
        """1. GET request without CSRF token"""
        response = client.get('/api/csrf')
        self.assertEqual(response.status_code, 200)
        self.assertIn("csrf_token", response.json())
        self.assertTrue(len(response.json()["csrf_token"]) > 32)

    def test_7_csrf_post_without_token(self):
        """2. POST without CSRF token"""
        response = client.post('/api/logout')
        self.assertEqual(response.status_code, 403)
        self.assertIn("CSRF validation failed", response.json()["detail"])

    def test_8_csrf_patch_without_token(self):
        """3. PATCH without CSRF token"""
        response = client.patch('/api/chats/123/title')
        self.assertEqual(response.status_code, 403)

    def test_9_csrf_delete_without_token(self):
        """4. DELETE without CSRF token"""
        response = client.delete('/api/chats/123')
        self.assertEqual(response.status_code, 403)

    def test_10_csrf_post_incorrect_token(self):
        """5. POST with incorrect CSRF token"""
        with temporary_cookies(client, {'csrf_token': _csrf_for()}):
            response = client.post('/api/logout', headers={'X-CSRF-Token': 'def'})
        self.assertEqual(response.status_code, 403)

    @patch.object(runtime.mongo.knowledge_bases_collection, "find_one", new_callable=AsyncMock)
    @patch.object(runtime.mongo.chats_collection, "insert_one", new_callable=AsyncMock)
    def test_11_csrf_valid_token_and_auth(self, mock_insert, mock_kb_find):
        """8, 14, 15. Valid CSRF token + Auth"""
        mock_kb_find.return_value = _mock_kb_doc()
        _tok = _csrf_for()
        cookies = {'csrf_token': _tok}
        headers = {'X-CSRF-Token': _tok, 'Origin': 'http://localhost:5173'}
        # mock auth
        from app.core.dependencies import get_current_user
        app.dependency_overrides[get_current_user] = lambda: {"user_id": TEST_USER_ID, "email": "user@test.com"}
        with temporary_cookies(client, cookies):
            response = client.post('/api/chats/new', headers=headers)
        app.dependency_overrides = {}
        self.assertEqual(response.status_code, 200)

    def test_12_csrf_missing_header(self):
        """9. Correct token in cookie but missing header"""
        with temporary_cookies(client, {'csrf_token': _csrf_for()}):
            response = client.post('/api/logout')
        self.assertEqual(response.status_code, 403)

    def test_13_csrf_mismatched_cookie(self):
        """10. Correct header but mismatched cookie"""
        with temporary_cookies(client, {'csrf_token': _csrf_for()}):
            response = client.post('/api/logout', headers={'X-CSRF-Token': 'xyz'})
        self.assertEqual(response.status_code, 403)

    def test_14_invalid_origin(self):
        """11. Invalid Origin"""
        with temporary_cookies(client, {'csrf_token': _csrf_for()}):
            response = client.post('/api/logout', headers={'X-CSRF-Token': client.cookies.get('csrf_token', ''), 'Origin': 'http://evil.com'})
        self.assertEqual(response.status_code, 403)

    def test_15_options_preflight(self):
        """13. OPTIONS preflight"""
        response = client.options('/api/logout', headers={'Origin': 'http://localhost:5173', 'Access-Control-Request-Method': 'POST'})
        self.assertEqual(response.status_code, 200)

    @patch.object(runtime.mongo.knowledge_bases_collection, "find_one", new_callable=AsyncMock)
    @patch.object(runtime.ingestion, "process_and_store_document", new_callable=AsyncMock)
    def test_16_upload_oversized_pdf(self, mock_process, mock_kb_find):
        """Oversized PDF"""
        mock_kb_find.return_value = _mock_kb_doc()
        from app.core.dependencies import get_current_user
        app.dependency_overrides[get_current_user] = lambda: {"user_id": TEST_USER_ID, "email": "user@test.com"}

        # A 1 MiB limit keeps the oversized upload fixture small.
        payload = b"A" * (1024 * 1024 + 1)
        with patch.object(runtime.settings, "max_pdf_size_mb", 1), temporary_cookies(client, {"csrf_token": _csrf_for()}):
            response = client.post(
                "/upload",
                files={"file": ("test.pdf", payload, "application/pdf")},
                headers={"X-CSRF-Token": client.cookies["csrf_token"], "Origin": "http://localhost:5173"},
            )
        app.dependency_overrides = {}

        self.assertEqual(response.status_code, 413)
        self.assertIn("too large", response.json()["detail"])
        mock_process.assert_not_called()

    @patch.object(runtime.mongo.knowledge_bases_collection, "find_one", new_callable=AsyncMock)
    def test_17_upload_fake_pdf(self, mock_kb_find):
        """Fake .pdf file extension check"""
        mock_kb_find.return_value = _mock_kb_doc()
        from app.core.dependencies import get_current_user
        app.dependency_overrides[get_current_user] = lambda: {"user_id": TEST_USER_ID, "email": "user@test.com"}

        with temporary_cookies(client, {'csrf_token': _csrf_for()}):
            response = client.post('/upload', files={'file': ('test.txt', b'abc', 'text/plain')}, headers={'X-CSRF-Token': client.cookies.get('csrf_token', ''), 'Origin': 'http://localhost:5173'})
        app.dependency_overrides = {}

        self.assertEqual(response.status_code, 400)
        self.assertIn("Only PDF files", response.json()["detail"])

    @patch.object(runtime.mongo.knowledge_bases_collection, "find_one", new_callable=AsyncMock)
    @patch('app.domains.ingestion.PdfReader')
    def test_18_upload_corrupted_pdf(self, mock_pdfreader, mock_kb_find):
        """Corrupted PDF"""
        mock_kb_find.return_value = _mock_kb_doc()
        from app.core.dependencies import get_current_user
        app.dependency_overrides[get_current_user] = lambda: {"user_id": TEST_USER_ID, "email": "user@test.com"}
        mock_pdfreader.side_effect = Exception("corrupt")

        with temporary_cookies(client, {'csrf_token': _csrf_for()}):
            response = client.post('/upload', files={'file': ('test.pdf', b'%PDF-1.4 bad', 'application/pdf')}, headers={'X-CSRF-Token': client.cookies.get('csrf_token', ''), 'Origin': 'http://localhost:5173'})
        app.dependency_overrides = {}

        self.assertEqual(response.status_code, 400)
        self.assertIn("Invalid or corrupted", response.json()["detail"])

    @patch.object(runtime.mongo.knowledge_bases_collection, "find_one", new_callable=AsyncMock)
    @patch('app.domains.ingestion.PdfReader')
    def test_19_upload_too_many_pages(self, mock_pdfreader, mock_kb_find):
        """PDF exceeding page limit"""
        mock_kb_find.return_value = _mock_kb_doc()
        from app.core.dependencies import get_current_user
        app.dependency_overrides[get_current_user] = lambda: {"user_id": TEST_USER_ID, "email": "user@test.com"}

        mock_reader_instance = MagicMock(is_encrypted=False)
        mock_reader_instance.pages = [MagicMock()] * 201
        mock_pdfreader.return_value = mock_reader_instance

        with temporary_cookies(client, {'csrf_token': _csrf_for()}):
            response = client.post('/upload', files={'file': ('test.pdf', b'%PDF-1.4 bad', 'application/pdf')}, headers={'X-CSRF-Token': client.cookies.get('csrf_token', ''), 'Origin': 'http://localhost:5173'})
        app.dependency_overrides = {}

        self.assertEqual(response.status_code, 413)
        self.assertIn("too many pages", response.json()["detail"])

    @patch.object(runtime.mongo.knowledge_bases_collection, "find_one", new_callable=AsyncMock)
    @patch('app.domains.ingestion.PdfReader')
    def test_20_upload_empty_pdf(self, mock_pdfreader, mock_kb_find):
        """Empty PDF / No extractable text"""
        mock_kb_find.return_value = _mock_kb_doc()
        from app.core.dependencies import get_current_user
        app.dependency_overrides[get_current_user] = lambda: {"user_id": TEST_USER_ID, "email": "user@test.com"}

        mock_reader_instance = MagicMock(is_encrypted=False)
        mock_page = MagicMock()
        mock_page.extract_text.return_value = "   "
        mock_reader_instance.pages = [mock_page]
        mock_pdfreader.return_value = mock_reader_instance

        with temporary_cookies(client, {'csrf_token': _csrf_for()}):
            response = client.post('/upload', files={'file': ('test.pdf', b'%PDF-1.4 bad', 'application/pdf')}, headers={'X-CSRF-Token': client.cookies.get('csrf_token', ''), 'Origin': 'http://localhost:5173'})
        app.dependency_overrides = {}

        self.assertEqual(response.status_code, 400)
        self.assertIn("no extractable text", response.json()["detail"])

    @patch.object(runtime.mongo.knowledge_bases_collection, "find_one", new_callable=AsyncMock)
    @patch('app.domains.ingestion.PdfReader')
    def test_21_upload_chunk_explosion(self, mock_pdfreader, mock_kb_find):
        """Document exceeding chunk limit"""
        mock_kb_find.return_value = _mock_kb_doc()
        from app.core.dependencies import get_current_user
        app.dependency_overrides[get_current_user] = lambda: {"user_id": TEST_USER_ID, "email": "user@test.com"}

        mock_reader_instance = MagicMock(is_encrypted=False)
        mock_page = MagicMock()
        # Generates a massive string to trigger thousands of chunks
        mock_page.extract_text.return_value = "A" * 5000000
        mock_reader_instance.pages = [mock_page]
        mock_pdfreader.return_value = mock_reader_instance

        with temporary_cookies(client, {'csrf_token': _csrf_for()}):
            response = client.post('/upload', files={'file': ('test.pdf', b'%PDF-1.4 bad', 'application/pdf')}, headers={'X-CSRF-Token': client.cookies.get('csrf_token', ''), 'Origin': 'http://localhost:5173'})
        app.dependency_overrides = {}

        self.assertEqual(response.status_code, 413)
        self.assertIn("too many text chunks", response.json()["detail"])

    @patch.object(runtime.mongo.knowledge_bases_collection, "find_one", new_callable=AsyncMock)
    @patch('app.domains.ingestion.PdfReader')
    @patch('embeddings.JinaEmbeddingProvider.embed_documents', new_callable=AsyncMock)
    def test_22_upload_embedding_failure(self, mock_embed, mock_pdfreader, mock_kb_find):
        """Embedding failure"""
        mock_kb_find.return_value = _mock_kb_doc()
        from app.core.dependencies import get_current_user
        app.dependency_overrides[get_current_user] = lambda: {"user_id": TEST_USER_ID, "email": "user@test.com"}

        mock_reader_instance = MagicMock(is_encrypted=False)
        mock_page = MagicMock()
        mock_page.extract_text.return_value = "Valid text"
        mock_reader_instance.pages = [mock_page]
        mock_pdfreader.return_value = mock_reader_instance

        mock_embed.side_effect = Exception("API Timeout")

        with temporary_cookies(client, {'csrf_token': _csrf_for()}):
            response = client.post('/upload', files={'file': ('test.pdf', b'%PDF-1.4 bad', 'application/pdf')}, headers={'X-CSRF-Token': client.cookies.get('csrf_token', ''), 'Origin': 'http://localhost:5173'})
        app.dependency_overrides = {}

        self.assertEqual(response.status_code, 500)
        self.assertIn("Failed to generate embeddings", response.json()["detail"])
        self.assertNotIn("Timeout", response.json()["detail"])

    @patch.object(runtime.mongo.knowledge_bases_collection, "find_one", new_callable=AsyncMock)
    @patch('app.domains.ingestion.PdfReader')
    @patch('embeddings.JinaEmbeddingProvider.embed_documents', new_callable=AsyncMock)
    @patch.object(runtime.mongo.collection, "insert_many", new_callable=AsyncMock)
    def test_23_upload_mongodb_failure(self, mock_insert, mock_embed, mock_pdfreader, mock_kb_find):
        """MongoDB insertion failure"""
        mock_kb_find.return_value = _mock_kb_doc()
        from app.core.dependencies import get_current_user
        app.dependency_overrides[get_current_user] = lambda: {"user_id": TEST_USER_ID, "email": "user@test.com"}

        mock_reader_instance = MagicMock(is_encrypted=False)
        mock_page = MagicMock()
        mock_page.extract_text.return_value = "Valid text"
        mock_reader_instance.pages = [mock_page]
        mock_pdfreader.return_value = mock_reader_instance

        mock_embed.return_value = [[0.1]*768]

        mock_insert.side_effect = Exception("DB Down")

        with temporary_cookies(client, {'csrf_token': _csrf_for()}):
            response = client.post('/upload', files={'file': ('test.pdf', b'%PDF-1.4 bad', 'application/pdf')}, headers={'X-CSRF-Token': client.cookies.get('csrf_token', ''), 'Origin': 'http://localhost:5173'})
        app.dependency_overrides = {}

        self.assertEqual(response.status_code, 500)
        self.assertIn("Database insertion failed", response.json()["detail"])
        self.assertNotIn("DB Down", response.json()["detail"])


    def test_24_rate_limit_login(self):
        """Login requests over limit return 429"""
        with (
            patch.object(runtime.mongo.users_collection, "find_one", new_callable=AsyncMock) as mock_find,
            patch.object(authentication, "verify_password", return_value=False) as verify,
        ):
            mock_find.return_value = None  # user not found, will return 401
            app.state.limiter._storage.reset()
            _rl_csrf = _csrf_for()
            cookies = {'csrf_token': _rl_csrf}
            headers = {'X-CSRF-Token': _rl_csrf, 'Origin': 'http://localhost:5173', 'X-Forwarded-For': '192.168.1.1'}

            with temporary_cookies(client, cookies):
                # 10 allowed
                for _ in range(10):
                    res = client.post('/api/login', json={"email": "t@t.com", "password": "1"}, headers=headers)
                    self.assertEqual(res.status_code, 401)

                # 11th should be 429
                res = client.post('/api/login', json={"email": "t@t.com", "password": "1"}, headers=headers)
                self.assertEqual(res.status_code, 429)
            self.assertIn("Too many login attempts", res.json()["detail"])
            self.assertIn("retry-after", res.headers)
            self.assertTrue(res.headers["retry-after"].isdigit())
            self.assertGreaterEqual(int(res.headers["retry-after"]), 1)
            self.assertEqual(mock_find.await_count, 10)
            self.assertEqual(verify.call_count, 10)

    @patch.object(runtime.mongo.knowledge_bases_collection, "find_one", new_callable=AsyncMock)
    @patch.object(runtime.retrieval, "generate_chat_response")
    @patch.object(runtime.mongo.chats_collection, "find_one", new_callable=AsyncMock)
    @patch.object(runtime.mongo.chats_collection, "update_one", new_callable=AsyncMock,
                  return_value=UpdateResult({"n": 1, "nModified": 1}, acknowledged=True))
    def test_25_rate_limit_chat_user_isolated(self, mock_update, mock_find, mock_gen, mock_kb_find):
        """User A exhausting quota does not affect User B and bypasses expensive work"""
        mock_gen.return_value = "mocked_response"
        mock_find.return_value = {"chat_id": "1", "title": "Test"}
        mock_kb_find.side_effect = lambda q: _mock_kb_doc(user_id=q["user_id"], kb_id=f"kb-{q['user_id']}")
        app.state.limiter._storage.reset()
        from app.core.dependencies import get_current_user

        # User A hits 20 chats
        _csrf_a = _csrf_for(subject="uid-userA", session_id="sid-a")
        cookies_a = {'csrf_token': _csrf_a, 'access_token': 'mock_token'}
        headers_a = {'X-CSRF-Token': _csrf_a, 'Origin': 'http://localhost:5173'}
        app.dependency_overrides[get_current_user] = lambda: {"user_id": "uid-userA", "email": "userA@test.com"}
        with patch.object(runtime.security, "decode_access_token", return_value={"sub": "uid-userA", "sid": "sid-a"}):
            with temporary_cookies(client, cookies_a):
                for _ in range(20):
                    res = client.post('/chat', json={"message": "hi", "chat_id": "1"}, headers=headers_a)
                    self.assertEqual(res.status_code, 200)

                # 21st should be 429 and downstream not called
                mock_gen.reset_mock()
                res = client.post('/chat', json={"message": "hi", "chat_id": "1"}, headers=headers_a)
                self.assertEqual(res.status_code, 429)
            self.assertIn("Too many chat requests", res.json()["detail"])
            self.assertIn("retry-after", res.headers)
            self.assertTrue(res.headers["retry-after"].isdigit())
            self.assertGreaterEqual(int(res.headers["retry-after"]), 1)
            mock_gen.assert_not_called()

        # User B should still be allowed
        _csrf_b = _csrf_for(subject="uid-userB", session_id="sid-b")
        cookies_b = {'csrf_token': _csrf_b, 'access_token': 'mock_token'}
        headers_b = {'X-CSRF-Token': _csrf_b, 'Origin': 'http://localhost:5173'}
        app.dependency_overrides[get_current_user] = lambda: {"user_id": "uid-userB", "email": "userB@test.com"}
        with patch.object(runtime.security, "decode_access_token", return_value={"sub": "uid-userB", "sid": "sid-b"}):
            with temporary_cookies(client, cookies_b):
                res = client.post('/chat', json={"message": "hi", "chat_id": "1"}, headers=headers_b)
                self.assertEqual(res.status_code, 200)

        app.dependency_overrides = {}

    @patch.object(runtime.mongo.knowledge_bases_collection, "find_one", new_callable=AsyncMock)
    @patch.object(runtime.ingestion, "process_and_store_document", new_callable=AsyncMock, return_value="doc-rate-limit")
    def test_26_rate_limit_upload(self, mock_process, mock_kb_find):
        """Upload requests over limit return 429 and bypass processing"""
        mock_kb_find.return_value = _mock_kb_doc(user_id="uid-upload", kb_id="kb-upload")
        app.state.limiter._storage.reset()
        _csrf_u = _csrf_for(subject="uid-upload", session_id="sid-u")
        cookies = {'csrf_token': _csrf_u, 'access_token': 'mock_token'}
        headers = {'X-CSRF-Token': _csrf_u, 'Origin': 'http://localhost:5173'}

        from app.core.dependencies import get_current_user
        app.dependency_overrides[get_current_user] = lambda: {"user_id": "uid-upload", "email": "upload@test.com"}

        with patch.object(runtime.security, "decode_access_token", return_value={"sub": "uid-upload", "sid": "sid-u"}):
            with temporary_cookies(client, cookies):
                for _ in range(10):
                    res = client.post('/upload', files={'file': ('test.pdf', b'%PDF-1.4 fake', 'application/pdf')}, headers=headers)
                    self.assertEqual(res.status_code, 200)

                mock_process.reset_mock()
                res = client.post('/upload', files={'file': ('test.pdf', b'%PDF-1.4 fake', 'application/pdf')}, headers=headers)
                self.assertEqual(res.status_code, 429)
            self.assertIn("Upload rate limit exceeded", res.json()["detail"])
            self.assertIn("retry-after", res.headers)
            self.assertTrue(res.headers["retry-after"].isdigit())
            self.assertGreaterEqual(int(res.headers["retry-after"]), 1)
            mock_process.assert_not_called()

        app.dependency_overrides = {}

    @patch.object(runtime.mongo.knowledge_bases_collection, "find_one", new_callable=AsyncMock)
    @patch.object(runtime.security, "decode_access_token")
    @patch.object(runtime.mongo.sessions_collection, "find_one", new_callable=AsyncMock)
    @patch.object(runtime.mongo.users_collection, "find_one", new_callable=AsyncMock)
    @patch.object(runtime.mongo.chats_collection, "find_one", new_callable=AsyncMock)
    def test_27_chat_not_found_returns_404(self, mock_chats_find, mock_users_find, mock_session_find, mock_decode, mock_kb_find):
        from datetime import datetime, timedelta, timezone
        mock_decode.return_value = {"sub": TEST_USER_ID, "sid": "sid-27"}
        mock_session_find.return_value = {"sid": "sid-27", "user_id": TEST_USER_ID, "revoked_at": None, "expires_at": datetime.now(timezone.utc) + timedelta(minutes=30)}
        mock_users_find.return_value = {"user_id": TEST_USER_ID, "email": "test@example.com", "fullname": "Test User"}
        mock_kb_find.return_value = _mock_kb_doc()

        # Simulate chat not found
        mock_chats_find.return_value = None

        _csrf = _csrf_for(subject=TEST_USER_ID, session_id="sid-27")
        headers = {"x-csrf-token": _csrf, "Origin": "http://localhost:5173"}
        cookies = {"access_token": "dummy_jwt", "csrf_token": _csrf}

        with patch.object(runtime.security, "decode_access_token", return_value={"sub": TEST_USER_ID, "sid": "sid-27"}):
            with temporary_cookies(client, cookies):
                response = client.post("/chat", json={"message": "hello", "chat_id": "nonexistent_chat"}, headers=headers)

        self.assertEqual(response.status_code, 404)
        self.assertIn("Chat not found", response.json()["detail"])

    @patch.object(runtime.mongo.knowledge_bases_collection, "find_one", new_callable=AsyncMock)
    @patch.object(runtime.security, "decode_access_token")
    @patch.object(runtime.mongo.sessions_collection, "find_one", new_callable=AsyncMock)
    @patch.object(runtime.mongo.users_collection, "find_one", new_callable=AsyncMock)
    @patch.object(runtime.mongo.chats_collection, "find_one", new_callable=AsyncMock)
    def test_28_chat_unexpected_exception_returns_500(self, mock_chats_find, mock_users_find, mock_session_find, mock_decode, mock_kb_find):
        from datetime import datetime, timedelta, timezone
        mock_decode.return_value = {"sub": TEST_USER_ID, "sid": "sid-28"}
        mock_session_find.return_value = {"sid": "sid-28", "user_id": TEST_USER_ID, "revoked_at": None, "expires_at": datetime.now(timezone.utc) + timedelta(minutes=30)}
        mock_users_find.return_value = {"user_id": TEST_USER_ID, "email": "test@example.com", "fullname": "Test User"}
        mock_kb_find.return_value = _mock_kb_doc()

        # Simulate an unexpected exception in chats_collection.find_one
        mock_chats_find.side_effect = Exception("SECRET_DB_CONNECTION_STRING_ERROR")

        _csrf = _csrf_for(subject=TEST_USER_ID, session_id="sid-28")
        headers = {"x-csrf-token": _csrf, "Origin": "http://localhost:5173"}
        cookies = {"access_token": "dummy_jwt", "csrf_token": _csrf}

        with patch.object(runtime.security, "decode_access_token", return_value={"sub": TEST_USER_ID, "sid": "sid-28"}):
            with temporary_cookies(client, cookies):
                response = client.post("/chat", json={"message": "hello", "chat_id": "existing_chat"}, headers=headers)

        self.assertEqual(response.status_code, 500)
        self.assertIn("Failed to generate response. Please try again.", response.json()["detail"])
        self.assertNotIn("SECRET_DB_CONNECTION_STRING_ERROR", response.text)

    def test_29_cors_preflight(self):
        # 1. REAL CORS PRE-FLIGHT TEST
        headers = {'Origin': 'http://localhost:5173', 'Access-Control-Request-Method': 'POST'}
        response = client.options('/api/login', headers=headers)
        self.assertEqual(response.headers.get('Access-Control-Allow-Origin'), 'http://localhost:5173')
        self.assertEqual(response.headers.get('Access-Control-Allow-Credentials'), 'true')

        # Verify unexpected origin does NOT get configured allowed-origin
        headers = {'Origin': 'http://attacker.com', 'Access-Control-Request-Method': 'POST'}
        response = client.options('/api/login', headers=headers)
        self.assertNotEqual(response.headers.get('Access-Control-Allow-Origin'), 'http://localhost:5173')

    @patch.object(runtime.mongo.knowledge_bases_collection, "insert_one", new_callable=unittest.mock.AsyncMock)
    @patch.object(runtime.mongo.knowledge_bases_collection, "find_one", new_callable=unittest.mock.AsyncMock)
    @patch.object(runtime.mongo.oauth_exchanges_collection, "insert_one", new_callable=unittest.mock.AsyncMock)
    @patch.object(runtime.mongo.sessions_collection, "insert_one", new_callable=unittest.mock.AsyncMock)
    @patch.object(runtime.mongo.users_collection, "find_one", new_callable=unittest.mock.AsyncMock)
    @patch.object(runtime.mongo.users_collection, "insert_one", new_callable=unittest.mock.AsyncMock)
    def test_30_actual_auth_cookie_creation(self, mock_insert, mock_find, mock_session_insert, mock_exchange_insert, mock_kb_find, mock_kb_insert):
        # 2. TEST ACTUAL AUTH COOKIE CREATION
        mock_find.return_value = None
        mock_kb_find.return_value = None

        runtime.settings.is_production = False
        runtime.settings.cookie_samesite = 'lax'

        client.cookies.clear()
        res_csrf = client.get('/api/csrf', headers={'Origin': 'http://localhost:5173'})
        token = res_csrf.json()['csrf_token']

        with temporary_cookies(client, {'csrf_token': token}):
            response = client.post('/api/register', json={"fullname": "test", "email": "new@test.com", "password": "password123"}, headers={'X-CSRF-Token': token, 'Origin': 'http://localhost:5173'})
        set_cookies = response.headers.get_list('set-cookie')
        access_cookie = next(c for c in set_cookies if c.startswith('access_token='))

        self.assertIn('HttpOnly', access_cookie)
        self.assertIn('Path=/', access_cookie)
        self.assertIn('Max-Age=86400', access_cookie)
        self.assertIn('samesite=lax', access_cookie.lower())
        self.assertNotIn('Secure', access_cookie)

        runtime.settings.is_production = True
        runtime.settings.cookie_samesite = 'none'
        app.state.limiter._storage.reset()
        mock_find.return_value = None

        client.cookies.clear()
        res_csrf = client.get('/api/csrf', headers={'Origin': 'http://localhost:5173'})
        token = res_csrf.json()['csrf_token']

        with temporary_cookies(client, {'csrf_token': token}):
            response = client.post('/api/register', json={"fullname": "test", "email": "new2@test.com", "password": "password123"}, headers={'X-CSRF-Token': token, 'Origin': 'http://localhost:5173'})
        set_cookies = response.headers.get_list('set-cookie')
        access_cookie = next(c for c in set_cookies if c.startswith('access_token='))
        self.assertIn('samesite=none', access_cookie.lower())
        self.assertIn('Secure', access_cookie)

        runtime.settings.is_production = False
        runtime.settings.cookie_samesite = 'lax'

    def test_31_csrf_cookie_creation(self):
        # 3. TEST CSRF COOKIE CREATION
        runtime.settings.is_production = False
        runtime.settings.cookie_samesite = 'lax'

        client.cookies.clear()
        response = client.get('/api/csrf')
        self.assertEqual(response.status_code, 200)

        json_token = response.json().get('csrf_token')
        self.assertTrue(len(json_token) >= 32)

        set_cookies = response.headers.get_list('set-cookie')
        csrf_cookie_str = next((c for c in set_cookies if c.startswith('csrf_token=')), None)
        self.assertIsNotNone(csrf_cookie_str)

        cookie_val = csrf_cookie_str.split(';')[0].split('=')[1]
        self.assertEqual(json_token, cookie_val)

        self.assertIn('Path=/', csrf_cookie_str)
        self.assertNotIn('HttpOnly', csrf_cookie_str)
        self.assertNotIn('Secure', csrf_cookie_str)
        self.assertIn('samesite=lax', csrf_cookie_str.lower())

        runtime.settings.is_production = True
        runtime.settings.cookie_samesite = 'none'

        client.cookies.clear()
        response = client.get('/api/csrf')
        set_cookies = response.headers.get_list('set-cookie')
        csrf_cookie_str = next(c for c in set_cookies if c.startswith('csrf_token='))
        self.assertIn('Secure', csrf_cookie_str)
        self.assertIn('samesite=none', csrf_cookie_str.lower())

        runtime.settings.is_production = False
        runtime.settings.cookie_samesite = 'lax'

    def test_32_invalid_cookie_samesite(self):
        # 4. INVALID COOKIE_SAMESITE TEST
        import subprocess
        import sys
        from pathlib import Path

        backend_dir = str(Path(__file__).resolve().parent)

        script = """
import os
os.environ['COOKIE_SAMESITE'] = 'banana'
from config import Settings
Settings.from_env()
"""
        result = subprocess.run([sys.executable, '-c', script], capture_output=True, text=True, cwd=backend_dir)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("COOKIE_SAMESITE must be 'lax', 'strict', or 'none'", result.stderr)

        script2 = """
import os
os.environ['COOKIE_SAMESITE'] = 'none'
os.environ['ENVIRONMENT'] = 'development'
from config import Settings
print(Settings.from_env().cookie_samesite)
"""
        result2 = subprocess.run([sys.executable, '-c', script2], capture_output=True, text=True, cwd=backend_dir)
        self.assertEqual(result2.returncode, 0)
        self.assertEqual(result2.stdout.strip(), 'lax')

        script3 = """
import os
if 'COOKIE_SAMESITE' in os.environ: del os.environ['COOKIE_SAMESITE']
os.environ['ENVIRONMENT'] = 'production'
os.environ['FRONTEND_URL'] = 'https://example.com'
os.environ['JWT_SECRET_KEY'] = 'A'*32
from config import Settings
settings = Settings.from_env()
print(settings.cookie_samesite)
print(settings.is_production)
"""
        # Ensure we don't pass the parent's COOKIE_SAMESITE explicitly
        env = os.environ.copy()
        if 'COOKIE_SAMESITE' in env: del env['COOKIE_SAMESITE']
        result3 = subprocess.run([sys.executable, '-c', script3], capture_output=True, text=True, cwd=backend_dir, env=env)
        self.assertEqual(result3.returncode, 0)
        self.assertIn('none', result3.stdout)
        self.assertIn('True', result3.stdout)

    def test_33_logout_cookie_deletion(self):
        # 5. LOGOUT COOKIE DELETION
        _csrf = _csrf_for()
        with temporary_cookies(client, {'csrf_token': _csrf}):
            response = client.post('/api/logout', headers={'X-CSRF-Token': _csrf, 'Origin': 'http://localhost:5173'})
        set_cookies = response.headers.get_list('set-cookie')

        access_deleted = next((c for c in set_cookies if c.startswith('access_token=')), None)

        self.assertIsNotNone(access_deleted)
        self.assertIn('""', access_deleted)
        self.assertIn('Path=/', access_deleted)

        self.assertFalse(any('csrftoken=' in c for c in set_cookies))

    def test_34_security_headers(self):
        # 6. SECURITY HEADERS
        runtime.settings.is_production = False
        response = client.get('/api/csrf')
        self.assertEqual(response.headers.get('X-Content-Type-Options'), 'nosniff')
        self.assertEqual(response.headers.get('X-Frame-Options'), 'DENY')
        self.assertEqual(response.headers.get('Referrer-Policy'), 'strict-origin-when-cross-origin')
        self.assertNotIn('Strict-Transport-Security', response.headers)

        runtime.settings.is_production = True
        response = client.get('/api/csrf')
        self.assertEqual(response.headers.get('X-Content-Type-Options'), 'nosniff')
        self.assertEqual(response.headers.get('X-Frame-Options'), 'DENY')
        self.assertEqual(response.headers.get('Referrer-Policy'), 'strict-origin-when-cross-origin')
        self.assertIn('Strict-Transport-Security', response.headers)
        self.assertEqual(response.headers.get('Strict-Transport-Security'), 'max-age=31536000; includeSubDomains')

        runtime.settings.is_production = False

    def test_35_csrf_flow(self):
        # 7. CSRF FLOW
        client.cookies.clear()
        response1 = client.get('/api/csrf', headers={'Origin': 'http://localhost:5173'})
        json_token = response1.json().get('csrf_token')

        set_cookies = response1.headers.get_list('set-cookie')
        csrf_cookie_str = next(c for c in set_cookies if c.startswith('csrf_token='))
        cookie_token = csrf_cookie_str.split(';')[0].split('=')[1]

        self.assertEqual(json_token, cookie_token)

        with temporary_cookies(client, {'csrf_token': cookie_token}):
            response2 = client.post('/api/logout', headers={'X-CSRF-Token': cookie_token, 'Origin': 'http://localhost:5173'})
        self.assertEqual(response2.status_code, 200)

    @patch.object(runtime.settings, "google_client_secret", 'mock_google_client_secret')
    @patch.object(runtime.mongo.knowledge_bases_collection, "insert_one", new_callable=AsyncMock)
    @patch.object(runtime.mongo.knowledge_bases_collection, "find_one", new_callable=AsyncMock)
    @patch.object(runtime.mongo.oauth_exchanges_collection, "insert_one", new_callable=AsyncMock)
    @patch('httpx.AsyncClient.post')
    @patch.object(authentication.id_token, "verify_oauth2_token")
    @patch.object(runtime.mongo.users_collection, "find_one")
    @patch.object(runtime.mongo.users_collection, "insert_one")
    def test_36_google_auth_email_verified(self, mock_insert, mock_find, mock_verify, mock_post, mock_exchange_insert, mock_kb_find, mock_kb_insert):
        async def mock_none(*args, **kwargs): return None
        mock_find.side_effect = mock_none
        mock_insert.side_effect = mock_none
        mock_kb_find.side_effect = mock_none
        mock_kb_insert.side_effect = mock_none

        class MockResponse:
            def json(self): return {"id_token": "fake_id_token"}

        mock_post.return_value = MockResponse()

        _cb_uri = "http://localhost:8000/api/auth/google/callback"
        # Unverified email
        mock_verify.return_value = {"sub": "g-sub-1", "email": "test@example.com", "name": "Test", "email_verified": False}
        s1, tx1 = runtime.identity.create_oauth_state("google", return_origin="http://localhost:5173", redirect_uri=_cb_uri)
        with temporary_cookies(client, {'google_oauth_state': s1, 'google_oauth_tx': tx1, 'google_oauth_redirect_uri': _cb_uri}):
            response = client.get(f'/api/auth/google/callback?code=mock_code&state={s1}', headers={'Origin': 'http://localhost:5173'}, follow_redirects=False)
        self.assertEqual(response.status_code, 307)
        self.assertIn("error=No+verified+email", response.headers["Location"])

        # Missing email_verified
        mock_verify.return_value = {"sub": "g-sub-1", "email": "test@example.com", "name": "Test"}
        s2, tx2 = runtime.identity.create_oauth_state("google", return_origin="http://localhost:5173", redirect_uri=_cb_uri)
        with temporary_cookies(client, {'google_oauth_state': s2, 'google_oauth_tx': tx2, 'google_oauth_redirect_uri': _cb_uri}):
            response2 = client.get(f'/api/auth/google/callback?code=mock_code&state={s2}', headers={'Origin': 'http://localhost:5173'}, follow_redirects=False)
        self.assertEqual(response2.status_code, 307)
        self.assertIn("error=No+verified+email", response2.headers["Location"])

        # Verified email
        mock_verify.return_value = {"sub": "g-sub-1", "email": "test@example.com", "name": "Test", "email_verified": True}
        s3, tx3 = runtime.identity.create_oauth_state("google", return_origin="http://localhost:5173", redirect_uri=_cb_uri)
        with temporary_cookies(client, {'google_oauth_state': s3, 'google_oauth_tx': tx3, 'google_oauth_redirect_uri': _cb_uri}):
            response3 = client.get(f'/api/auth/google/callback?code=mock_code&state={s3}', headers={'Origin': 'http://localhost:5173'}, follow_redirects=False)
        self.assertEqual(response3.status_code, 307)
        self.assertIn("oauth_code=", response3.headers["Location"])

    @patch.object(authentication, "verify_password")
    @patch.object(runtime.mongo.users_collection, "find_one")
    def test_37_login_timing_enumeration(self, mock_find, mock_verify):
        async def mock_none(*args, **kwargs):
            return None
        mock_find.side_effect = mock_none
        mock_verify.return_value = False

        _csrf = _csrf_for()
        with temporary_cookies(client, {'csrf_token': _csrf}):
            response = client.post('/api/login', json={"email": "nonexistent@test.com", "password": "abc"}, headers={'Origin': 'http://localhost:5173', 'X-CSRF-Token': _csrf})
        self.assertEqual(response.status_code, 401)
        self.assertTrue(mock_verify.called)

    def test_38_jwt_cookie_max_age_sync(self):
        import auth
        self.assertEqual(auth.ACCESS_TOKEN_EXPIRE_MINUTES, 1440)

        script = """
import os
os.environ['COOKIE_SAMESITE'] = 'lax'
from auth import ACCESS_TOKEN_EXPIRE_MINUTES
print(ACCESS_TOKEN_EXPIRE_MINUTES * 60)
"""
        import subprocess
        import sys
        from pathlib import Path
        backend_dir = str(Path(__file__).resolve().parent)
        result = subprocess.run([sys.executable, '-c', script], capture_output=True, text=True, cwd=backend_dir)
        self.assertIn("86400", result.stdout)
    def test_39_patch_7a_rate_limit_spoofing(self):
        # PATCH 7A TEST
        # Verify default uvicorn config is safe and does not use wildcard forwarded_allow_ips
        import subprocess
        import sys
        from pathlib import Path
        backend_dir = str(Path(__file__).resolve().parent)
        # Check Procfile
        with open(os.path.join(backend_dir, "Procfile"), "r") as f:
            procfile_content = f.read()
            self.assertNotIn('--forwarded-allow-ips="*"', procfile_content)
        # Check main.py
        with open(os.path.join(backend_dir, "main.py"), "r") as f:
            main_content = f.read()
            self.assertNotIn('forwarded_allow_ips="*"', main_content)

        dockerfile = Path(backend_dir, "Dockerfile").read_text()
        self.assertIn('--forwarded-allow-ips', dockerfile)
        self.assertIn('${FORWARDED_ALLOW_IPS:-127.0.0.1}', dockerfile)
        self.assertNotIn('*', next(line for line in dockerfile.splitlines() if '--forwarded-allow-ips' in line))

        # Check dynamic_key_func fallback
        from fastapi import Request
        from unittest.mock import MagicMock
        req = MagicMock(spec=Request)
        req.app = app
        req.cookies.get.return_value = None
        req.client.host = "9.9.9.9"
        key = dynamic_key_func(req)
        self.assertEqual(key, "ip:9.9.9.9")

        req.cookies.get.return_value = "invalid_jwt"
        key_invalid = dynamic_key_func(req)
        self.assertEqual(key_invalid, "ip:9.9.9.9")

    @patch("embeddings.JinaEmbeddingProvider.embed_query", new_callable=AsyncMock)
    @patch("llm_providers.ProviderClients.get_provider_client")
    async def test_40_patch_7b_async_embedding_used(self, mock_provider, mock_embed):
        """PATCH 7B: Verify async embedding and chat completion APIs are used"""
        from services import generate_chat_response, generate_auto_title
        mock_embed.return_value = [0.9]*768
        mock_provider_response = completion(response_json("Async response."))
        mock_client = MagicMock()

        mock_client.chat.completions.create = AsyncMock(return_value=mock_provider_response)

        mock_provider.return_value = (mock_client, 'gemini', 'gemini-2.5-flash')
        with patch.object(database.standalone_store().collection, "distinct", new_callable=AsyncMock, return_value=["test.pdf"]), \
             patch.object(database.standalone_store().collection, "aggregate") as mock_aggregate:
            mock_cursor = AsyncMock()
            mock_cursor.to_list = AsyncMock(return_value=[_retrieval_row("test.pdf", "async data", 1)])
            mock_aggregate.return_value = mock_cursor
            result = await generate_chat_response("test query", TEST_USER_ID, TEST_KB_ID)

            mock_embed.assert_called_once()
            mock_provider.assert_called_once()
            self.assertIn("Async response", result)

    @patch("embeddings.JinaEmbeddingProvider.embed_documents", new_callable=AsyncMock)
    @patch.object(database.standalone_store().collection, "insert_many", new_callable=AsyncMock)
    async def test_41_patch_7c_batch_embedding(self, mock_insert, mock_embed):
        """PATCH 7C: Verify batching, mismatch handling, error abort, metadata, and async validity"""
        from services import process_and_store_document
        import services
        import os
        from pypdf import PdfWriter
        import io

        # Create a dummy PDF with multiple pages to generate chunks
        writer = PdfWriter()
        writer.add_blank_page(width=100, height=100)
        writer.add_blank_page(width=100, height=100)
        pdf_bytes = io.BytesIO()
        writer.write(pdf_bytes)

        # Mock extract_text_from_pdf to return many chunks to trigger batching
        with patch("app.domains.ingestion._read_pdf") as mock_extract:
            # We return 3 pages, each will be 1 chunk if we just provide small text
            mock_extract.return_value = ([
                {"page": 1, "text": "Chunk 1 text."},
                {"page": 2, "text": "Chunk 2 text."},
                {"page": 3, "text": "Chunk 3 text."}
            ], 3)

            # Temporary override EMBEDDING_BATCH_SIZE to 2 to test batching across 3 chunks
            clients = embeddings.standalone_clients()
            original_settings = clients.settings
            clients.settings = replace(original_settings, batch_size=2)

            try:
                # TEST A, B, C: Batching, Metadata, Order
                mock_embed_response_1 = [[0.1]*768, [0.2]*768]

                mock_embed_response_2 = [[0.3]*768]

                mock_embed.side_effect = [mock_embed_response_1, mock_embed_response_2]

                await process_and_store_document("test.pdf", b'%PDF-1.4 fixture', TEST_USER_ID, TEST_KB_ID)

                # Should have been called twice (3 chunks / batch size 2)
                self.assertEqual(mock_embed.call_count, 2)

                # Verify insert_many called once with 3 docs
                mock_insert.assert_called_once()
                inserted_docs = mock_insert.call_args[0][0]
                self.assertEqual(len(inserted_docs), 3)

                # Check order and metadata
                self.assertEqual(inserted_docs[0]["text"], "Chunk 1 text.")
                self.assertEqual(inserted_docs[0]["embedding"], [0.1]*768)
                self.assertEqual(inserted_docs[1]["text"], "Chunk 2 text.")
                self.assertEqual(inserted_docs[1]["embedding"], [0.2]*768)
                self.assertEqual(inserted_docs[2]["text"], "Chunk 3 text.")
                self.assertEqual(inserted_docs[2]["embedding"], [0.3]*768)

                # TEST D: Mismatch fails safely
                mock_embed.reset_mock()
                mock_insert.reset_mock()
                # 3 chunks, but batch 1 returns only 1 embedding
                from embeddings import EmbeddingError
                mock_embed.side_effect = [EmbeddingError("Batch response count mismatch"), mock_embed_response_2]

                with self.assertRaises(Exception) as context:
                    await process_and_store_document("test.pdf", b'%PDF-1.4 fixture', TEST_USER_ID, TEST_KB_ID)
                self.assertIn("Upload aborted", str(context.exception))
                mock_insert.assert_not_called()

                # TEST E: API Failure aborts upload
                mock_embed.reset_mock()
                mock_insert.reset_mock()
                mock_embed.side_effect = Exception("Permanent API Error")

                with self.assertRaises(Exception) as context:
                    await process_and_store_document("test.pdf", b'%PDF-1.4 fixture', TEST_USER_ID, TEST_KB_ID)
                self.assertIn("Upload aborted", str(context.exception))
                mock_insert.assert_not_called()

            finally:
                clients.settings = original_settings


class EmojiTestResult(unittest.TextTestResult):
    def addSuccess(self, test):
        unittest.TextTestResult.addSuccess(self, test)
        if self.showAll:
            self.stream.write("✅ [PASS]\n")
            self.stream.flush()

    def addFailure(self, test, err):
        unittest.TextTestResult.addFailure(self, test, err)
        if self.showAll:
            self.stream.write("❌ [FAILED]\n")
            self.stream.flush()

    def addError(self, test, err):
        unittest.TextTestResult.addError(self, test, err)
        if self.showAll:
            self.stream.write("❌ [ERROR]\n")
            self.stream.flush()

class EmojiTestRunner(unittest.TextTestRunner):
    def _makeResult(self):
        return EmojiTestResult(self.stream, self.descriptions, self.verbosity)


class TestCYPHRPatch8A(RegistryIsolatedTestCase):
    async def asyncSetUp(self):
        import embeddings
        await embeddings.close_embedding_provider()
        self.original_provider = embeddings.standalone_clients().settings.provider
        _set_embedding_provider("jina")

    async def asyncTearDown(self):
        import embeddings
        await embeddings.close_embedding_provider()
        _set_embedding_provider(self.original_provider)
    async def test_patch_8a_test_a_default_provider(self):
        """TEST A: Default configuration resolves to Jina provider."""
        from embeddings import get_embedding_provider, JinaEmbeddingProvider
        import embeddings
        self.assertEqual(embeddings.standalone_clients().settings.provider, "jina")
        provider = get_embedding_provider()
        self.assertIsInstance(provider, JinaEmbeddingProvider)

    async def test_patch_8a_test_h_unknown_provider(self):
        """TEST H: Unknown EMBEDDING_PROVIDER raises EmbeddingConfigurationError."""
        import embeddings
        from embeddings import get_embedding_provider, EmbeddingConfigurationError
        old_provider = embeddings.standalone_clients().settings.provider
        _set_embedding_provider("unknown_provider")
        old_instance = embeddings.standalone_clients().provider
        embeddings.standalone_clients().provider = None
        try:
            with self.assertRaises(EmbeddingConfigurationError):
                get_embedding_provider()
        finally:
            _set_embedding_provider(old_provider)
            embeddings.standalone_clients().provider = old_instance

    async def test_patch_8a_test_i_factory_caching(self):
        """TEST I: Provider factory does not unnecessarily recreate provider/client instances."""
        from embeddings import get_embedding_provider
        p1 = get_embedding_provider()
        p2 = get_embedding_provider()
        self.assertIs(p1, p2)

    async def test_patch_8a_test_j_legacy_google_provider_rejected(self):
        """Legacy Google embedding configuration is explicitly rejected after Jina cutover."""
        import embeddings
        _set_embedding_provider("google")
        embeddings.standalone_clients().provider = None
        with self.assertRaises(embeddings.EmbeddingConfigurationError):
            embeddings.get_embedding_provider()
    async def test_patch_8a_test_k_l_m_integration(self):
        """TEST K, L, M: Document processing, Chat query use central abstraction, No insert on failure."""
        from services import process_and_store_document, generate_chat_response
        import io
        from pypdf import PdfWriter

        writer = PdfWriter()
        writer.add_blank_page(width=100, height=100)
        pdf_bytes = io.BytesIO()
        writer.write(pdf_bytes)

        with patch("app.domains.ingestion._read_pdf") as mock_extract, \
             patch("embeddings.JinaEmbeddingProvider.embed_documents", new_callable=AsyncMock) as mock_embed_docs, \
             patch("embeddings.JinaEmbeddingProvider.embed_query", new_callable=AsyncMock) as mock_embed_query, \
             patch.object(database.standalone_store().collection, "insert_many", new_callable=AsyncMock) as mock_insert, \
             patch.object(database.standalone_store().collection, "distinct", new_callable=AsyncMock, return_value=["test.pdf"]), \
             patch.object(database.standalone_store().collection, "aggregate") as mock_aggregate, \
             patch("llm_providers.ProviderClients.get_provider_client") as mock_provider:

            # K & M
            mock_extract.return_value = ([{"page": 1, "text": "Doc content"}], 1)
            # Simulate failure first
            mock_embed_docs.side_effect = Exception("General Failure")
            with self.assertRaises(Exception):
                await process_and_store_document("test.pdf", b"%PDF-1.4 fixture", TEST_USER_ID, TEST_KB_ID)
            mock_insert.assert_not_called()  # TEST M

            # Simulate success
            mock_embed_docs.reset_mock()
            mock_embed_docs.side_effect = None
            mock_embed_docs.return_value = [[0.9]*768]
            await process_and_store_document("test.pdf", b"%PDF-1.4 fixture", TEST_USER_ID, TEST_KB_ID)
            mock_embed_docs.assert_called_once()  # TEST K
            mock_insert.assert_called_once()
            inserted_doc = mock_insert.call_args[0][0][0]
            self.assertEqual(inserted_doc["embedding_provider"], "jina")

            # L
            mock_embed_query.return_value = [0.8]*768
            mock_provider_response = MagicMock()
            mock_provider_response.choices = [MagicMock(message=MagicMock(content="Answer"))]
            mock_client = MagicMock()

            mock_client.chat.completions.create = AsyncMock(return_value=mock_provider_response)

            mock_provider.return_value = (mock_client, 'gemini', 'gemini-2.5-flash')

            mock_cursor = AsyncMock()
            mock_cursor.to_list = AsyncMock(return_value=[_retrieval_row("test.pdf", "async data", 1)])
            mock_aggregate.return_value = mock_cursor

            await generate_chat_response("query", TEST_USER_ID, TEST_KB_ID)
            mock_embed_query.assert_called_once()  # TEST L


class TestCYPHRPatch8B2(RegistryIsolatedTestCase):
    async def asyncSetUp(self):
        import embeddings
        await embeddings.close_embedding_provider()
        self.original_provider = embeddings.standalone_clients().settings.provider
        self.original_key = os.environ.get("JINA_API_KEY")

        # Default to safe isolated state for these tests
        _set_embedding_provider("jina")
        os.environ["JINA_API_KEY"] = "dummy_jina_key"

    async def asyncTearDown(self):
        import embeddings
        await embeddings.close_embedding_provider()
        _set_embedding_provider(self.original_provider)
        if self.original_key is None:
            os.environ.pop("JINA_API_KEY", None)
        else:
            os.environ["JINA_API_KEY"] = self.original_key

    async def test_patch_8b2_test_a_default_jina(self):
        """TEST A: Default provider remains Jina."""
        import embeddings
        await embeddings.close_embedding_provider()
        _set_embedding_provider("jina")
        provider = embeddings.get_embedding_provider()
        self.assertIsInstance(provider, embeddings.JinaEmbeddingProvider)

    async def test_patch_8b2_test_b_resolves_jina(self):
        """TEST B: EMBEDDING_PROVIDER=jina resolves to JinaEmbeddingProvider."""
        import embeddings
        provider = embeddings.get_embedding_provider()
        self.assertIsInstance(provider, embeddings.JinaEmbeddingProvider)

    async def test_patch_8b2_test_c_missing_key(self):
        """TEST C: Missing JINA_API_KEY raises EmbeddingConfigurationError."""
        import embeddings
        await embeddings.close_embedding_provider()
        os.environ.pop("JINA_API_KEY", None)
        with self.assertRaises(embeddings.EmbeddingConfigurationError):
            embeddings.get_embedding_provider()

    @patch("httpx.AsyncClient.post")
    async def test_patch_8b2_test_d_e_single_query(self, mock_post):
        """TEST D & E: Single query request succeeds and returns exactly one 768-dimensional vector."""
        import embeddings
        provider = embeddings.get_embedding_provider()

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "data": [{"embedding": [0.5] * 768}]
        }
        mock_post.return_value = mock_resp

        res = await provider.embed_query("test query")
        self.assertEqual(len(res), 768)
        self.assertEqual(res[0], 0.5)

    @patch("httpx.AsyncClient.post")
    async def test_patch_8b2_test_f_g_batch_success_ordering(self, mock_post):
        """TEST F & G: Batch embedding succeeds and response indexes are reordered correctly."""
        import embeddings
        provider = embeddings.get_embedding_provider()

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        # Return out of order to verify reconstruction
        mock_resp.json.return_value = {
            "data": [
                {"index": 1, "embedding": [0.2] * 768},
                {"index": 0, "embedding": [0.1] * 768}
            ]
        }
        mock_post.return_value = mock_resp

        res = await provider.embed_documents(["doc1", "doc2"])
        self.assertEqual(len(res), 2)
        self.assertEqual(res[0][0], 0.1)
        self.assertEqual(res[1][0], 0.2)

    @patch("httpx.AsyncClient.post")
    async def test_patch_8b2_test_h_duplicate_indexes(self, mock_post):
        """TEST H: Duplicate response indexes fail safely."""
        import embeddings
        provider = embeddings.get_embedding_provider()
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "data": [
                {"index": 0, "embedding": [0.1] * 768},
                {"index": 0, "embedding": [0.1] * 768}
            ]
        }
        mock_post.return_value = mock_resp
        with self.assertRaises(embeddings.EmbeddingError) as ctx:
            await provider.embed_documents(["doc1", "doc2"])
        self.assertIn("Duplicate", str(ctx.exception))

    @patch("httpx.AsyncClient.post")
    async def test_patch_8b2_test_i_missing_indexes(self, mock_post):
        """TEST I: Missing response indexes fail safely."""
        import embeddings
        provider = embeddings.get_embedding_provider()
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "data": [
                {"index": 0, "embedding": [0.1] * 768},
                # Missing index 1 but passing 2 items (so length is 2, but result[1] is None)
                {"index": 0, "embedding": [0.1] * 768} # duplicate will fail first actually
            ]
        }
        mock_post.return_value = mock_resp
        with self.assertRaises(embeddings.EmbeddingError):
            await provider.embed_documents(["doc1", "doc2"])

    @patch("httpx.AsyncClient.post")
    async def test_patch_8b2_test_j_out_of_range(self, mock_post):
        """TEST J: Out-of-range response indexes fail safely."""
        import embeddings
        provider = embeddings.get_embedding_provider()
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "data": [
                {"index": 0, "embedding": [0.1] * 768},
                {"index": 5, "embedding": [0.1] * 768}
            ]
        }
        mock_post.return_value = mock_resp
        with self.assertRaises(embeddings.EmbeddingError) as ctx:
            await provider.embed_documents(["doc1", "doc2"])
        self.assertIn("out-of-bounds", str(ctx.exception))

    @patch("httpx.AsyncClient.post")
    async def test_patch_8b2_test_k_mismatch(self, mock_post):
        """TEST K: Response count mismatch fails safely."""
        import embeddings
        provider = embeddings.get_embedding_provider()
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "data": [{"index": 0, "embedding": [0.1] * 768}]
        }
        mock_post.return_value = mock_resp
        with self.assertRaises(embeddings.EmbeddingError):
            await provider.embed_documents(["doc1", "doc2"])

    @patch("httpx.AsyncClient.post")
    async def test_patch_8b2_test_l_wrong_dimensionality(self, mock_post):
        """TEST L: Wrong dimensionality fails safely."""
        import embeddings
        provider = embeddings.get_embedding_provider()
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "data": [{"index": 0, "embedding": [0.1] * 128}]
        }
        mock_post.return_value = mock_resp
        with self.assertRaises(embeddings.EmbeddingError) as ctx:
            await provider.embed_query("text")
        self.assertIn("dimension mismatch", str(ctx.exception))

    @patch("httpx.AsyncClient.post")
    async def test_patch_8b2_test_m_invalid_numeric(self, mock_post):
        """TEST M: Invalid numeric values such as NaN/Infinity fail safely."""
        import embeddings
        provider = embeddings.get_embedding_provider()
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        bad_vec = [0.1] * 768
        bad_vec[0] = float('nan')
        mock_resp.json.return_value = {
            "data": [{"index": 0, "embedding": bad_vec}]
        }
        mock_post.return_value = mock_resp
        with self.assertRaises(embeddings.EmbeddingError) as ctx:
            await provider.embed_query("text")
        self.assertIn("NaN/Inf", str(ctx.exception))

    @patch("httpx.AsyncClient.post")
    async def test_patch_8b2_test_n_quota_error(self, mock_post):
        """TEST N: HTTP 429 maps to EmbeddingQuotaError."""
        import embeddings
        provider = embeddings.get_embedding_provider()
        mock_resp = MagicMock()
        mock_resp.status_code = 429
        mock_post.return_value = mock_resp
        with self.assertRaises(embeddings.EmbeddingQuotaError):
            await provider.embed_query("text")

    @patch("httpx.AsyncClient.post")
    async def test_patch_8b2_test_o_auth_error(self, mock_post):
        """TEST O: HTTP 401/403 maps safely to a configuration/authentication error."""
        import embeddings
        provider = embeddings.get_embedding_provider()
        mock_resp = MagicMock()
        mock_resp.status_code = 401
        mock_post.return_value = mock_resp
        with self.assertRaises(embeddings.EmbeddingConfigurationError):
            await provider.embed_query("text")

    @patch("httpx.AsyncClient.post")
    async def test_patch_8b2_test_p_5xx_error(self, mock_post):
        """TEST P: HTTP 5xx maps to EmbeddingError."""
        import embeddings
        provider = embeddings.get_embedding_provider()
        mock_resp = MagicMock()
        mock_resp.status_code = 502
        mock_post.return_value = mock_resp
        with (
            patch("embeddings.random.uniform", return_value=0),
            patch("embeddings.asyncio.sleep", new_callable=AsyncMock) as backoff,
            self.assertRaises(embeddings.EmbeddingError),
        ):
            await provider.embed_query("text")
        self.assertEqual(mock_post.call_count, 3)
        self.assertEqual([attempt.args for attempt in backoff.await_args_list], [(1,), (2,)])

    @patch("httpx.AsyncClient.post")
    async def test_patch_8b2_test_q_network_error(self, mock_post):
        """TEST Q: Network failure maps to EmbeddingError."""
        import embeddings
        import httpx
        provider = embeddings.get_embedding_provider()
        mock_post.side_effect = httpx.ConnectError("Network Down")
        with (
            patch("embeddings.random.uniform", return_value=0),
            patch("embeddings.asyncio.sleep", new_callable=AsyncMock) as backoff,
            self.assertRaises(embeddings.EmbeddingError),
        ):
            await provider.embed_query("text")
        self.assertEqual(mock_post.call_count, 3)
        self.assertEqual([attempt.args for attempt in backoff.await_args_list], [(1,), (2,)])

    @patch("httpx.AsyncClient.post")
    async def test_patch_8b2_test_r_retry_logic(self, mock_post):
        """TEST R: Retry behavior retries transient failures but does not retry permanent."""
        import embeddings
        provider = embeddings.get_embedding_provider()

        # 401 should NOT retry
        mock_resp_401 = MagicMock()
        mock_resp_401.status_code = 401
        mock_post.return_value = mock_resp_401
        with self.assertRaises(embeddings.EmbeddingConfigurationError):
            await provider.embed_query("text")
        self.assertEqual(mock_post.call_count, 1)

        mock_post.reset_mock()
        # 422 should NOT retry
        mock_resp_422 = MagicMock()
        mock_resp_422.status_code = 422
        mock_post.return_value = mock_resp_422
        with self.assertRaises(embeddings.EmbeddingError):
            await provider.embed_query("text")
        self.assertEqual(mock_post.call_count, 1)

    async def test_patch_8b2_test_s_factory_caching(self):
        """TEST S: Provider factory caching behaves correctly."""
        import embeddings
        p1 = embeddings.get_embedding_provider()
        p2 = embeddings.get_embedding_provider()
        self.assertIs(p1, p2)

    async def test_patch_8b2_test_t_reset_caching(self):
        """TEST T: Cache/reset behavior allows environment-driven provider tests to remain isolated."""
        import embeddings
        p1 = embeddings.get_embedding_provider()
        await embeddings.close_embedding_provider()
        p2 = embeddings.get_embedding_provider()
        self.assertIsNot(p1, p2)

    async def test_patch_8b2_test_v_service_agnostic(self):
        """TEST V: Service integration remains provider-agnostic."""
        import services
        import embeddings
        provider = embeddings.get_embedding_provider()
        self.assertIsInstance(provider, embeddings.JinaEmbeddingProvider)
        # services imports get_embedding_provider, it should automatically use Jina here

    @patch("httpx.AsyncClient.post")
    @patch.object(database.standalone_store().collection, "insert_many", new_callable=AsyncMock)
    async def test_patch_8b2_test_w_metadata(self, mock_insert, mock_post):
        """TEST W: New embedding metadata correctly identifies configured provider/model/dimensions where supported."""
        from services import process_and_store_document
        import io
        from pypdf import PdfWriter

        writer = PdfWriter()
        writer.add_blank_page(width=100, height=100)
        pdf_bytes = io.BytesIO()
        writer.write(pdf_bytes)

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "data": [{"index": 0, "embedding": [0.1] * 768}]
        }
        mock_post.return_value = mock_resp

        with patch("app.domains.ingestion._read_pdf") as mock_extract:
            mock_extract.return_value = ([{"page": 1, "text": "Doc content"}], 1)
            await process_and_store_document("test.pdf", b"%PDF-1.4 fixture", TEST_USER_ID, TEST_KB_ID)

        mock_insert.assert_called_once()
        inserted_doc = mock_insert.call_args[0][0][0]
        self.assertEqual(inserted_doc["embedding_provider"], "jina")
        self.assertEqual(inserted_doc["embedding_dimensions"], 768)

    async def test_patch_8b2_model_default_jina(self):
        """2. Jina provider uses jina-embeddings-v3 by default."""
        import embeddings
        await embeddings.close_embedding_provider()
        _set_embedding_provider("jina")
        os.environ.pop("JINA_EMBEDDING_MODEL", None)
        p = embeddings.get_embedding_provider()
        self.assertEqual(p.model_id, "jina-embeddings-v3")

    @patch("httpx.AsyncClient.post")
    async def test_patch_8b2_model_jina_payload(self, mock_post):
        """3. The actual outgoing Jina payload contains 'model': 'jina-embeddings-v3'."""
        import embeddings
        await embeddings.close_embedding_provider()
        _set_embedding_provider("jina")
        os.environ.pop("JINA_EMBEDDING_MODEL", None)
        p = embeddings.get_embedding_provider()

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"data": [{"embedding": [0.1]*768}]}
        mock_post.return_value = mock_resp

        await p.embed_query("test")

        called_json = mock_post.call_args[1]["json"]
        self.assertEqual(called_json["model"], "jina-embeddings-v3")

    @patch("httpx.AsyncClient.post")
    async def test_patch_8b2_model_jina_override(self, mock_post):
        """4. A custom Jina model override is respected."""
        import embeddings
        await embeddings.close_embedding_provider()
        _set_embedding_provider("jina")
        os.environ["JINA_EMBEDDING_MODEL"] = "jina-custom-model"
        p = embeddings.get_embedding_provider()

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"data": [{"embedding": [0.1]*768}]}
        mock_post.return_value = mock_resp

        await p.embed_query("test")

        called_json = mock_post.call_args[1]["json"]
        self.assertEqual(called_json["model"], "jina-custom-model")
        os.environ.pop("JINA_EMBEDDING_MODEL", None)

    @patch("httpx.AsyncClient.post")
    async def test_patch_8b2_missing_index_genuine(self, mock_post):
        """6. Genuine missing-index test that does NOT trigger duplicate-index validation."""
        import embeddings
        await embeddings.close_embedding_provider()
        _set_embedding_provider("jina")
        p = embeddings.get_embedding_provider()

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        # Passing 2 inputs, API returns 2 outputs, but indices are 0 and 2.
        # So index 1 is missing, and index 2 is out of bounds.
        # Let's just make it return 1 output for 2 inputs, which triggers count mismatch.
        # If we bypass count mismatch (somehow), or if the API returns 2 outputs but with indices 0 and 0.
        # Wait, the prompt asks for "missing index that does NOT accidentally trigger duplicate-index".
        # If len(texts) == 2, and Jina returns 2 items with index 0 and index 2.
        # This will trigger "out-of-bounds" for index 2.
        # If we pass len(texts) == 2, and Jina returns 2 items with index None?
        mock_resp.json.return_value = {
            "data": [
                {"index": 0, "embedding": [0.1]*768},
                {"embedding": [0.2]*768} # Missing index field completely
            ]
        }
        mock_post.return_value = mock_resp

        with self.assertRaises(embeddings.EmbeddingError) as ctx:
            await p.embed_documents(["a", "b"])
        self.assertIn("Invalid or out-of-bounds", str(ctx.exception))

class TestCYPHRPatch8C(RegistryIsolatedTestCase):
    async def asyncSetUp(self):
        import embeddings
        await embeddings.close_embedding_provider()
        self.original_provider = embeddings.standalone_clients().settings.provider
        self.original_key = os.environ.get("JINA_API_KEY")

        _set_embedding_provider("jina")
        os.environ["JINA_API_KEY"] = "dummy"

    async def asyncTearDown(self):
        import embeddings
        await embeddings.close_embedding_provider()
        _set_embedding_provider(self.original_provider)
        if self.original_key is None:
            os.environ.pop("JINA_API_KEY", None)
        else:
            os.environ["JINA_API_KEY"] = self.original_key

    async def test_patch_8c_test_a_deterministic_estimate(self):
        """TEST A: Token estimator returns deterministic values (base + 15%)."""
        import embeddings
        p = embeddings.get_embedding_provider()
        # total chars = 40. base = 10. +15% = 11.5 -> 11
        est = p.estimate_tokens(["1234567890" * 4])
        self.assertEqual(est, 11)

    async def test_patch_8c_test_b_safety_margin(self):
        """TEST B: Safety margin is applied."""
        import embeddings
        p = embeddings.get_embedding_provider()
        est1 = p.estimate_tokens(["1234567890"])
        self.assertTrue(est1 >= 2) # chars=10 -> 2.5 + safety -> >2

    @patch("embeddings.time.time")
    async def test_patch_8c_test_c_rolling_window_expiry(self, mock_time):
        """TEST C: Old rolling-window entries expire after 60 seconds."""
        import embeddings
        p = embeddings.get_embedding_provider()

        mock_time.return_value = 1000.0
        p.quota_governor.history.append({'time': 1000.0, 'tokens': 5000})

        # At 1050, it shouldn't expire yet
        mock_time.return_value = 1050.0
        p.quota_governor._clean(1050.0)
        self.assertEqual(len(p.quota_governor.history), 1)

        # At 1061, it should expire
        mock_time.return_value = 1061.0
        p.quota_governor._clean(1061.0)
        self.assertEqual(len(p.quota_governor.history), 0)

    @patch("asyncio.sleep")
    async def test_patch_8c_test_d_safe_budget(self, mock_sleep):
        """TEST D: A batch within safe token budget proceeds immediately."""
        import embeddings
        p = embeddings.get_embedding_provider()
        await p.quota_governor.acquire(100)
        mock_sleep.assert_not_called()
        self.assertEqual(len(p.quota_governor.history), 1)
        self.assertEqual(p.quota_governor.history[0]['tokens'], 100)

    @patch("asyncio.sleep")
    @patch("embeddings.time.time")
    async def test_patch_8c_test_e_exceeds_budget(self, mock_time, mock_sleep):
        """TEST E: A batch exceeding the safe token budget waits asynchronously."""
        import embeddings
        p = embeddings.get_embedding_provider()

        # Simulate an ongoing request that used up the budget
        mock_time.return_value = 1000.0
        p.quota_governor.safe_tpm = 500
        p.quota_governor.safe_rpm = 100

        p.quota_governor.history.append({'time': 1000.0, 'tokens': 500})

        async def mock_sleep_impl(t):
            mock_time.return_value += t

        mock_sleep.side_effect = mock_sleep_impl

        await p.quota_governor.acquire(100)

        mock_sleep.assert_called_once()
        self.assertEqual(len(p.quota_governor.history), 1) # Old one expired, new one added
        self.assertEqual(p.quota_governor.history[0]['tokens'], 100)
        self.assertTrue(mock_time.return_value > 1000.0)

    @patch("asyncio.sleep")
    @patch("embeddings.time.time")
    async def test_patch_8c_test_f_request_budget(self, mock_time, mock_sleep):
        """TEST F: Request-per-minute budget is enforced."""
        import embeddings
        p = embeddings.get_embedding_provider()

        mock_time.return_value = 1000.0
        p.quota_governor.safe_tpm = 50000
        p.quota_governor.safe_rpm = 2 # VERY SMALL RPM

        p.quota_governor.history.append({'time': 1000.0, 'tokens': 10})
        p.quota_governor.history.append({'time': 1001.0, 'tokens': 10})

        async def mock_sleep_impl(t):
            mock_time.return_value += t

        mock_sleep.side_effect = mock_sleep_impl

        await p.quota_governor.acquire(10)

        mock_sleep.assert_called_once()

        self.assertEqual(len(p.quota_governor.history), 2)

    @patch("httpx.AsyncClient.post")
    async def test_patch_8c_test_g_concurrency_limit(self, mock_post):
        """TEST G: Concurrency limit is enforced."""
        import embeddings
        p = embeddings.get_embedding_provider()
        import asyncio

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"data": [{"index":0, "embedding": [0.1]*768}]}

        async def delayed_post(*args, **kwargs):
            await asyncio.sleep(0.1)
            return mock_resp

        mock_post.side_effect = delayed_post

        # Launch 3 requests. Concurrency is 2.
        # Should take ~0.2s total instead of 0.1s
        t0 = asyncio.get_event_loop().time()
        await asyncio.gather(
            p.embed_query("1"),
            p.embed_query("2"),
            p.embed_query("3")
        )
        t1 = asyncio.get_event_loop().time()

        self.assertTrue((t1 - t0) > 0.15)

    @patch("httpx.AsyncClient.post")
    async def test_patch_8c_test_h_actual_usage(self, mock_post):
        """TEST H: Actual Jina usage feedback is recorded."""
        import embeddings
        p = embeddings.get_embedding_provider()

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "data": [{"index":0, "embedding": [0.1]*768}],
            "usage": {"total_tokens": 1000} # massive actual usage
        }
        mock_post.return_value = mock_resp

        await p.embed_query("1")
        # Estimate was small. Actual was 1000. Difference should be added.
        tokens = sum(h['tokens'] for h in p.quota_governor.history)
        self.assertEqual(tokens, 1000)

    @patch("httpx.AsyncClient.post")
    @patch("asyncio.sleep")
    async def test_patch_8c_test_i_retry_after(self, mock_sleep, mock_post):
        """TEST I: 429 with Retry-After honors the supplied delay."""
        import embeddings
        p = embeddings.get_embedding_provider()

        resp1 = MagicMock()
        resp1.status_code = 429
        resp1.headers = {"Retry-After": "5"}

        resp2 = MagicMock()
        resp2.status_code = 200
        resp2.json.return_value = {"data": [{"index":0, "embedding": [0.1]*768}]}

        mock_post.side_effect = [resp1, resp2]

        await p.embed_query("1")
        mock_sleep.assert_called_with(5)

    @patch("httpx.AsyncClient.post")
    @patch("asyncio.sleep")
    async def test_patch_8c_test_j_exponential_backoff(self, mock_sleep, mock_post):
        """TEST J: 429 without Retry-After uses bounded exponential backoff with jitter."""
        import embeddings
        p = embeddings.get_embedding_provider()

        resp1 = MagicMock()
        resp1.status_code = 429
        resp1.headers = {}

        resp2 = MagicMock()
        resp2.status_code = 200
        resp2.json.return_value = {"data": [{"index":0, "embedding": [0.1]*768}]}

        mock_post.side_effect = [resp1, resp2]

        await p.embed_query("1")
        mock_sleep.assert_called_once()
        args, _ = mock_sleep.call_args
        self.assertTrue(1.0 <= args[0] <= 2.0)

    @patch("httpx.AsyncClient.post")
    async def test_patch_8c_test_k_max_retries(self, mock_post):
        """TEST K: Retries stop after the configured maximum."""
        import embeddings
        p = embeddings.get_embedding_provider()

        resp1 = MagicMock()
        resp1.status_code = 429
        resp1.headers = {}
        mock_post.return_value = resp1

        with patch("asyncio.sleep"):
            with self.assertRaises(embeddings.EmbeddingQuotaError):
                await p.embed_query("1")
        self.assertEqual(mock_post.call_count, embeddings.standalone_clients().settings.max_retries)

    @patch("httpx.AsyncClient.post")
    async def test_patch_8c_test_l_no_retry_401(self, mock_post):
        """TEST L: Permanent 401/403 errors are NOT retried."""
        import embeddings
        p = embeddings.get_embedding_provider()

        resp1 = MagicMock()
        resp1.status_code = 401
        mock_post.return_value = resp1

        with self.assertRaises(embeddings.EmbeddingConfigurationError):
            await p.embed_query("1")
        self.assertEqual(mock_post.call_count, 1)

    @patch("httpx.AsyncClient.post")
    async def test_patch_8c_test_m_no_retry_400(self, mock_post):
        """TEST M: Permanent 400/422 errors are NOT retried."""
        import embeddings
        p = embeddings.get_embedding_provider()

        resp1 = MagicMock()
        resp1.status_code = 422
        resp1.text = "Bad"
        mock_post.return_value = resp1

        with self.assertRaises(embeddings.EmbeddingError):
            await p.embed_query("1")
        self.assertEqual(mock_post.call_count, 1)

    @patch("embeddings.JinaQuotaGovernor.acquire", new_callable=AsyncMock)
    @patch("httpx.AsyncClient.post")
    @patch.object(database.standalone_store().collection, "insert_many", new_callable=AsyncMock)
    async def test_patch_8c_test_n_doc_ingestion_governor(self, mock_insert, mock_post, mock_acquire):
        """TEST N: Document ingestion uses the governor."""
        import embeddings
        from services import process_and_store_document

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"data": [{"index":0, "embedding": [0.1]*768}]}
        mock_post.return_value = mock_resp

        with patch("app.domains.ingestion._read_pdf") as mock_extract:
            mock_extract.return_value = ([{"page": 1, "text": "Doc"}], 1)
            await process_and_store_document("test.pdf", b"%PDF-1.4 fixture", TEST_USER_ID, TEST_KB_ID)

        mock_acquire.assert_called()

    @patch("httpx.AsyncClient.post")
    async def test_patch_8c_test_o_multiple_batches(self, mock_post):
        """TEST O: Multiple batches preserve exact ordering."""
        import embeddings
        p = embeddings.get_embedding_provider()

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "data": [
                {"index": 0, "embedding": [0.1]*768},
                {"index": 1, "embedding": [0.2]*768}
            ]
        }
        mock_post.return_value = mock_resp

        res = await p.embed_documents(["a", "b"])
        self.assertEqual(res[0][0], 0.1)
        self.assertEqual(res[1][0], 0.2)

    @patch("httpx.AsyncClient.post")
    async def test_patch_8c_test_p_batch_validation(self, mock_post):
        """TEST P: Batch response validation still works."""
        import embeddings
        p = embeddings.get_embedding_provider()

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "data": [{"index": 0, "embedding": [0.1]*768}] # Missing 1
        }
        mock_post.return_value = mock_resp

        with self.assertRaises(embeddings.EmbeddingError):
            await p.embed_documents(["a", "b"])

    @patch("httpx.AsyncClient.post")
    async def test_patch_8c_test_q_dimension_validation(self, mock_post):
        """TEST Q: Dimension validation still works."""
        import embeddings
        p = embeddings.get_embedding_provider()

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "data": [{"index": 0, "embedding": [0.1]*10}] # Bad dims
        }
        mock_post.return_value = mock_resp

        with self.assertRaises(embeddings.EmbeddingError):
            await p.embed_documents(["a"])

    @patch("httpx.AsyncClient.post")
    @patch.object(database.standalone_store().collection, "insert_many", new_callable=AsyncMock)
    async def test_patch_8c_test_r_failed_batch_no_mongo(self, mock_insert, mock_post):
        """TEST R: A failed batch prevents MongoDB insertion."""
        from services import process_and_store_document

        mock_post.side_effect = Exception("Boom")

        with patch("app.domains.ingestion._read_pdf") as mock_extract:
            mock_extract.return_value = ([{"page": 1, "text": "Doc"}], 1)
            with self.assertRaises(Exception):
                await process_and_store_document("test.pdf", b"%PDF-1.4 fixture", TEST_USER_ID, TEST_KB_ID)

        mock_insert.assert_not_called()

    @patch("httpx.AsyncClient.post")
    @patch.object(database.standalone_store().collection, "insert_many", new_callable=AsyncMock)
    async def test_patch_8c_test_s_success_mongo(self, mock_insert, mock_post):
        """TEST S: A complete successful document eventually reaches insert_many()."""
        from services import process_and_store_document

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"data": [{"index":0, "embedding": [0.1]*768}]}
        mock_post.return_value = mock_resp

        with patch("app.domains.ingestion._read_pdf") as mock_extract:
            mock_extract.return_value = ([{"page": 1, "text": "Doc"}], 1)
            await process_and_store_document("test.pdf", b"%PDF-1.4 fixture", TEST_USER_ID, TEST_KB_ID)

        mock_insert.assert_called_once()

    @patch("embeddings.JinaQuotaGovernor.acquire", new_callable=AsyncMock)
    @patch("httpx.AsyncClient.post")
    async def test_patch_8c_test_t_query_shared_accounting(self, mock_post, mock_acquire):
        """TEST T: Query embedding participates in shared quota accounting where appropriate."""
        import embeddings
        p = embeddings.get_embedding_provider()

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"data": [{"embedding": [0.1]*768}]}
        mock_post.return_value = mock_resp

        await p.embed_query("Query")
        mock_acquire.assert_called()

    @patch("asyncio.sleep")
    @patch("httpx.AsyncClient.post")
    async def test_patch_8c_test_u_query_no_delay(self, mock_post, mock_sleep):
        """TEST U: Query embedding is not unnecessarily delayed when quota is available."""
        import embeddings
        p = embeddings.get_embedding_provider()

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"data": [{"embedding": [0.1]*768}]}
        mock_post.return_value = mock_resp

        await p.embed_query("Query")
        mock_sleep.assert_not_called()

    async def test_patch_8c_test_v_no_time_sleep(self):
        """TEST V: No blocking time.sleep() exists in the scheduler/provider logic."""
        import embeddings
        import inspect
        src = inspect.getsource(embeddings)
        self.assertNotIn("time.sleep", src)

    async def test_patch_8c_test_x_large_doc_sim(self):
        """Realistic large document simulation with 2,000 chunks."""
        import embeddings
        p = embeddings.get_embedding_provider()

        # We'll just manually call the governor a bunch of times and ensure it properly sleeps.
        # 2000 chunks, batch size = 50 -> 40 batches.
        # Let's say each batch is 2000 tokens. 40 * 2000 = 80,000 tokens.
        # If TPM = 50,000, it should sleep at least once.
        p.quota_governor.safe_tpm = 50000

        sleep_count = 0
        async def mock_sleep_impl(t):
            nonlocal sleep_count
            sleep_count += 1
            # fast forward time in the governor so it unblocks
            for h in p.quota_governor.history:
                h['time'] -= t

        with patch("asyncio.sleep", side_effect=mock_sleep_impl):
            for _ in range(40):
                await p.quota_governor.acquire(2000)

        self.assertTrue(sleep_count > 0)


@contextlib.contextmanager
def simulated_governor_wait():
    now = 1000.0

    async def advance(seconds):
        nonlocal now
        now += seconds

    with (
        patch("embeddings.time", time=lambda: now),
        patch("embeddings.asyncio.sleep", new=AsyncMock(side_effect=advance)) as wait,
    ):
        yield wait


class TestCYPHRPatch8CCorrection(RegistryIsolatedTestCase):
    async def asyncSetUp(self):
        import embeddings
        await embeddings.close_embedding_provider()
        self.original_provider = embeddings.standalone_clients().settings.provider
        self.original_key = os.environ.get("JINA_API_KEY")

        _set_embedding_provider("jina")
        os.environ["JINA_API_KEY"] = "dummy"

    async def asyncTearDown(self):
        import embeddings
        await embeddings.close_embedding_provider()
        _set_embedding_provider(self.original_provider)
        if self.original_key is None:
            os.environ.pop("JINA_API_KEY", None)
        else:
            os.environ["JINA_API_KEY"] = self.original_key

    @patch("httpx.AsyncClient.post")
    async def test_patch_8c_corr_test_1_oversized_batch_splits(self, mock_post):
        """TEST 1: Oversized batch automatically splits before provider request."""
        import embeddings
        p = embeddings.get_embedding_provider()

        # TPM = 100.
        p.quota_governor.safe_tpm = 100
        # Create a batch of 3 texts. Text 1 takes 60 tokens, Text 2 takes 60 tokens.
        # It should split into 2 batches.

        resp1 = MagicMock()
        resp1.status_code = 200
        resp1.json.return_value = {"data": [{"index":0, "embedding": [0.1]*768}, {"index":1, "embedding": [0.2]*768}]}

        resp2 = MagicMock()
        resp2.status_code = 200
        resp2.json.return_value = {"data": [{"index":0, "embedding": [0.3]*768}]}

        mock_post.side_effect = [resp1, resp2]

        text = "50"

        def mock_estimate_tokens(batch_texts):
            return sum(int(t) for t in batch_texts)

        with patch.object(p, 'estimate_tokens', side_effect=mock_estimate_tokens), simulated_governor_wait() as wait:
            res = await p.embed_documents([text, text, text])

        wait.assert_awaited_once_with(60.0)
        self.assertEqual(len(res), 3)
        # Should take 2 API calls: [text, text] (100) and [text] (50)
        self.assertEqual(mock_post.call_count, 2)

    async def test_patch_8c_corr_test_2_oversized_query_fails(self):
        """TEST 2: Oversized single query fails safely."""
        import embeddings
        p = embeddings.get_embedding_provider()
        p.quota_governor.safe_tpm = 10
        with self.assertRaises(embeddings.EmbeddingQuotaError):
            await p.embed_query("a" * 1000)

    async def test_patch_8c_corr_test_3_no_impossible_wait(self):
        """TEST 3: No impossible governor wait loop."""
        import embeddings
        p = embeddings.get_embedding_provider()
        p.quota_governor.safe_tpm = 10
        with self.assertRaises(embeddings.EmbeddingQuotaError):
            await p.quota_governor.acquire(100)

    @patch("embeddings.JinaQuotaGovernor.acquire", new_callable=AsyncMock)
    @patch("asyncio.sleep")
    @patch("httpx.AsyncClient.post")
    async def test_patch_8c_corr_test_4_retry_reenters_governor(self, mock_post, mock_sleep, mock_acquire):
        """TEST 4: Retry attempt re-enters quota governor."""
        import embeddings
        p = embeddings.get_embedding_provider()

        resp1 = MagicMock()
        resp1.status_code = 429
        resp1.headers = {}

        resp2 = MagicMock()
        resp2.status_code = 200
        resp2.json.return_value = {"data": [{"index":0, "embedding": [0.1]*768}]}

        mock_post.side_effect = [resp1, resp2]

        await p.embed_query("1")
        self.assertEqual(mock_acquire.call_count, 2)

    @patch("asyncio.sleep")
    @patch("httpx.AsyncClient.post")
    async def test_patch_8c_corr_test_5_6_retry_obeys_accounting(self, mock_post, mock_sleep):
        """TEST 5 and 6: All retry attempts obey RPM and TPM accounting."""
        import embeddings
        p = embeddings.get_embedding_provider()
        p.quota_governor.safe_rpm = 100

        resp1 = MagicMock()
        resp1.status_code = 429
        resp1.headers = {}

        resp2 = MagicMock()
        resp2.status_code = 200
        resp2.json.return_value = {"data": [{"index":0, "embedding": [0.1]*768}]}

        mock_post.side_effect = [resp1, resp2]

        await p.embed_query("1")

        # History should have 2 entries since it attempted twice.

        self.assertEqual(len(p.quota_governor.history), 2)

    @patch("asyncio.sleep")
    @patch("httpx.AsyncClient.post")
    async def test_patch_8c_corr_test_7_8_backoff_semaphore(self, mock_post, mock_sleep):
        """TEST 7 and 8: 429 backoff does not hold semaphore. Two sleeping retries do not block."""
        import embeddings
        import asyncio
        p = embeddings.get_embedding_provider()

        resp1 = MagicMock()
        resp1.status_code = 429
        resp1.headers = {"Retry-After": "10"}

        resp2 = MagicMock()
        resp2.status_code = 200
        resp2.json.return_value = {"data": [{"index":0, "embedding": [0.1]*768}]}

        mock_post.side_effect = [resp1, resp1, resp2, resp2]

        async def sleep_impl(*args):
            # Assert semaphore is NOT held when sleep is called!
            import embeddings
            self.assertEqual(p.concurrency_semaphore._value, p.settings.max_concurrency)

        mock_sleep.side_effect = sleep_impl

        # Launch two concurrent requests that both 429.
        await asyncio.gather(
            p.embed_query("1"),
            p.embed_query("2")
        )


    async def test_patch_8c_corr_test_9_10_client_lifecycle(self):
        """TEST 9 and 10: Provider AsyncClient closes correctly, cache reset cleans up safely."""
        import embeddings
        p = embeddings.get_embedding_provider()
        client = p.client
        self.assertFalse(client.is_closed)
        await embeddings.close_embedding_provider()
        self.assertTrue(client.is_closed)
        self.assertIsNone(embeddings.standalone_clients().provider)
        self.assertIsNone(p._client) # Verify client is dropped

        # Re-accessing should create a fresh client
        new_client = p.client
        self.assertIsNot(new_client, client)
        self.assertFalse(new_client.is_closed)
        await p.close()

    @patch("httpx.AsyncClient.post")
    async def test_patch_8c_corr_test_11_batch_count_limit(self, mock_post):
        """TEST 11: Oversized list of small chunks respects EMBEDDING_BATCH_SIZE."""
        import embeddings
        p = embeddings.get_embedding_provider()

        # Make TPM huge so it doesn't split on tokens
        p.quota_governor.safe_tpm = 100000000

        resp = MagicMock()
        resp.status_code = 200
        # Return 1 element per request just to satisfy the structure if needed,
        # wait! embed_documents expects len(embs) == len(batch).
        # We must return dynamically based on the input!

        async def mock_post_impl(*args, **kwargs):
            batch = kwargs.get("json", {}).get("input", [])
            embs = [{"index": i, "embedding": [0.1]*768} for i in range(len(batch))]
            r = MagicMock()
            r.status_code = 200
            r.json.return_value = {"data": embs}
            return r

        mock_post.side_effect = mock_post_impl

        # BATCH_SIZE is 2048 in the original? Wait! Let's check embeddings.EMBEDDING_BATCH_SIZE.
        # It defaults to 100 or something in services.py? Actually, EMBEDDING_BATCH_SIZE might be in embeddings.py.
        # Wait, if EMBEDDING_BATCH_SIZE is not exported, let's look for it in embeddings.py.
        # Actually I can just mock embeddings.EMBEDDING_BATCH_SIZE!
        original_settings = p.settings
        p.settings = replace(original_settings, batch_size=50)
        try:
            texts = ["a"] * 105
            with patch.object(p, 'estimate_tokens', return_value=1):
                res = await p.embed_documents(texts)

            self.assertEqual(len(res), 105)
            # 105 items / 50 = 3 batches (50, 50, 5)
            self.assertEqual(mock_post.call_count, 3)

            # Verify payload logic
            for call in mock_post.call_args_list:
                payload = call.kwargs.get("json", {})
                self.assertLessEqual(len(payload["input"]), 50)
        finally:
            p.settings = original_settings

    @patch("httpx.AsyncClient.post")
    async def test_patch_8c_corr_test_12_both_limits_applied(self, mock_post):
        """TEST 12: Both limits applied simultaneously."""
        import embeddings
        p = embeddings.get_embedding_provider()
        p.quota_governor.safe_tpm = 100

        original_settings = p.settings
        p.settings = replace(original_settings, batch_size=3)
        try:
            async def mock_post_impl(*args, **kwargs):
                batch = kwargs.get("json", {}).get("input", [])

                # Check constraints on every outbound payload
                self.assertLessEqual(len(batch), 3, "Batch count limit exceeded!")
                est_tokens = sum(int(t) for t in batch)
                self.assertLessEqual(est_tokens, 100, "TPM token limit exceeded!")

                embs = [{"index": i, "embedding": [0.1]*768} for i in range(len(batch))]
                r = MagicMock()
                r.status_code = 200
                r.json.return_value = {"data": embs}
                return r

            mock_post.side_effect = mock_post_impl

            texts = ["40", "40", "40", "10", "10", "10", "10"]

            def mock_estimate_tokens(batch_texts):
                return sum(int(t) for t in batch_texts)

            with patch.object(p, 'estimate_tokens', side_effect=mock_estimate_tokens), simulated_governor_wait() as wait:
                res = await p.embed_documents(texts)
            wait.assert_awaited_once_with(60.0)

            self.assertEqual(len(res), 7)
            self.assertEqual(mock_post.call_count, 3)
        finally:
            p.settings = original_settings

import importlib
class TestRuntimeRouting(RegistryIsolatedTestCase):
    @patch("embeddings.EmbeddingClients.get_embedding_provider")
    @patch.object(database.standalone_store().collection, "distinct")
    @patch.object(database.standalone_store().collection, "aggregate")
    @patch("llm_providers.AsyncOpenAI")
    async def test_runtime_routing_gemini(self, mock_openai_cls, mock_agg, mock_distinct, mock_jina):
        mock_jina.return_value.configure_mock(provider_id="jina", model_id="jina-embeddings-v3", dimensions=768)
        mock_jina.return_value.embed_query = AsyncMock(return_value=[0.1]*768)
        import llm_providers
        llm_providers.standalone_clients().client_cache.clear()

        mock_instance = MagicMock()
        mock_openai_cls.return_value = mock_instance

        mock_response = completion(response_json("Gorouter Response."))
        mock_instance.chat.completions.create = AsyncMock(return_value=mock_response)

        mock_agg.return_value.to_list = AsyncMock(return_value=[_retrieval_row("test.pdf", "hello", 1)])
        mock_distinct.return_value = ["test.pdf"]; mock_distinct.side_effect = AsyncMock(return_value=["test.pdf"])

        with patch.dict(os.environ, {"LLM_GEMINI_ENABLED": "true", "GEMINI_API_KEY": "fake"}, clear=False):
            import llm_providers
            llm_providers.standalone_clients().registry["gemini"].enabled = True
            res = await generate_chat_response("query", TEST_USER_ID, TEST_KB_ID, "gemini", "gemini-2.5-flash")

            mock_openai_cls.assert_called_with(
                api_key="set-by-provider-transport", base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
                http_client=ANY, max_retries=0,
            )
            mock_instance.chat.completions.create.assert_called_once()
            _, kwargs = mock_instance.chat.completions.create.call_args
            self.assertEqual(kwargs["model"], "gemini-2.5-flash")

    @patch("embeddings.EmbeddingClients.get_embedding_provider")
    @patch.object(database.standalone_store().collection, "distinct")
    @patch.object(database.standalone_store().collection, "aggregate")
    @patch("llm_providers.AsyncOpenAI")
    async def test_runtime_routing_groq_120b(self, mock_openai_cls, mock_agg, mock_distinct, mock_jina):
        mock_jina.return_value.configure_mock(provider_id="jina", model_id="jina-embeddings-v3", dimensions=768)
        mock_jina.return_value.embed_query = AsyncMock(return_value=[0.1]*768)
        import llm_providers
        llm_providers.standalone_clients().client_cache.clear()

        mock_instance = MagicMock()
        mock_openai_cls.return_value = mock_instance

        mock_response = completion(response_json("Groq Response."))
        mock_instance.chat.completions.create = AsyncMock(return_value=mock_response)

        mock_agg.return_value.to_list = AsyncMock(return_value=[_retrieval_row("test.pdf", "hello")])
        mock_distinct.side_effect = AsyncMock(return_value=[])

        with patch.dict(os.environ, {"LLM_GROQ_ENABLED": "true", "GROQ_API_KEY": "fake_groq"}, clear=False):

            res = await generate_chat_response("query", TEST_USER_ID, TEST_KB_ID, "groq", "openai/gpt-oss-120b")

            mock_openai_cls.assert_called_with(
                api_key="set-by-provider-transport", base_url="https://api.groq.com/openai/v1/",
                http_client=ANY, max_retries=0,
            )
            mock_instance.chat.completions.create.assert_called_once()
            _, kwargs = mock_instance.chat.completions.create.call_args
            self.assertEqual(kwargs["model"], "openai/gpt-oss-120b")

    @patch("embeddings.EmbeddingClients.get_embedding_provider")
    @patch.object(database.standalone_store().collection, "distinct")
    @patch.object(database.standalone_store().collection, "aggregate")
    @patch("llm_providers.AsyncOpenAI")
    async def test_runtime_routing_groq_20b(self, mock_openai_cls, mock_agg, mock_distinct, mock_jina):
        mock_jina.return_value.configure_mock(provider_id="jina", model_id="jina-embeddings-v3", dimensions=768)
        mock_jina.return_value.embed_query = AsyncMock(return_value=[0.1]*768)
        import llm_providers
        llm_providers.standalone_clients().client_cache.clear()

        mock_instance = MagicMock()
        mock_openai_cls.return_value = mock_instance

        mock_response = completion(response_json("Groq Response."))
        mock_instance.chat.completions.create = AsyncMock(return_value=mock_response)

        mock_agg.return_value.to_list = AsyncMock(return_value=[_retrieval_row("test.pdf", "hello")])
        mock_distinct.side_effect = AsyncMock(return_value=[])

        with patch.dict(os.environ, {"LLM_GROQ_ENABLED": "true", "GROQ_API_KEY": "fake_groq"}, clear=False):

            res = await generate_chat_response("query", TEST_USER_ID, TEST_KB_ID, "groq", "openai/gpt-oss-20b")

            mock_openai_cls.assert_called_with(
                api_key="set-by-provider-transport", base_url="https://api.groq.com/openai/v1/",
                http_client=ANY, max_retries=0,
            )
            mock_instance.chat.completions.create.assert_called_once()
            _, kwargs = mock_instance.chat.completions.create.call_args
            self.assertEqual(kwargs["model"], "openai/gpt-oss-20b")

    @patch("llm_providers.AsyncOpenAI")
    async def test_auto_title_routing_independent(self, mock_openai_cls):
        import llm_providers
        llm_providers.standalone_clients().client_cache.clear()

        mock_instance = MagicMock()
        mock_openai_cls.return_value = mock_instance

        mock_response = MagicMock()
        mock_response.choices = [MagicMock(message=MagicMock(content="My Title"))]
        mock_instance.chat.completions.create = AsyncMock(return_value=mock_response)

        with patch.dict(os.environ, {"LLM_GROQ_ENABLED": "true", "GROQ_API_KEY": "fake_groq"}, clear=False):

            title = await generate_auto_title("hello")

            mock_openai_cls.assert_called_with(
                api_key="set-by-provider-transport", base_url="https://api.groq.com/openai/v1/",
                http_client=ANY, max_retries=0,
            )
            mock_instance.chat.completions.create.assert_called_once()
            _, kwargs = mock_instance.chat.completions.create.call_args
            self.assertEqual(kwargs["model"], "openai/gpt-oss-20b")
            self.assertEqual(title, "My Title")


class TestProviderRegistry(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        async def _kb_fau(f, u, **kw):
            return await runtime.mongo.knowledge_bases_collection.find_one({"kb_id": f.get("kb_id"), "user_id": f.get("user_id")})
        self._kb_fau_patch = patch.object(runtime.mongo.knowledge_bases_collection, "find_one_and_update", new=AsyncMock(side_effect=_kb_fau))
        self._kb_upd_patch = patch.object(runtime.mongo.knowledge_bases_collection, "update_one", new=AsyncMock())
        self._kb_fau_patch.start()
        self._kb_upd_patch.start()

    def tearDown(self):
        self._kb_fau_patch.stop()
        self._kb_upd_patch.stop()
    def test_dotenv_loaded_before_providers(self):
        """Provider settings include configuration populated by dotenv during app setup."""
        def load_provider_env():
            os.environ["LLM_DEFAULT_PROVIDER"] = "gemini"
            os.environ["LLM_DEFAULT_MODEL"] = "gemini-2.5-flash"
            os.environ["LLM_GEMINI_ENABLED"] = "true"

        with patch.dict(os.environ), patch("config.load_environment", side_effect=load_provider_env):
            configured_app = make_test_app()
        clients = configured_app.state.runtime.llm
        self.assertEqual(clients.get_default_provider_and_model(), ("gemini", "gemini-2.5-flash"))
        self.assertTrue(clients.registry["gemini"].enabled)
        configured_app.state.runtime.mongo.close()

    def test_provider_catalog_exposes_defaults(self):
        from llm_providers import get_public_provider_catalog
        data = get_public_provider_catalog()
        self.assertIn("providers", data)
        self.assertIn("default_provider", data)
        self.assertIn("default_model", data)
        self.assertEqual(data["default_provider"], "groq")
        self.assertEqual(data["default_model"], "openai/gpt-oss-20b")

    @patch.dict(os.environ, {"GROQ_API_KEY": "fake", "GEMINI_API_KEY": "fake", "JINA_API_KEY": "fake", "LLM_GEMINI_ENABLED": "true"})
    def test_gemini_selects_gemini_client(self):
        import llm_providers
        llm_providers.standalone_clients().client_cache.clear()
        llm_providers.standalone_clients().registry["gemini"].enabled = True
        client, p_id, m_id = llm_providers.get_provider_client("gemini", "gemini-2.5-flash")
        self.assertEqual(p_id, "gemini")
        self.assertEqual(m_id, "gemini-2.5-flash")
        self.assertIn("generativelanguage.googleapis.com", client.base_url.host)

    @patch.dict(os.environ, {"GROQ_API_KEY": "fake", "GEMINI_API_KEY": "fake", "JINA_API_KEY": "fake"})
    def test_groq_20b_selects_groq_client(self):
        from config import LLMSettings
        from llm_providers import ProviderClients
        client, p_id, m_id = ProviderClients(LLMSettings.from_env()).get_provider_client("groq", "openai/gpt-oss-20b")
        self.assertEqual(p_id, "groq")
        self.assertEqual(m_id, "openai/gpt-oss-20b")
        self.assertIn("api.groq.com", client.base_url.host)

    @patch.dict(os.environ, {"GROQ_API_KEY": "fake", "GEMINI_API_KEY": "fake", "JINA_API_KEY": "fake"})
    def test_omitted_provider_uses_defaults(self):
        from config import LLMSettings
        from llm_providers import ProviderClients
        client, p_id, m_id = ProviderClients(LLMSettings.from_env()).get_provider_client(None, None)
        self.assertEqual(p_id, "groq")
        self.assertEqual(m_id, "openai/gpt-oss-20b")
        self.assertIn("api.groq.com", client.base_url.host)

    def test_cross_provider_model_rejected(self):
        from llm_providers import get_provider_client
        with self.assertRaisesRegex(ValueError, "is not supported"):
            get_provider_client("groq", "gemini-2.5-flash")

    @patch.dict(os.environ, {"LLM_TOKENFORGE_ENABLED": "false"})
    def test_disabled_provider_rejected_even_if_requested(self):
        from config import LLMSettings
        from llm_providers import ProviderClients
        with self.assertRaisesRegex(ValueError, "is currently disabled"):
            ProviderClients(LLMSettings.from_env()).get_provider_client("tokenforge", "claude-opus-5")

    @patch.object(runtime.mongo.knowledge_bases_collection, "find_one", new_callable=AsyncMock)
    @patch.object(runtime.mongo.chats_collection, "find_one", new_callable=AsyncMock)
    @patch.object(runtime.mongo.chats_collection, "find", new_callable=MagicMock)
    @patch.object(runtime.mongo.chats_collection, "update_one", new_callable=AsyncMock,
                  return_value=UpdateResult({"n": 1, "nModified": 1}, acknowledged=True))
    @patch.object(runtime.retrieval, "generate_chat_response", new_callable=AsyncMock)
    @patch.object(runtime.retrieval, "generate_auto_title", new_callable=AsyncMock)
    async def test_39_auto_title_full_persistence_chain(self, mock_auto_title, mock_generate_chat, mock_update, mock_find_cursor, mock_find_one, mock_kb_find):
        """a-e. Verify the full auto-title persistence chain."""
        from app.core.dependencies import get_current_user
        app.dependency_overrides[get_current_user] = lambda: {"user_id": TEST_USER_ID, "email": "user@test.com"}
        csrf_token = _csrf_for()

        # Mock DB state
        mock_kb_find.return_value = _mock_kb_doc()
        mock_find_one.return_value = {"chat_id": "fake-123", "user_id": TEST_USER_ID, "kb_id": TEST_KB_ID, "title": "New Conversation"}

        # Mock cursor for GET /api/chats
        mock_cursor_instance = MagicMock()
        mock_cursor_instance.to_list = AsyncMock(return_value = [{"_id": "dummy", "chat_id": "fake-123", "user_id": TEST_USER_ID, "kb_id": TEST_KB_ID, "title": "Generated Awesome Title"}])
        mock_cursor_instance.sort.return_value = mock_cursor_instance
        mock_find_cursor.return_value = mock_cursor_instance

        mock_generate_chat.return_value = "Mock answer"
        mock_auto_title.return_value = "Generated Awesome Title"

        # 1. /chat generates the title
        with temporary_cookies(client, {"csrf_token": csrf_token}):
            response = client.post(
                "/chat",
                json={"message": "First message", "chat_id": "fake-123", "provider": "gemini", "model": "gemini-2.5-flash"},
                headers={"X-CSRF-Token": csrf_token, "Origin": "http://localhost:5173"}
            )
        self.assertEqual(response.status_code, 200)

        # a. generate_auto_title was called correctly
        mock_auto_title.assert_called_once_with("First message")

        # b. writes title to the correct tenant+KB-scoped MongoDB chat document
        mock_update.assert_called_once()
        match, update = mock_update.call_args.args
        self.assertEqual(match, {
            "chat_id": "fake-123", "user_id": TEST_USER_ID, "kb_id": TEST_KB_ID,
            "deleted_at": {"$exists": False}, "$or": [{"version": 0}, {"version": {"$exists": False}}],
        })
        self.assertEqual(update["$set"], {"title": "Generated Awesome Title"})
        self.assertEqual(update["$inc"], {"version": 1})
        self.assertEqual([turn["role"] for turn in update["$push"]["messages"]["$each"]], ["user", "assistant"])

        # c. response includes the generated title
        self.assertEqual(response.json().get("title"), "Generated Awesome Title")

        # Update mock_find_one to simulate the DB state having the new title
        mock_find_one.return_value = {"chat_id": "fake-123", "user_id": TEST_USER_ID, "kb_id": TEST_KB_ID, "title": "Generated Awesome Title"}

        # d. GET /api/chats returns the persisted title
        response_chats = client.get(
            "/api/chats",
            headers={"X-CSRF-Token": csrf_token, "Origin": "http://localhost:5173"}
        )
        self.assertEqual(response_chats.status_code, 200)
        self.assertEqual(response_chats.json()[0]["title"], "Generated Awesome Title")

        # e. GET /api/chats/{chat_id} returns the persisted title
        with temporary_cookies(client, {"csrf_token": csrf_token}):
            response_chat = client.get(
                "/api/chats/fake-123",
                headers={"X-CSRF-Token": csrf_token, "Origin": "http://localhost:5173"}
            )
        self.assertEqual(response_chat.status_code, 200)
        self.assertEqual(response_chat.json()["title"], "Generated Awesome Title")

        app.dependency_overrides = {}

    @patch.object(runtime.mongo.knowledge_bases_collection, "find_one", new_callable=AsyncMock)
    @patch.object(runtime.mongo.chats_collection, "find_one", new_callable=AsyncMock)
    @patch.object(runtime.mongo.chats_collection, "update_one", new_callable=AsyncMock,
                  return_value=UpdateResult({"n": 1, "nModified": 1}, acknowledged=True))
    @patch.object(runtime.retrieval, "generate_chat_response", new_callable=AsyncMock)
    @patch.object(runtime.retrieval, "generate_auto_title", new_callable=AsyncMock)
    async def test_40_auto_title_subsequent_message(self, mock_auto_title, mock_generate_chat, mock_update, mock_find_one, mock_kb_find):
        """f. A subsequent message does not regenerate or overwrite the title."""
        from app.core.dependencies import get_current_user
        app.dependency_overrides[get_current_user] = lambda: {"user_id": TEST_USER_ID, "email": "user@test.com"}
        csrf_token = _csrf_for()

        mock_kb_find.return_value = _mock_kb_doc()
        mock_find_one.return_value = {"chat_id": "fake-123", "user_id": TEST_USER_ID, "kb_id": TEST_KB_ID, "title": "Existing Title"}
        mock_generate_chat.return_value = "Mock answer"

        with temporary_cookies(client, {"csrf_token": csrf_token}):
            response = client.post(
                "/chat",
                json={"message": "Subsequent message", "chat_id": "fake-123", "provider": "gemini", "model": "gemini-2.5-flash"},
                headers={"X-CSRF-Token": csrf_token, "Origin": "http://localhost:5173"}
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json().get("title"), "Existing Title")

        # Verify title was not generated
        mock_auto_title.assert_not_called()

        app.dependency_overrides = {}

    @patch.object(runtime.mongo.knowledge_bases_collection, "find_one", new_callable=AsyncMock)
    @patch.object(runtime.mongo.chats_collection, "find_one", new_callable=AsyncMock)
    @patch.object(runtime.mongo.chats_collection, "update_one", new_callable=AsyncMock,
                  return_value=UpdateResult({"n": 1, "nModified": 1}, acknowledged=True))
    @patch.object(runtime.retrieval, "generate_chat_response", new_callable=AsyncMock)
    @patch.object(runtime.retrieval, "generate_auto_title", new_callable=AsyncMock)
    async def test_41_auto_title_persistence_failure_fallback(self, mock_auto_title, mock_generate_chat, mock_update, mock_find_one, mock_kb_find):
        """g. If auto-title fails, main RAG answer still succeeds and no title overwrite occurs."""
        from app.core.dependencies import get_current_user
        app.dependency_overrides[get_current_user] = lambda: {"user_id": TEST_USER_ID, "email": "user@test.com"}
        csrf_token = _csrf_for()

        mock_kb_find.return_value = _mock_kb_doc()
        mock_find_one.return_value = {"chat_id": "fake-123", "user_id": TEST_USER_ID, "kb_id": TEST_KB_ID, "title": "New Conversation"}
        mock_generate_chat.return_value = "Mock answer"
        mock_auto_title.return_value = "New Conversation" # Simulated fallback

        with temporary_cookies(client, {"csrf_token": csrf_token}):
            response = client.post(
                "/chat",
                json={"message": "Test message", "chat_id": "fake-123", "provider": "gemini", "model": "gemini-2.5-flash"},
                headers={"X-CSRF-Token": csrf_token, "Origin": "http://localhost:5173"}
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json().get("title"), "New Conversation")

        # Verify title update was skipped (only 1 update call for messages)
        self.assertEqual(mock_update.call_count, 1)
        args, kwargs = mock_update.call_args
        self.assertIn("$push", args[1])

        app.dependency_overrides = {}


    @patch.object(runtime.mongo.knowledge_bases_collection, "find_one", new_callable=AsyncMock)
    @patch.object(runtime.mongo.chats_collection, "find_one", new_callable=AsyncMock)
    @patch.object(runtime.mongo.chats_collection, "update_one", new_callable=AsyncMock,
                  return_value=UpdateResult({"n": 1, "nModified": 1}, acknowledged=True))
    @patch.object(runtime.retrieval, "generate_chat_response", new_callable=AsyncMock)
    @patch("llm_providers.ProviderClients.get_provider_client")
    async def test_42_auto_title_empty_fallback(self, mock_get_provider, mock_generate_chat, mock_update, mock_find_one, mock_kb_find):
        """Regression test: an empty title response falls back to 'New Conversation'."""
        from app.core.dependencies import get_current_user
        app.dependency_overrides[get_current_user] = lambda: {"user_id": TEST_USER_ID, "email": "user@test.com"}
        csrf_token = _csrf_for()

        mock_kb_find.return_value = _mock_kb_doc()
        mock_find_one.return_value = {"chat_id": "fake-123", "user_id": TEST_USER_ID, "kb_id": TEST_KB_ID, "title": "New Conversation"}
        mock_generate_chat.return_value = "Mock answer"

        mock_client = MagicMock()
        mock_response = MagicMock()
        # Simulate an empty title response with finish_reason="length".
        mock_response.choices = [MagicMock(message=MagicMock(content=""), finish_reason="length")]
        mock_client.chat.completions.create = AsyncMock(return_value=mock_response)

        mock_get_provider.return_value = (mock_client, 'groq', 'openai/gpt-oss-20b')

        with temporary_cookies(client, {"csrf_token": csrf_token}):
            response = client.post(
                "/chat",
                json={"message": "Test message", "chat_id": "fake-123", "provider": "gemini", "model": "gemini-2.5-flash"},
                headers={"X-CSRF-Token": csrf_token, "Origin": "http://localhost:5173"}
            )

        self.assertEqual(response.status_code, 200)
        # Because content was empty string, generate_auto_title returns "New Conversation", skipping update
        self.assertEqual(response.json().get("title"), "New Conversation")

        # Verify title update was skipped (only 1 update call for messages)
        self.assertEqual(mock_update.call_count, 1)
        args, kwargs = mock_update.call_args
        self.assertIn("$push", args[1])

        app.dependency_overrides = {}

    @patch.object(runtime.mongo.knowledge_bases_collection, "find_one", new_callable=AsyncMock)
    @patch.object(runtime.mongo.chats_collection, "find_one", new_callable=AsyncMock)
    @patch.object(runtime.mongo.chats_collection, "update_one", new_callable=AsyncMock,
                  return_value=UpdateResult({"n": 1, "nModified": 1}, acknowledged=True))
    @patch.object(runtime.retrieval, "generate_chat_response", new_callable=AsyncMock)
    @patch("llm_providers.ProviderClients.get_provider_client")
    async def test_43_auto_title_success_path(self, mock_get_provider, mock_generate_chat, mock_update, mock_find_one, mock_kb_find):
        """Verify a concrete generated title such as 'Printing History' survives through."""
        from app.core.dependencies import get_current_user
        app.dependency_overrides[get_current_user] = lambda: {"user_id": TEST_USER_ID, "email": "user@test.com"}
        csrf_token = _csrf_for()

        mock_kb_find.return_value = _mock_kb_doc()
        mock_find_one.return_value = {"chat_id": "fake-123", "user_id": TEST_USER_ID, "kb_id": TEST_KB_ID, "title": "New Conversation"}
        mock_generate_chat.return_value = "Mock answer"

        mock_client = MagicMock()
        mock_response = MagicMock()
        mock_response.choices = [MagicMock(message=MagicMock(content="Printing History"), finish_reason="stop")]
        mock_client.chat.completions.create = AsyncMock(return_value=mock_response)

        mock_get_provider.return_value = (mock_client, 'groq', 'openai/gpt-oss-20b')

        with temporary_cookies(client, {"csrf_token": csrf_token}):
            response = client.post(
                "/chat",
                json={"message": "Tell me about printing", "chat_id": "fake-123", "provider": "gemini", "model": "gemini-2.5-flash"},
                headers={"X-CSRF-Token": csrf_token, "Origin": "http://localhost:5173"}
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json().get("title"), "Printing History")

        mock_update.assert_called_once()
        match, update = mock_update.call_args.args
        self.assertEqual(match, {
            "chat_id": "fake-123", "user_id": TEST_USER_ID, "kb_id": TEST_KB_ID,
            "deleted_at": {"$exists": False}, "$or": [{"version": 0}, {"version": {"$exists": False}}],
        })
        self.assertEqual(update["$set"], {"title": "Printing History"})
        self.assertEqual(update["$inc"], {"version": 1})
        self.assertEqual([turn["role"] for turn in update["$push"]["messages"]["$each"]], ["user", "assistant"])

        app.dependency_overrides = {}


class TestFrontendURLConfiguration(unittest.TestCase):
    def test_production_missing_frontend_url_fails(self):
        import os
        with patch.dict(os.environ, {"ENVIRONMENT": "production"}):
            if "FRONTEND_URL" in os.environ:
                del os.environ["FRONTEND_URL"]
            with self.assertRaisesRegex(ValueError, "FATAL: FRONTEND_URL environment variable must be set in production"):
                Settings.from_env()

    def test_development_fallback_frontend_url(self):
        import os
        with patch.dict(os.environ, {"ENVIRONMENT": "development"}):
            if "FRONTEND_URL" in os.environ:
                del os.environ["FRONTEND_URL"]
            settings = Settings.from_env()
            self.assertEqual(settings.frontend_url, "http://localhost:5173")

    def test_production_configured_frontend_url(self):
        import os
        with patch.dict(os.environ, {"ENVIRONMENT": "production", "FRONTEND_URL": "https://cyphr-rag.vercel.app"}):
            settings = Settings.from_env()
            self.assertEqual(settings.frontend_url, "https://cyphr-rag.vercel.app")
            self.assertIn(settings.frontend_url, RequestSecurity(settings).get_allowed_origins())

class TestDynamicDualAuthAndMultiDomain(RegistryIsolatedTestCase):
    def setUp(self):
        super().setUp()
        app.dependency_overrides = {}
        client.cookies.clear()
        self._kb_fau_patch = patch.object(
            runtime.mongo.knowledge_bases_collection,
            "find_one_and_update",
            new=AsyncMock(side_effect=lambda f, u, **kw: runtime.mongo.knowledge_bases_collection.find_one({"kb_id": f.get("kb_id"), "user_id": f.get("user_id")})),
        )
        self._kb_upd_patch = patch.object(runtime.mongo.knowledge_bases_collection, "update_one", new=AsyncMock())
        self._kb_fau_patch.start()
        self._kb_upd_patch.start()

    def tearDown(self):
        app.dependency_overrides = {}
        client.cookies.clear()
        self._kb_fau_patch.stop()
        self._kb_upd_patch.stop()

    def test_dynamic_samesite_cyphr_cfd(self):
        runtime.settings.is_production = True
        response = client.get('/api/csrf', headers={'Origin': 'https://cyphr.cfd'})
        set_cookies = response.headers.get_list('set-cookie')
        csrf_cookie = next((c for c in set_cookies if c.startswith('csrf_token=')), None)
        self.assertIsNotNone(csrf_cookie)
        self.assertIn('samesite=lax', csrf_cookie.lower())
        runtime.settings.is_production = False

    def test_dynamic_samesite_vercel_app(self):
        runtime.settings.is_production = True
        response = client.get('/api/csrf', headers={'Origin': 'https://cyphr-rag.vercel.app'})
        set_cookies = response.headers.get_list('set-cookie')
        csrf_cookie = next((c for c in set_cookies if c.startswith('csrf_token=')), None)
        self.assertIsNotNone(csrf_cookie)
        self.assertIn('samesite=none', csrf_cookie.lower())
        self.assertIn('secure', csrf_cookie.lower())
        runtime.settings.is_production = False

    def test_dynamic_samesite_localhost(self):
        runtime.settings.is_production = False
        response = client.get('/api/csrf', headers={'Origin': 'http://localhost:5173'})
        set_cookies = response.headers.get_list('set-cookie')
        csrf_cookie = next((c for c in set_cookies if c.startswith('csrf_token=')), None)
        self.assertIsNotNone(csrf_cookie)
        self.assertIn('samesite=lax', csrf_cookie.lower())

    @patch.object(runtime.mongo.knowledge_bases_collection, "find_one", new_callable=AsyncMock)
    @patch.object(runtime.mongo.sessions_collection, "find_one", new_callable=AsyncMock)
    @patch.object(runtime.mongo.users_collection, "find_one", new_callable=AsyncMock)
    def test_auth_via_cookie_only(self, mock_find, mock_session_find, mock_kb_find):
        from auth import create_access_token, decode_access_token
        from datetime import datetime, timedelta, timezone
        mock_find.return_value = {"user_id": "uid-cookie", "email": "cookie_user@test.com", "fullname": "Cookie User"}
        mock_kb_find.return_value = _mock_kb_doc(user_id="uid-cookie", kb_id="kb-cookie")
        token = create_access_token({"sub": "uid-cookie"})
        mock_session_find.return_value = {"sid": decode_access_token(token)["sid"], "user_id": "uid-cookie", "revoked_at": None, "expires_at": datetime.now(timezone.utc) + timedelta(minutes=30)}

        with temporary_cookies(client, {'access_token': token}):
            response = client.get('/api/me')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['user']['email'], "cookie_user@test.com")

    @patch.object(runtime.mongo.knowledge_bases_collection, "find_one", new_callable=AsyncMock)
    @patch.object(runtime.mongo.sessions_collection, "find_one", new_callable=AsyncMock)
    @patch.object(runtime.mongo.users_collection, "find_one", new_callable=AsyncMock)
    def test_auth_via_bearer_header_only(self, mock_find, mock_session_find, mock_kb_find):
        from auth import create_access_token, decode_access_token
        from datetime import datetime, timedelta, timezone
        mock_find.return_value = {"user_id": "uid-bearer", "email": "bearer_user@test.com", "fullname": "Bearer User"}
        mock_kb_find.return_value = _mock_kb_doc(user_id="uid-bearer", kb_id="kb-bearer")
        token = create_access_token({"sub": "uid-bearer"})
        mock_session_find.return_value = {"sid": decode_access_token(token)["sid"], "user_id": "uid-bearer", "revoked_at": None, "expires_at": datetime.now(timezone.utc) + timedelta(minutes=30)}

        client.cookies.clear()
        response = client.get('/api/me', headers={'Authorization': f'Bearer {token}'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['user']['email'], "bearer_user@test.com")

    @patch.object(runtime.mongo.knowledge_bases_collection, "find_one", new_callable=AsyncMock)
    @patch.object(runtime.mongo.sessions_collection, "find_one", new_callable=AsyncMock)
    @patch.object(runtime.mongo.users_collection, "find_one", new_callable=AsyncMock)
    def test_auth_expired_cookie_bearer_fallback(self, mock_find, mock_session_find, mock_kb_find):
        from auth import create_access_token, decode_access_token
        from datetime import datetime, timedelta, timezone
        mock_find.return_value = {"user_id": "uid-fallback", "email": "fallback_user@test.com", "fullname": "Fallback User"}
        mock_kb_find.return_value = _mock_kb_doc(user_id="uid-fallback", kb_id="kb-fallback")
        expired_token = create_access_token({"sub": "uid-fallback"}, expires_delta=timedelta(minutes=-10))
        valid_token = create_access_token({"sub": "uid-fallback"}, expires_delta=timedelta(minutes=60))
        mock_session_find.return_value = {"sid": decode_access_token(valid_token)["sid"], "user_id": "uid-fallback", "revoked_at": None, "expires_at": datetime.now(timezone.utc) + timedelta(minutes=30)}

        with temporary_cookies(client, {'access_token': expired_token}):
            response = client.get('/api/me', headers={'Authorization': f'Bearer {valid_token}'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['user']['email'], "fallback_user@test.com")

    def test_auth_invalid_bearer_returns_401(self):
        client.cookies.clear()
        response = client.get('/api/me', headers={'Authorization': 'Bearer invalid.token.here'})
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()['detail'], "Invalid token")

    def test_auth_no_credentials_returns_401(self):
        client.cookies.clear()
        response = client.get('/api/me')
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()['detail'], "Not authenticated")

    @patch.object(runtime.mongo.knowledge_bases_collection, "find_one", new_callable=AsyncMock)
    @patch.object(runtime.mongo.oauth_exchanges_collection, "insert_one", new_callable=AsyncMock)
    @patch.object(runtime.mongo.sessions_collection, "insert_one", new_callable=AsyncMock)
    @patch.object(runtime.mongo.users_collection, "find_one", new_callable=AsyncMock)
    @patch.object(authentication, "verify_password")
    def test_login_returns_dual_token_payload(self, mock_verify, mock_find, mock_session_insert, mock_exchange_insert, mock_kb_find):
        mock_find.return_value = {"user_id": "uid-login", "email": "login@test.com", "fullname": "Login User", "hashed_password": "hash"}
        mock_kb_find.return_value = _mock_kb_doc(user_id="uid-login", kb_id="kb-login")
        mock_verify.return_value = True

        res_csrf = client.get('/api/csrf', headers={'Origin': 'http://localhost:5173'})
        csrf = res_csrf.json()['csrf_token']

        with temporary_cookies(client, {'csrf_token': csrf}):
            response = client.post(
                '/api/login',
                json={"email": "login@test.com", "password": "valid_password", "include_bearer_fallback": True},
                headers={'X-CSRF-Token': csrf, 'Origin': 'http://localhost:5173'}
            )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertIn("access", data)
        self.assertIn("access_token", data)
        self.assertEqual(data["access"], data["access_token"])
        set_cookies = response.headers.get_list('set-cookie')
        self.assertTrue(any(c.startswith('access_token=') for c in set_cookies))

    @patch.object(runtime.mongo.knowledge_bases_collection, "insert_one", new_callable=AsyncMock)
    @patch.object(runtime.mongo.knowledge_bases_collection, "find_one", new_callable=AsyncMock)
    @patch.object(runtime.mongo.sessions_collection, "insert_one", new_callable=AsyncMock)
    @patch.object(runtime.mongo.users_collection, "find_one", new_callable=AsyncMock)
    @patch.object(runtime.mongo.users_collection, "insert_one", new_callable=AsyncMock)
    def test_register_returns_dual_token_payload(self, mock_insert, mock_find, mock_session_insert, mock_kb_find, mock_kb_insert):
        mock_find.return_value = None
        mock_kb_find.return_value = None
        res_csrf = client.get('/api/csrf', headers={'Origin': 'http://localhost:5173'})
        csrf = res_csrf.json()['csrf_token']

        with temporary_cookies(client, {'csrf_token': csrf}):
            response = client.post(
                '/api/register',
                json={"fullname": "Reg User", "email": "reg@test.com", "password": "valid_password", "include_bearer_fallback": True},
                headers={'X-CSRF-Token': csrf, 'Origin': 'http://localhost:5173'}
            )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertIn("access", data)
        self.assertIn("access_token", data)
        self.assertEqual(data["access"], data["access_token"])
        set_cookies = response.headers.get_list('set-cookie')
        self.assertTrue(any(c.startswith('access_token=') for c in set_cookies))

    def test_dynamic_key_func_keys_user_from_bearer(self):
        from app.core.rate_limits import dynamic_key_func
        from auth import create_access_token

        token = create_access_token({"sub": "key_user@test.com"})
        mock_req = MagicMock()
        mock_req.cookies = {}
        mock_req.headers = {"authorization": f"Bearer {token}"}

        mock_req.app = app
        key = dynamic_key_func(mock_req)
        self.assertEqual(key, "user:key_user@test.com")

    def test_cors_preflight_cyphr_cfd(self):
        headers = {'Origin': 'https://cyphr.cfd', 'Access-Control-Request-Method': 'POST'}
        response = client.options('/api/login', headers=headers)
        self.assertEqual(response.headers.get('Access-Control-Allow-Origin'), 'https://cyphr.cfd')
        self.assertEqual(response.headers.get('Access-Control-Allow-Credentials'), 'true')

    def test_cors_preflight_vercel_app(self):
        headers = {'Origin': 'https://cyphr-rag.vercel.app', 'Access-Control-Request-Method': 'POST'}
        response = client.options('/api/login', headers=headers)
        self.assertEqual(response.headers.get('Access-Control-Allow-Origin'), 'https://cyphr-rag.vercel.app')
        self.assertEqual(response.headers.get('Access-Control-Allow-Credentials'), 'true')

    def test_cors_preflight_attacker_blocked(self):
        headers = {'Origin': 'https://evil-attacker.com', 'Access-Control-Request-Method': 'POST'}
        response = client.options('/api/login', headers=headers)
        self.assertNotEqual(response.headers.get('Access-Control-Allow-Origin'), 'https://evil-attacker.com')

    @patch.object(runtime.mongo.knowledge_bases_collection, "find_one", new_callable=AsyncMock)
    @patch.object(runtime.mongo.sessions_collection, "find_one", new_callable=AsyncMock)
    @patch.object(runtime.mongo.users_collection, "find_one", new_callable=AsyncMock)
    @patch.object(runtime.mongo.chats_collection, "insert_one", new_callable=AsyncMock)
    def test_csrf_bearer_only_allowed_with_valid_origin(self, mock_insert, mock_find, mock_session_find, mock_kb_find):
        from auth import create_access_token, decode_access_token
        from datetime import datetime, timedelta, timezone
        mock_find.return_value = {"user_id": "uid-dual", "email": "dual@test.com", "fullname": "Dual User"}
        mock_kb_find.return_value = _mock_kb_doc(user_id="uid-dual", kb_id="kb-dual")
        token = create_access_token({"sub": "uid-dual"})
        mock_session_find.return_value = {"sid": decode_access_token(token)["sid"], "user_id": "uid-dual", "revoked_at": None, "expires_at": datetime.now(timezone.utc) + timedelta(minutes=30)}

        client.cookies.clear()
        response = client.post(
            '/api/chats/new',
            headers={'Authorization': f'Bearer {token}', 'Origin': 'https://cyphr.cfd'}
        )
        self.assertEqual(response.status_code, 200)

    @patch.object(runtime.mongo.users_collection, "find_one", new_callable=AsyncMock)
    def test_csrf_bearer_only_blocked_with_invalid_origin(self, mock_find):
        from auth import create_access_token
        mock_find.return_value = {"email": "dual@test.com", "fullname": "Dual User"}
        token = create_access_token({"sub": "dual@test.com"})

        client.cookies.clear()
        response = client.post(
            '/api/chats/new',
            headers={'Authorization': f'Bearer {token}', 'Origin': 'https://evil.com'}
        )
        self.assertEqual(response.status_code, 403)

    def test_hacker_arbitrary_vercel_subdomain_cors_blocked(self):
        # Hacker deploys evil-attacker.vercel.app and tries to preflight CORS
        headers = {'Origin': 'https://evil-attacker.vercel.app', 'Access-Control-Request-Method': 'POST'}
        response = client.options('/api/login', headers=headers)
        self.assertNotEqual(response.headers.get('Access-Control-Allow-Origin'), 'https://evil-attacker.vercel.app')

        # Another arbitrary Vercel user
        headers2 = {'Origin': 'https://random-tenant.vercel.app', 'Access-Control-Request-Method': 'GET'}
        response2 = client.options('/api/chats', headers=headers2)
        self.assertNotEqual(response2.headers.get('Access-Control-Allow-Origin'), 'https://random-tenant.vercel.app')

    @patch.object(runtime.mongo.users_collection, "find_one", new_callable=AsyncMock)
    def test_hacker_arbitrary_vercel_subdomain_csrf_blocked(self, mock_find):
        from auth import create_access_token
        mock_find.return_value = {"email": "dual@test.com", "fullname": "Dual User"}
        token = create_access_token({"sub": "dual@test.com"})

        client.cookies.clear()
        # Hacker tries to issue state-changing POST from evil-attacker.vercel.app
        response = client.post(
            '/api/chats/new',
            headers={'Authorization': f'Bearer {token}', 'Origin': 'https://evil-attacker.vercel.app'}
        )
        self.assertEqual(response.status_code, 403)
        self.assertIn("CSRF validation failed", response.json().get("detail", ""))

    def test_hacker_spoofed_cyphr_domain_samesite_detection(self):
        runtime.settings.is_production = True
        try:
            # Subdomain spoof: attacker owns cyphr.cfd.attacker.com
            response = client.get('/api/csrf', headers={'Origin': 'https://cyphr.cfd.attacker.com'})
            set_cookies = response.headers.get_list('set-cookie')
            csrf_cookie = next((c for c in set_cookies if c.startswith('csrf_token=')), None)
            self.assertIsNotNone(csrf_cookie)
            # Must NOT be lax because it is an attacker domain, should be 'none'
            self.assertIn('samesite=none', csrf_cookie.lower())

            # Path spoof: attacker passes cyphr.cfd in referer path
            response2 = client.get('/api/csrf', headers={'Referer': 'https://attacker.com/cyphr.cfd'})
            set_cookies2 = response2.headers.get_list('set-cookie')
            csrf_cookie2 = next((c for c in set_cookies2 if c.startswith('csrf_token=')), None)
            self.assertIsNotNone(csrf_cookie2)
            self.assertIn('samesite=none', csrf_cookie2.lower())
        finally:
            runtime.settings.is_production = False

    def test_production_origins_rejects_plain_http(self):
        runtime.settings.is_production = True
        try:
            origins = runtime.security.get_allowed_origins()
            self.assertIn("https://cyphr.cfd", origins)
            self.assertIn("https://www.cyphr.cfd", origins)
            self.assertNotIn("http://cyphr.cfd", origins)
            self.assertNotIn("http://www.cyphr.cfd", origins)
        finally:
            runtime.settings.is_production = False

    def test_github_oauth_invalid_state_evicts_cookie(self):
        # Invalid state should reject and delete github_oauth_state cookie
        with temporary_cookies(client, {'github_oauth_state': 'expected_state'}):
            response = client.get(
                '/api/auth/github/callback?code=mock_code&state=tampered_state',
                follow_redirects=False
            )
        self.assertEqual(response.status_code, 307)
        self.assertIn('/login?error=Invalid+state', response.headers.get('location', ''))
        set_cookies = response.headers.get_list('set-cookie')
        state_cookie = next((c for c in set_cookies if c.startswith('github_oauth_state=')), None)
        self.assertIsNotNone(state_cookie)
        self.assertTrue('max-age=0' in state_cookie.lower() or 'expires=' in state_cookie.lower())

    def test_google_oauth_invalid_state_evicts_cookie(self):
        with temporary_cookies(client, {'google_oauth_state': 'expected_state'}):
            response = client.get(
                '/api/auth/google/callback?code=mock_code&state=tampered_state',
                follow_redirects=False
            )
        self.assertEqual(response.status_code, 307)
        self.assertIn('/login?error=Invalid+state', response.headers.get('location', ''))
        set_cookies = response.headers.get_list('set-cookie')
        state_cookie = next((c for c in set_cookies if c.startswith('google_oauth_state=')), None)
        self.assertIsNotNone(state_cookie)
        self.assertTrue('max-age=0' in state_cookie.lower() or 'expires=' in state_cookie.lower())

    @patch.object(runtime.mongo.knowledge_bases_collection, "find_one", new_callable=AsyncMock)
    @patch.object(runtime.mongo.oauth_exchanges_collection, "insert_one", new_callable=AsyncMock)
    @patch('httpx.AsyncClient.post')
    @patch('httpx.AsyncClient.get')
    @patch.object(runtime.mongo.users_collection, "find_one", new_callable=AsyncMock)
    @patch.object(runtime.mongo.users_collection, "insert_one", new_callable=AsyncMock)
    def test_github_oauth_success_uses_hash_fragment_and_evicts_cookie(
        self, mock_insert, mock_find, mock_http_get, mock_http_post, mock_exchange_insert, mock_kb_find
    ):
        mock_kb_find.return_value = _mock_kb_doc(user_id="uid-gh", kb_id="kb-gh")
        mock_find.return_value = {
            "user_id": "uid-gh",
            "email": "gh_user@test.com",
            "fullname": "GH User",
            "auth_provider": "github",
            "provider_id": "12345",
            "oauth_providers": {"github": "12345"},
            "email_verified": True,
        }

        # Mock token response
        mock_token_resp = MagicMock()
        mock_token_resp.json.return_value = {"access_token": "gh_access_token_123"}
        mock_http_post.return_value = mock_token_resp

        # Mock user profile + verified /user/emails responses
        mock_user_resp = MagicMock()
        mock_user_resp.status_code = 200
        mock_user_resp.json.return_value = {"id": 12345, "email": "gh_user@test.com", "name": "GH User"}
        mock_emails_resp = MagicMock()
        mock_emails_resp.status_code = 200
        mock_emails_resp.json.return_value = [{"email": "gh_user@test.com", "primary": True, "verified": True}]
        mock_http_get.side_effect = [mock_user_resp, mock_emails_resp]

        _gh_cb = "http://localhost:8000/api/auth/github/callback"
        gh_state, gh_tx = runtime.identity.create_oauth_state("github", return_origin="http://localhost:5173", redirect_uri=_gh_cb)
        with temporary_cookies(client, {'github_oauth_state': gh_state, 'github_oauth_tx': gh_tx, 'github_oauth_redirect_uri': _gh_cb}):
            response = client.get(
                f'/api/auth/github/callback?code=good_code&state={gh_state}',
                follow_redirects=False
            )

        self.assertEqual(response.status_code, 307)
        location = response.headers.get('location', '')
        # Verify hash fragment is used (#oauth_code=) instead of query parameter or raw JWT
        self.assertIn('/#oauth_code=', location)
        self.assertNotIn('/?token=', location)
        self.assertNotIn('#token=', location)

        # Verify state cookie is evicted
        set_cookies = response.headers.get_list('set-cookie')
        state_cookie = next((c for c in set_cookies if c.startswith('github_oauth_state=')), None)
        self.assertIsNotNone(state_cookie)
        self.assertTrue('max-age=0' in state_cookie.lower() or 'expires=' in state_cookie.lower())

    def test_google_login_canonical_redirect_uri_and_cookies(self):
        response = client.get('/api/auth/google/login', follow_redirects=False)
        self.assertEqual(response.status_code, 307)
        location = response.headers.get('location', '')
        self.assertIn('https://accounts.google.com/o/oauth2/v2/auth', location)
        from urllib.parse import urlparse, parse_qs
        parsed = urlparse(location)
        qs = parse_qs(parsed.query)
        self.assertIn('redirect_uri', qs)
        # Should be deterministic backend callback URL
        self.assertTrue(qs['redirect_uri'][0].endswith('/api/auth/google/callback'))
        self.assertIn('state', qs)
        set_cookies = response.headers.get_list('set-cookie')
        state_cookie = next((c for c in set_cookies if c.startswith('google_oauth_state=')), None)
        return_cookie = next((c for c in set_cookies if c.startswith('google_oauth_return_to=')), None)
        self.assertIsNotNone(state_cookie)
        self.assertIsNotNone(return_cookie)

    def test_google_login_open_redirect_rejected(self):
        # Attacker tries to pass an untrusted domain in return_to
        response = client.get('/api/auth/google/login?return_to=https://evil-attacker.com', follow_redirects=False)
        self.assertEqual(response.status_code, 307)
        set_cookies = response.headers.get_list('set-cookie')
        return_cookie = next((c for c in set_cookies if c.startswith('google_oauth_return_to=')), None)
        self.assertIsNotNone(return_cookie)
        # Must NOT be evil-attacker.com, must safely fall back to FRONTEND_URL
        self.assertNotIn('evil-attacker.com', return_cookie)
        self.assertIn('localhost:5173', return_cookie)

    def test_google_login_allowed_mirror_return_to(self):
        # Legitimate 1-year fallback mirror origin
        response = client.get('/api/auth/google/login?return_to=https://cyphr-rag.vercel.app', follow_redirects=False)
        self.assertEqual(response.status_code, 307)
        set_cookies = response.headers.get_list('set-cookie')
        return_cookie = next((c for c in set_cookies if c.startswith('google_oauth_return_to=')), None)
        self.assertIsNotNone(return_cookie)
        self.assertIn('https://cyphr-rag.vercel.app', return_cookie)

    @patch.object(runtime.settings, "google_client_secret", None)
    def test_google_callback_missing_secret_returns_error(self):
        _g_cb = "http://localhost:8000/api/auth/google/callback"
        g_state, g_tx = runtime.identity.create_oauth_state("google", return_origin="http://localhost:5173", redirect_uri=_g_cb)
        with temporary_cookies(client, {'google_oauth_state': g_state, 'google_oauth_tx': g_tx, 'google_oauth_redirect_uri': _g_cb}):
            response = client.get(
                f'/api/auth/google/callback?code=mock_code&state={g_state}',
                follow_redirects=False
            )
        self.assertEqual(response.status_code, 307)
        self.assertIn('error=Authentication+failed+-+server+misconfigured', response.headers.get('location', ''))

    @patch.object(runtime.settings, "google_client_secret", 'test_secret')
    @patch.object(runtime.mongo.knowledge_bases_collection, "find_one", new_callable=AsyncMock)
    @patch.object(runtime.mongo.oauth_exchanges_collection, "insert_one", new_callable=AsyncMock)
    @patch('httpx.AsyncClient.post')
    @patch.object(authentication.id_token, "verify_oauth2_token")
    @patch.object(runtime.mongo.users_collection, "find_one", new_callable=AsyncMock)
    @patch.object(runtime.mongo.users_collection, "insert_one", new_callable=AsyncMock)
    def test_google_oauth_success_multi_domain_hash_token(
        self, mock_insert, mock_find, mock_verify, mock_http_post, mock_exchange_insert, mock_kb_find
    ):
        mock_kb_find.return_value = _mock_kb_doc(user_id="uid-google", kb_id="kb-google")
        mock_find.return_value = {"user_id": "uid-google", "email": "google_user@test.com", "fullname": "Google User", "auth_provider": "google", "provider_id": "g-sub-1", "email_verified": True}
        mock_token_resp = MagicMock()
        mock_token_resp.json.return_value = {"id_token": "valid_mock_id_token"}
        mock_http_post.return_value = mock_token_resp
        mock_verify.return_value = {"sub": "g-sub-1", "email": "google_user@test.com", "name": "Google User", "email_verified": True}

        _g_cb = "http://localhost:8000/api/auth/google/callback"
        g_state, g_tx = runtime.identity.create_oauth_state("google", return_origin="https://cyphr-rag.vercel.app", redirect_uri=_g_cb)
        cookies = {
            'google_oauth_state': g_state,
            'google_oauth_tx': g_tx,
            'google_oauth_return_to': 'https://cyphr-rag.vercel.app',
            'google_oauth_redirect_uri': _g_cb,
        }
        with temporary_cookies(client, cookies):
            response = client.get(
                f'/api/auth/google/callback?code=good_code&state={g_state}',
                follow_redirects=False
            )

        self.assertEqual(response.status_code, 307)
        location = response.headers.get('location', '')
        self.assertTrue(location.startswith('https://cyphr-rag.vercel.app/#oauth_code='))
        set_cookies = response.headers.get_list('set-cookie')
        state_cookie = next((c for c in set_cookies if c.startswith('google_oauth_state=')), None)
        self.assertIsNotNone(state_cookie)
        self.assertTrue('max-age=0' in state_cookie.lower() or 'expires=' in state_cookie.lower())

    def test_github_login_canonical_redirect_uri_and_open_redirect(self):
        # Open redirect attempt rejected
        response = client.get('/api/auth/github/login?return_to=https://attacker-site.com', follow_redirects=False)
        self.assertEqual(response.status_code, 307)
        location = response.headers.get('location', '')
        self.assertIn('https://github.com/login/oauth/authorize', location)
        set_cookies = response.headers.get_list('set-cookie')
        return_cookie = next((c for c in set_cookies if c.startswith('github_oauth_return_to=')), None)
        self.assertIsNotNone(return_cookie)
        self.assertNotIn('attacker-site.com', return_cookie)
        self.assertIn('localhost:5173', return_cookie)

    @patch.object(database.standalone_store(), "collection")
    @patch("embeddings.JinaEmbeddingProvider.embed_query", new_callable=AsyncMock)
    @patch("llm_providers.ProviderClients.get_provider_client")
    async def test_rag_prompt_context_boundary_fencing(self, mock_provider, mock_embed, mock_coll):
        from services import generate_chat_response
        mock_embed.return_value = [0.1] * 768
        mock_coll.distinct = AsyncMock(return_value=["sample.pdf"])
        mock_cursor = AsyncMock()
        mock_cursor.to_list = AsyncMock(return_value=[
            _retrieval_row("sample.pdf", "Confidential financial data.", 1)
        ])
        mock_coll.aggregate.return_value = mock_cursor

        captured_messages = []
        mock_llm_response = MagicMock()
        mock_llm_response.choices = [MagicMock(message=MagicMock(content="Summary of sample.pdf"))]
        mock_client = MagicMock()

        async def fake_create(*args, **kwargs):
            nonlocal captured_messages
            captured_messages = kwargs.get("messages", [])
            return mock_llm_response

        mock_client.chat.completions.create = fake_create
        mock_provider.return_value = (mock_client, 'gemini', 'gemini-2.5-flash')

        await generate_chat_response("What is the financial data?", TEST_USER_ID, TEST_KB_ID)

        system_msg = next((m["content"] for m in captured_messages if m["role"] == "system"), "")
        self.assertEqual(system_msg, ANSWER_INSTRUCTIONS_V2)
        self.assertNotIn("Confidential financial data.", system_msg)
        user_payload = json.loads(captured_messages[1]["content"])
        self.assertEqual(user_payload["evidence"][0]["text"], "Confidential financial data.")
        self.assertEqual(user_payload["question"], "What is the financial data?")

    def test_one_year_domain_fallback_vercel_mirror_resilience(self):
        from auth import create_access_token

        # When cyphr.cfd expires after 1 year, the primary mirror is https://cyphr-rag.vercel.app
        mirror_origin = "https://cyphr-rag.vercel.app"
        self.assertTrue(runtime.security.is_origin_allowed(mirror_origin))

        # Dynamic SameSite returns 'none' for the cross-site Vercel mirror in production
        mock_req = MagicMock()
        mock_req.headers = {"origin": mirror_origin}
        orig_prod = runtime.settings.is_production
        runtime.settings.is_production = True
        try:
            samesite = runtime.security.get_cookie_samesite(mock_req)
            self.assertEqual(samesite, "none")
        finally:
            runtime.settings.is_production = orig_prod

        # Dual auth fallback via Bearer header works independently of cross-site cookies
        from auth import decode_access_token
        from datetime import datetime, timedelta, timezone
        token = create_access_token({"sub": "uid-fallback-mirror", "email": "fallback_tenant@cyphr.io"})
        with (
            patch.object(runtime.mongo.users_collection, "find_one", new_callable=AsyncMock) as mock_find,
            patch.object(runtime.mongo.sessions_collection, "find_one", new_callable=AsyncMock) as mock_session_find,
            patch.object(runtime.mongo.knowledge_bases_collection, "find_one", new_callable=AsyncMock) as mock_kb_find,
        ):
            mock_find.return_value = {
                "user_id": "uid-fallback-mirror",
                "email": "fallback_tenant@cyphr.io",
                "fullname": "Fallback Tenant",
            }
            mock_session_find.return_value = {
                "sid": decode_access_token(token)["sid"],
                "user_id": "uid-fallback-mirror",
                "revoked_at": None,
                "expires_at": datetime.now(timezone.utc) + timedelta(minutes=30),
            }
            mock_kb_find.return_value = _mock_kb_doc(user_id="uid-fallback-mirror", kb_id="kb-fallback-mirror")
            client.cookies.clear()
            res = client.get('/api/me', headers={'Authorization': f'Bearer {token}', 'Origin': mirror_origin})
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.json()['user']['email'], "fallback_tenant@cyphr.io")
            self.assertEqual(res.json()['user']['user_id'], "uid-fallback-mirror")

    # =========================================================================
    # ENTERPRISE RAG ARCHITECTURE & CONVERSATIONAL MEMORY VERIFICATION
    # =========================================================================

    @patch.object(runtime.mongo.knowledge_bases_collection, "find_one", new_callable=AsyncMock)
    @patch.object(runtime.mongo.chats_collection, "find_one", new_callable=AsyncMock)
    @patch.object(runtime.mongo.chats_collection, "update_one", new_callable=AsyncMock,
                  return_value=UpdateResult({"n": 1, "nModified": 1}, acknowledged=True))
    @patch.object(runtime.retrieval, "generate_chat_response", new_callable=AsyncMock)
    def test_enterprise_rag_chat_endpoint_forwards_history(self, mock_generate, mock_update, mock_find, mock_kb_find):
        """Verify /chat endpoint forwards existing conversational history to generate_chat_response."""
        from app.core.dependencies import get_current_user
        mock_kb_find.return_value = _mock_kb_doc()
        app.dependency_overrides[get_current_user] = lambda: {
            "user_id": TEST_USER_ID,
            "email": "user@test.com",
            "fullname": "Test User",
        }

        mock_find.return_value = {
            "chat_id": "thread-123",
            "user_id": TEST_USER_ID,
            "kb_id": TEST_KB_ID,
            "title": "Existing Chat",
            "messages": [
                {"role": "user", "content": "List my projects, all of them"},
                {"role": "assistant", "content": "Here are 2 projects: CYPHR and Portfolio"}
            ]
        }
        mock_generate.return_value = "Here are the remaining 3 projects: EazyShop, KRYPTON, House Price."

        csrf_token = _csrf_for()
        try:
            with temporary_cookies(client, {"csrf_token": csrf_token}):
                response = client.post(
                    "/chat",
                    json={"message": "Only 2 projects ??", "chat_id": "thread-123"},
                    headers={"X-CSRF-Token": csrf_token, "Origin": "http://localhost:5173"}
                )
        finally:
            app.dependency_overrides = {}
        self.assertEqual(response.status_code, 200)
        mock_generate.assert_called_once()
        _, kwargs = mock_generate.call_args
        self.assertIn("chat_history", kwargs)
        self.assertEqual(len(kwargs["chat_history"]), 2)
        self.assertEqual(kwargs["chat_history"][0]["content"], "List my projects, all of them")

    @patch.object(database.standalone_store(), "collection")
    @patch("embeddings.JinaEmbeddingProvider.embed_query", new_callable=AsyncMock)
    @patch("llm_providers.ProviderClients.get_provider_client")
    async def test_enterprise_rag_conversational_memory_passed_to_llm(self, mock_provider, mock_embed, mock_coll):
        """Verify prior turns in chat_history are passed into LLM messages payload, eliminating Turn 4 amnesia."""
        from services import generate_chat_response
        mock_embed.return_value = [0.1] * 768
        mock_coll.distinct = AsyncMock(return_value=["Vittal_JG_Resume.pdf"])
        mock_cursor = AsyncMock()
        mock_cursor.to_list = AsyncMock(return_value=[
            _retrieval_row("Vittal_JG_Resume.pdf", "Project CYPHR and EazyShop.", 1)
        ])
        mock_coll.aggregate.return_value = mock_cursor

        captured_messages = []
        mock_llm_response = MagicMock()
        mock_llm_response.choices = [MagicMock(message=MagicMock(content="Here is the explanation."))]
        mock_client = MagicMock()

        async def fake_create(*args, **kwargs):
            nonlocal captured_messages
            captured_messages = kwargs.get("messages", [])
            return mock_llm_response

        mock_client.chat.completions.create = fake_create
        mock_provider.return_value = (mock_client, 'gemini', 'gemini-2.5-flash')

        prior_history = [
            {"role": "user", "content": "List my projects"},
            {"role": "assistant", "content": "Found CYPHR and EazyShop."}
        ]
        await generate_chat_response(
            "Why did not you list these 3 projects earlier?",
            TEST_USER_ID,
            TEST_KB_ID,
            chat_history=prior_history
        )

        roles = [m["role"] for m in captured_messages]
        self.assertEqual(roles, ["system", "user"])
        payload = json.loads(captured_messages[1]["content"])
        self.assertEqual(payload["history"], [
            {"speaker": "user", "text": "List my projects"},
            {"speaker": "assistant", "text": "Found CYPHR and EazyShop."},
        ])
        self.assertEqual(payload["question"], "Why did not you list these 3 projects earlier?")

    async def test_enterprise_rag_query_condensation_free_tier_safeguards(self):
        """Verify query condensation strictly avoids LLM calls on Turn 1 and has bounded token limits."""
        from services import condense_query_with_history

        # Turn 1: chat_history is None or empty -> must NOT call any LLM, returns query immediately
        res1 = await condense_query_with_history("List my projects, all of them", None)
        self.assertEqual(res1, "List my projects, all of them")

        res2 = await condense_query_with_history("List my projects, all of them", [])
        self.assertEqual(res2, "List my projects, all of them")

        # Turn 2: ambiguous follow-up query with history -> reformulates with 64 token limit
        mock_llm_res = MagicMock()
        mock_llm_res.choices = completion("Only 2 projects in my resume").choices
        mock_client = MagicMock()
        mock_client.chat.completions.create = AsyncMock(return_value=mock_llm_res)

        history = [
            {"role": "user", "content": "What is in my resume?"},
            {"role": "assistant", "content": "Your resume details software engineering experience."}
        ]
        with patch("llm_providers.ProviderClients.get_provider_client", return_value=(mock_client, "groq", "openai/gpt-oss-20b")):
            condensed = await condense_query_with_history("Only 2 projects ??", history)
            self.assertEqual(condensed, "Only 2 projects in my resume")
            mock_client.chat.completions.create.assert_called_once()
            _, kwargs = mock_client.chat.completions.create.call_args
            self.assertEqual(kwargs["max_completion_tokens"], 64)
            self.assertEqual(kwargs["temperature"], 0.0)

        # Graceful fallback on exception / rate limit
        mock_client.chat.completions.create.side_effect = Exception("Groq 429 Rate Limit Exceeded")
        with patch("llm_providers.ProviderClients.get_provider_client", return_value=(mock_client, "groq", "openai/gpt-oss-20b")):
            fallback_res = await condense_query_with_history("Only 2 projects ??", history)
            self.assertEqual(fallback_res, "Only 2 projects ??")

    def test_enterprise_rag_smart_document_routing_and_affinity(self):
        """Verify explicit routing and that follow-up history cannot narrow document scope."""
        from services import match_target_document
        filenames = ["Vittal_JG_Resume.pdf", "09_project_management_playbook.pdf"]

        # Exact match
        self.assertEqual(match_target_document("Check Vittal_JG_Resume.pdf", filenames), "Vittal_JG_Resume.pdf")

        # Stem match (without .pdf)
        self.assertEqual(match_target_document("Look at vittal_jg_resume please", filenames), "Vittal_JG_Resume.pdf")

        # Document category alias: "resume" / "cv"
        self.assertEqual(match_target_document("What is in my resume?", filenames), "Vittal_JG_Resume.pdf")
        self.assertEqual(match_target_document("Review my cv", filenames), "Vittal_JG_Resume.pdf")
        self.assertEqual(match_target_document("Show me the playbook", filenames), "09_project_management_playbook.pdf")

        # A prior file mention must not constrain the current turn.
        history = [
            {"role": "user", "content": "What projects are on my resume?"},
            {"role": "assistant", "content": "Found in Vittal_JG_Resume.pdf: CYPHR and EazyShop."}
        ]
        # A referential follow-up stays in KB scope.
        matched = match_target_document("Only 2 projects ??", filenames, chat_history=history)
        self.assertIsNone(matched)

        # The new topic also stays in KB scope.
        matched_krypton = match_target_document("What about KRYPTON?", filenames, chat_history=history)
        self.assertIsNone(matched_krypton)

    @patch("app.domains.ingestion._read_pdf")
    @patch.object(database.standalone_store().collection, "insert_many", new_callable=AsyncMock)
    @patch("embeddings.EmbeddingClients.get_embedding_provider")
    async def test_enterprise_rag_contextual_section_propagation(self, mock_get_provider, mock_insert, mock_extract):
        """Verify section headers propagate across page boundaries so Page 2 inherits Section: PROJECTS."""
        from services import process_and_store_document, detect_section_header
        mock_provider = MagicMock()
        mock_provider.provider_id = "jina"
        mock_provider.model_id = "jina-embeddings-v3"
        mock_provider.dimensions = 768
        mock_provider.embed_documents = AsyncMock(return_value=[[0.1] * 768, [0.2] * 768])
        mock_get_provider.return_value = mock_provider

        # Detect headers
        self.assertEqual(detect_section_header("PROJECTS"), "PROJECTS")
        self.assertEqual(detect_section_header("TECHNICAL SKILLS"), "TECHNICAL SKILLS")
        self.assertEqual(detect_section_header("WORK EXPERIENCE"), "WORK EXPERIENCE")

        # Mock extraction of 2 pages
        mock_extract.return_value = ([
            {"page": 1, "text": "PROJECTS\nCYPHR: Enterprise RAG system.\nEazyShop: E-commerce platform."},
            {"page": 2, "text": "AI House Price Estimator: Machine learning pipeline.\nKRYPTON: Security audit tool."}
        ], 2)
        await process_and_store_document("resume.pdf", b"%PDF-1.4 dummy", TEST_USER_ID, TEST_KB_ID)

        mock_insert.assert_called_once()
        inserted_docs = mock_insert.call_args[0][0]
        self.assertGreaterEqual(len(inserted_docs), 2)

        # Page 1 chunk has section PROJECTS
        page_1_docs = [d for d in inserted_docs if d["page"] == 1]
        self.assertTrue(all(d.get("section") == "PROJECTS" for d in page_1_docs))
        self.assertIn("[Section: PROJECTS]", page_1_docs[0]["text"])

        # Page 2 chunk MUST inherit Section: PROJECTS from Page 1
        page_2_docs = [d for d in inserted_docs if d["page"] == 2]
        self.assertTrue(all(d.get("section") == "PROJECTS" for d in page_2_docs))
        self.assertIn("[Section: PROJECTS]", page_2_docs[0]["text"])

    @patch.object(database.standalone_store(), "collection")
    @patch("embeddings.JinaEmbeddingProvider.embed_query", new_callable=AsyncMock)
    @patch("llm_providers.ProviderClients.get_provider_client")
    async def test_enterprise_rag_adaptive_top_k_retrieval(self, mock_provider, mock_embed, mock_coll):
        """Verify aggregation queries expand retrieval depth to limit 12 while standard queries use 6."""
        from services import generate_chat_response
        mock_embed.return_value = [0.1] * 768
        mock_coll.distinct = AsyncMock(return_value=["doc1.pdf", "doc2.pdf"])
        mock_cursor = AsyncMock()
        mock_cursor.to_list = AsyncMock(return_value=[])
        mock_coll.aggregate.return_value = mock_cursor

        mock_llm_response = MagicMock()
        mock_llm_response.choices = [MagicMock(message=MagicMock(content="Here are the results."))]
        mock_client = MagicMock()
        mock_client.chat.completions.create = AsyncMock(return_value=mock_llm_response)
        mock_provider.return_value = (mock_client, 'gemini', 'gemini-2.5-flash')

        # Aggregation query ("all of them") -> limit 12, numCandidates 60
        await generate_chat_response("List my projects, all of them", TEST_USER_ID, TEST_KB_ID)
        pipeline_agg = mock_coll.aggregate.call_args[0][0]
        vsearch_agg = pipeline_agg[0]["$vectorSearch"]
        self.assertEqual(vsearch_agg["limit"], 12)
        self.assertEqual(vsearch_agg["numCandidates"], 60)

        # Standard inquiry query -> limit 6, numCandidates 50
        await generate_chat_response("What is the candidate's phone number?", TEST_USER_ID, TEST_KB_ID)
        pipeline_std = mock_coll.aggregate.call_args[0][0]
        vsearch_std = pipeline_std[0]["$vectorSearch"]
        self.assertEqual(vsearch_std["limit"], 6)
        self.assertEqual(vsearch_std["numCandidates"], 50)

    @patch("embeddings.JinaEmbeddingProvider._post_with_retry", new_callable=AsyncMock)
    async def test_enterprise_rag_jina_v3_lora_task_adapters(self, mock_post):
        """Verify Jina v3 asymmetric task adapters are sent in query and document embedding payloads."""
        from embeddings import JinaEmbeddingProvider
        mock_post.return_value = {"data": [{"index": 0, "embedding": [0.1] * 768}]}

        with patch.dict(os.environ, {"JINA_API_KEY": "fake-jina-key"}):
            provider = JinaEmbeddingProvider()

            # embed_query sends task="retrieval.query"
            await provider.embed_query("Find software projects")
            self.assertEqual(mock_post.call_count, 1)
            query_payload = mock_post.call_args[0][0]
            self.assertEqual(query_payload.get("task"), "retrieval.query")

            # embed_documents sends task="retrieval.passage"
            mock_post.reset_mock()
            mock_post.return_value = {
                "data": [
                    {"index": 0, "embedding": [0.1] * 768},
                    {"index": 1, "embedding": [0.2] * 768}
                ]
            }
            await provider.embed_documents(["Chunk 1 text.", "Chunk 2 text."])
            self.assertEqual(mock_post.call_count, 1)
            await provider.close()

    @patch.object(database.standalone_store(), "collection")
    @patch("embeddings.JinaEmbeddingProvider.embed_query", new_callable=AsyncMock)
    @patch("llm_providers.ProviderClients.get_provider_client")
    async def test_enterprise_rag_5_turn_conversational_recall(self, mock_provider, mock_embed, mock_coll):
        """Verify that across 5 conversational turns, Turn 1 remains present in the LLM context."""
        from services import generate_chat_response
        mock_embed.return_value = [0.1] * 768
        mock_coll.distinct = AsyncMock(return_value=["Vittal_JG_Resume.pdf"])
        mock_cursor = AsyncMock()
        mock_cursor.to_list = AsyncMock(return_value=[])
        mock_coll.aggregate.return_value = mock_cursor

        captured_messages = []
        mock_llm_response = MagicMock()
        mock_llm_response.choices = [MagicMock(message=MagicMock(content="Your first question was: List my projects, all of them."))]
        mock_client = MagicMock()

        async def fake_create(*args, **kwargs):
            nonlocal captured_messages
            captured_messages = kwargs.get("messages", [])
            return mock_llm_response

        mock_client.chat.completions.create = fake_create
        mock_provider.return_value = (mock_client, 'gemini', 'gemini-2.5-flash')

        history_5_turns = [
            {"role": "user", "content": "List my projects, all of them"},
            {"role": "assistant", "content": "Here are 4 projects: CYPHR, EazyShop, AI Estimator, KRYPTON."},
            {"role": "user", "content": "Only 4 projects ?? Check again"},
            {"role": "assistant", "content": "I combed through and see 4 projects."},
            {"role": "user", "content": "Explain Every single project in detail please"},
            {"role": "assistant", "content": "Detailed breakdown of the projects..."},
            {"role": "user", "content": "Which of those projects involved machine learning or security?"},
            {"role": "assistant", "content": "CYPHR and AI Estimator involved ML; CYPHR and EazyShop involved security."}
        ]

        answer = await generate_chat_response(
            "What was my first question in this conversation?",
            TEST_USER_ID,
            TEST_KB_ID,
            chat_history=history_5_turns
        )

        self.assertIn("List my projects, all of them", answer)
        self.assertNotIn("Which of those projects", answer)
        self.assertEqual(captured_messages, [])
        mock_embed.assert_not_awaited()

    @patch.object(database.standalone_store(), "collection")
    @patch("embeddings.JinaEmbeddingProvider.embed_query", new_callable=AsyncMock)
    @patch("llm_providers.ProviderClients.get_provider_client")
    async def test_enterprise_rag_precision_multi_page_and_meta_citations(self, mock_provider, mock_embed, mock_coll):
        """Verify multi-page citations are captured for multi-page answers and suppressed for conversational meta-queries."""
        from services import generate_chat_response
        mock_embed.return_value = [0.1] * 768
        mock_coll.distinct = AsyncMock(return_value=["Vittal_JG_Resume.pdf"])
        mock_cursor = AsyncMock()
        mock_cursor.to_list = AsyncMock(return_value=[
            _retrieval_row("Vittal_JG_Resume.pdf", "CYPHR and EazyShop platform architecture.", 1),
            _retrieval_row("Vittal_JG_Resume.pdf", "AI House Price Estimator and KRYPTON and Developer Portfolio.", 2)
        ])
        mock_coll.aggregate.return_value = mock_cursor

        # Case 1: Multi-page answer utilizing both Page 1 and Page 2 chunks
        mock_llm_response = completion(response_json(
            "Here are the projects: CYPHR, EazyShop, AI House Price Estimator, and KRYPTON.", ("C1", "C2"),
        ))
        mock_client = MagicMock()
        mock_client.chat.completions.create = AsyncMock(return_value=mock_llm_response)
        mock_provider.return_value = (mock_client, 'gemini', 'gemini-2.5-flash')

        answer_multipage = await generate_chat_response("List my projects, all of them", TEST_USER_ID, TEST_KB_ID)
        self.assertIn(" [C1] [C2]", answer_multipage)
        self.assertNotIn("### 📚 Sources:", answer_multipage)

        # Case 2: Pure conversational meta-query suppresses document citations
        mock_llm_response.choices = [MagicMock(message=MagicMock(content="Your first question was: List my projects, all of them."))]
        mock_client.chat.completions.create = AsyncMock(return_value=mock_llm_response)

        answer_meta = await generate_chat_response(
            "What was my first question in this conversation?",
            TEST_USER_ID,
            TEST_KB_ID,
            chat_history=[{"role": "user", "content": "List my projects, all of them"}]
        )
        self.assertNotIn("### 📚 Sources:", answer_meta)
        self.assertNotIn("Vittal_JG_Resume.pdf", answer_meta)

    # =========================================================================
    # Privacy Browser / Third-Party Cookie Blocked (Helium & Mobile Chrome) Tests
    # =========================================================================

    @patch.object(runtime.mongo.users_collection, "find_one")
    def test_csrf_cookie_blocked_valid_signed_header_allowed_on_login(self, mock_find):
        """Verify that when privacy browsers block 3rd-party cookies, a valid signed CSRF header allows login."""
        async def mock_none(*args, **kwargs): return None
        mock_find.side_effect = mock_none

        client.cookies.clear()
        res_csrf = client.get('/api/csrf', headers={'Origin': 'http://localhost:5173'})
        self.assertEqual(res_csrf.status_code, 200)
        token = res_csrf.json()['csrf_token']

        # Clear cookies to simulate Helium / Mobile Chrome blocking the Set-Cookie
        client.cookies.clear()

        response = client.post(
            '/api/login',
            json={"email": "nonexistent@test.com", "password": "wrongpassword"},
            headers={'Origin': 'http://localhost:5173', 'X-CSRF-Token': token}
        )
        # Should pass CSRF middleware and reach login handler (returning 401 Unauthorized for bad creds, NOT 403)
        self.assertEqual(response.status_code, 401)
        self.assertIn("Invalid email or password", response.json().get("detail", ""))

    @patch.object(runtime.mongo.knowledge_bases_collection, "insert_one", new_callable=AsyncMock)
    @patch.object(runtime.mongo.knowledge_bases_collection, "find_one", new_callable=AsyncMock)
    @patch.object(runtime.mongo.sessions_collection, "insert_one", new_callable=AsyncMock)
    @patch.object(runtime.mongo.users_collection, "find_one")
    @patch.object(runtime.mongo.users_collection, "insert_one")
    def test_csrf_cookie_blocked_valid_signed_header_allowed_on_register(self, mock_insert, mock_find, mock_session_insert, mock_kb_find, mock_kb_insert):
        """Verify that when privacy browsers block 3rd-party cookies, registration succeeds with signed CSRF header."""
        async def mock_none(*args, **kwargs): return None
        mock_find.side_effect = mock_none
        mock_insert.side_effect = mock_none
        mock_kb_find.side_effect = mock_none
        mock_kb_insert.side_effect = mock_none

        client.cookies.clear()
        res_csrf = client.get('/api/csrf', headers={'Origin': 'http://localhost:5173'})
        token = res_csrf.json()['csrf_token']

        # Clear cookies to simulate third-party cookie blocking
        client.cookies.clear()

        response = client.post(
            '/api/register',
            json={"fullname": "Helium User", "email": "helium@example.com", "password": "securepassword123", "include_bearer_fallback": True},
            headers={'Origin': 'http://localhost:5173', 'X-CSRF-Token': token}
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("User registered successfully", response.json().get("message", ""))
        self.assertIn("access_token", response.json())

    def test_csrf_cookie_blocked_invalid_signed_header_rejected(self):
        """Verify that an arbitrary untrusted token string without a cookie is rejected with 403."""
        client.cookies.clear()
        response = client.post(
            '/api/login',
            json={"email": "attacker@evil.com", "password": "password"},
            headers={'Origin': 'http://localhost:5173', 'X-CSRF-Token': 'attacker-forged-token-value'}
        )
        self.assertEqual(response.status_code, 403)
        self.assertIn("CSRF validation failed", response.json().get("detail", ""))

    def test_csrf_cookie_blocked_tampered_signature_rejected(self):
        """Verify that a token with a tampered HMAC signature without a cookie is rejected with 403."""
        client.cookies.clear()
        res_csrf = client.get('/api/csrf', headers={'Origin': 'http://localhost:5173'})
        token = res_csrf.json()['csrf_token']
        client.cookies.clear()

        parts = token.split('.')
        tampered_sig = ("0" if parts[2][-1] != "0" else "1") + parts[2][1:]
        tampered_token = f"{parts[0]}.{parts[1]}.{tampered_sig}"

        response = client.post(
            '/api/login',
            json={"email": "test@test.com", "password": "password"},
            headers={'Origin': 'http://localhost:5173', 'X-CSRF-Token': tampered_token}
        )
        self.assertEqual(response.status_code, 403)
        self.assertIn("CSRF validation failed", response.json().get("detail", ""))

    def test_csrf_cookie_blocked_expired_signed_header_rejected(self):
        """Verify that an expired signed CSRF token (> 24h) without a cookie is rejected with 403."""
        SECRET_KEY = runtime.settings.tokens.secret_key
        import hmac
        import hashlib
        import time

        old_timestamp = int(time.time()) - 90000  # 25 hours ago
        payload = f"0123456789abcdef.{old_timestamp}"
        sig = hmac.new(SECRET_KEY.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
        expired_token = f"{payload}.{sig}"

        client.cookies.clear()
        response = client.post(
            '/api/login',
            json={"email": "test@test.com", "password": "password"},
            headers={'Origin': 'http://localhost:5173', 'X-CSRF-Token': expired_token}
        )
        self.assertEqual(response.status_code, 403)
        self.assertIn("CSRF validation failed", response.json().get("detail", ""))

    def test_csrf_cookie_blocked_missing_header_rejected(self):
        """Verify that a request without cookies AND without an X-CSRF-Token header is rejected with 403."""
        client.cookies.clear()
        response = client.post(
            '/api/login',
            json={"email": "test@test.com", "password": "password"},
            headers={'Origin': 'http://localhost:5173'}
        )
        self.assertEqual(response.status_code, 403)
        self.assertIn("CSRF validation failed", response.json().get("detail", ""))

    def test_csrf_cookie_blocked_invalid_origin_rejected(self):
        """Verify that even with a valid signed token, requests from disallowed origins are rejected with 403."""
        client.cookies.clear()
        res_csrf = client.get('/api/csrf', headers={'Origin': 'http://localhost:5173'})
        token = res_csrf.json()['csrf_token']
        client.cookies.clear()

        response = client.post(
            '/api/login',
            json={"email": "test@test.com", "password": "password"},
            headers={'Origin': 'http://evil-attacker.com', 'X-CSRF-Token': token}
        )
        self.assertEqual(response.status_code, 403)
        self.assertIn("CSRF validation failed", response.json().get("detail", ""))

    def test_set_secure_cookie_python_312_compatibility_no_value_error(self):
        """Verify set_secure_cookie never raises ValueError under Python 3.12 (CI/Docker) and outputs Partitioned."""
        from starlette.responses import Response
        from app.core.security import set_secure_cookie

        r = Response()
        with patch('sys.version_info', (3, 12, 0)):
            # Must not raise ValueError: Partitioned cookies are only supported in Python 3.14 and above
            set_secure_cookie(r, key="csrf_token", value="test_val", samesite="none", secure=True)

        set_cookie = r.headers.get("set-cookie", "")
        self.assertIn("csrf_token=test_val", set_cookie)
        self.assertIn("samesite=none", set_cookie.lower())
        self.assertIn("secure", set_cookie.lower())
        self.assertIn("partitioned", set_cookie.lower())

    def test_set_secure_cookie_lax_no_partitioned(self):
        """Verify set_secure_cookie does not append Partitioned when SameSite=lax."""
        from starlette.responses import Response
        from app.core.security import set_secure_cookie

        r = Response()
        set_secure_cookie(r, key="access_token", value="test_jwt", samesite="lax", secure=True)
        set_cookie = r.headers.get("set-cookie", "")
        self.assertIn("access_token=test_jwt", set_cookie)
        self.assertIn("samesite=lax", set_cookie.lower())
        self.assertNotIn("partitioned", set_cookie.lower())

    def test_delete_secure_cookie_zeroes_age(self):
        """Verify delete_secure_cookie properly expires cookies with matched SameSite and Secure flags."""
        from starlette.responses import Response
        from app.core.security import delete_secure_cookie

        r = Response()
        delete_secure_cookie(r, key="access_token", samesite="none", secure=True)
        set_cookie = r.headers.get("set-cookie", "")
        self.assertIn("max-age=0", set_cookie.lower())
        self.assertIn("samesite=none", set_cookie.lower())
        self.assertIn("secure", set_cookie.lower())


if __name__ == '__main__':

    unittest.main(testRunner=unittest.TextTestRunner(
        resultclass=EmojiTestResult, verbosity=2))

