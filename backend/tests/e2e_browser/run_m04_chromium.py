"""Run from backend/ with `python -m tests.e2e_browser.run_m04_chromium`."""

import asyncio
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit

import uvicorn
import websockets
from pymongo import MongoClient

from tests.e2e_browser import run_chromium_e2e as cdp
from tests.test_m04_ingestion import MONGO_URI, VECTOR, pdf_bytes


MODULE = "tests.e2e_browser.run_m04_chromium"
DOCUMENTS = "/api/documents"
FILE_INPUT = "[role=dialog] input[type=file]"
ROWS = "document.querySelectorAll('[role=dialog] li [title=\"sample.PDF\"]')"


def serve(name, backend_port, frontend_port, *, extra_env=None, embed_query=None):
    if not re.fullmatch(r"cyphr_m04_browser_[a-f0-9]{20}", name):
        raise ValueError("Expected a disposable M-04 browser database name")
    token = os.environ["E2E_INSTANCE_TOKEN"]
    os.environ.clear()
    os.environ.update({
        "ENVIRONMENT": "development",
        "PYTHON_DOTENV_DISABLED": "1",
        "MONGODB_URI": f"{MONGO_URI}/{name}",
        "MONGODB_DB_NAME": name,
        "JWT_SECRET_KEY": "m04-synthetic-browser-signing-key-only-for-tests",
        "FRONTEND_URL": f"http://localhost:{frontend_port}",
        "BACKEND_URL": f"http://localhost:{backend_port}",
    })
    os.environ.update(extra_env or {})
    from embeddings import EmbeddingClients
    from main import create_app

    app = create_app()

    async def embed_documents(texts):
        return [VECTOR for _ in texts]

    provider = SimpleNamespace(
        provider_id="jina", model_id="jina-embeddings-v3", dimensions=768, embed_documents=embed_documents,
        embed_query=embed_query,
    )

    @app.get("/stub-idp/health")
    async def health():
        return {"pid": os.getpid(), "instance_token": token}

    with patch.object(EmbeddingClients, "get_embedding_provider", return_value=provider):
        uvicorn.run(app, host="127.0.0.1", port=backend_port, log_level="warning")


async def exercise(ws, backend_origin, frontend_origin, db, root):
    next_id, blocked = [1], []
    requests, responses = {}, {}
    completed = defaultdict(list)

    def observe(method, params):
        if method == "Network.requestWillBeSent":
            request = params["request"]
            url = urlsplit(request["url"])
            if f"{url.scheme}://{url.netloc}" == backend_origin and (
                url.path in ("/upload", DOCUMENTS) or url.path.startswith(f"{DOCUMENTS}/")
            ):
                requests[params["requestId"]] = (request["method"], url.path)
        elif method == "Network.responseReceived" and params["requestId"] in requests:
            responses[params["requestId"]] = params["response"]["status"]
        elif method in ("Network.loadingFinished", "Network.loadingFailed"):
            request_id = params["requestId"]
            key = requests.pop(request_id, None)
            if key is not None:
                status = responses.pop(request_id, None)
                if method == "Network.loadingFailed":
                    status = params["errorText"]
                completed[key].append((request_id, status))

    async def command(method, params=None):
        return await cdp._cdp_call(ws, next_id, blocked, method, params, on_event=observe)

    async def js(expression):
        return await cdp._cdp_eval(ws, next_id, blocked, expression, on_event=observe)

    async def wait_text(text):
        await cdp._wait_for_text(ws, next_id, blocked, text, timeout=12, on_event=observe)

    async def wait_rows(count):
        try:
            async with asyncio.timeout(10):
                while await js(f"{ROWS}.length") != count:
                    await asyncio.sleep(0.1)
        except TimeoutError:
            raise AssertionError(f"Expected {count} document rows in Chromium") from None

    async def response(method, path, *, after=0):
        seen = completed[method, path]
        try:
            async with asyncio.timeout(12):
                while len(seen) <= after:
                    await js("true")  # Pump the CDP events, including paused browser requests.
                    await asyncio.sleep(0.1)
        except TimeoutError:
            raise AssertionError(f"No completed Chromium response for {method} {path}") from None
        request_id, status = seen[after]
        assert status == 200, (method, path, status)
        body = await command("Network.getResponseBody", {"requestId": request_id})
        return json.loads(body["body"])

    async def upload(path):
        # The file input remounts after the previous upload's success state clears.
        async with asyncio.timeout(8):
            while not await js(f"!!document.querySelector({json.dumps(FILE_INPUT)})"):
                await asyncio.sleep(0.1)
        after = len(completed["POST", "/upload"])
        tree = await command("DOM.getDocument")
        node = await command("DOM.querySelector", {"nodeId": tree["root"]["nodeId"], "selector": FILE_INPUT})
        assert node["nodeId"], "The knowledge base upload input is missing"
        await command("DOM.setFileInputFiles", {"nodeId": node["nodeId"], "files": [str(path)]})
        result = await response("POST", "/upload", after=after)
        assert result["status"] == "READY" and result["filename"] == path.name, result
        await wait_text("Indexed — answers can cite this document now")
        return result["doc_id"]

    await command("Page.enable")
    await command("DOM.enable")
    await command("Network.enable")
    await command("Fetch.enable", {"patterns": [{"urlPattern": "*"}]})
    await command("Page.navigate", {"url": frontend_origin})
    await wait_text("Sign in")
    await js("[...document.querySelectorAll('button')].find(b => b.textContent.trim() === 'Register').click()")
    await wait_text("Create your account")
    await js("""(() => {
        for (const [name, value] of Object.entries({
          fullname: 'M04 Browser', email: 'm04-browser@example.com',
          password: 'SyntheticBrowserPass123!', confirmPassword: 'SyntheticBrowserPass123!'
        })) {
            const input = document.querySelector('input[name="' + name + '"]');
            Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(input, value);
            input.dispatchEvent(new Event('input', {bubbles: true}));
        }
        document.querySelector('form').requestSubmit();
    })()""")
    await wait_text("M04 Browser")
    assert await response("GET", DOCUMENTS) == []
    open_kb = """[...document.querySelectorAll('button')].find(b =>
        b.getAttribute('aria-label') === 'Open knowledge base' || b.textContent.trim().startsWith('Knowledge base')).click()"""
    await js(open_kb)
    await wait_text("Your documents")

    first = root / "first" / "sample.PDF"
    second = root / "second" / "sample.PDF"
    for file, value in ((first, "First synthetic PDF"), (second, "Second synthetic PDF")):
        file.parent.mkdir()
        file.write_bytes(pdf_bytes(value))

    first_id = await upload(first)
    await wait_rows(1)
    assert await upload(first) == first_id
    assert await js(f"{ROWS}.length") == 1
    second_id = await upload(second)
    assert second_id != first_id
    await wait_rows(2)

    # The first row was appended by the first upload. Its remove icon vanishes when armed.
    await js(f"{ROWS}[0].closest('li').querySelector('button[aria-label]').click()")
    assert await js(f"{ROWS}.length") == 2
    await js(f"[...{ROWS}[0].closest('li').querySelectorAll('button')].find(b => b.textContent.trim() === 'Remove').click()")
    await response("DELETE", f"{DOCUMENTS}/{first_id}")
    await wait_text("Document removed")
    await wait_rows(1)
    assert db.document_registry.find_one({"doc_id": first_id})["status"] == "DELETED"
    assert db.documents.count_documents({"doc_id": first_id}) == 0

    after = len(completed["GET", DOCUMENTS])
    await command("Page.reload", {"ignoreCache": True})
    await wait_text("M04 Browser")
    assert [row["doc_id"] for row in await response("GET", DOCUMENTS, after=after)] == [second_id]
    await js(open_kb)
    await wait_text("Your documents")
    await wait_rows(1)

    replacement_id = await upload(first)
    assert replacement_id not in {first_id, second_id}
    await wait_rows(2)
    assert set(db.document_registry.distinct("doc_id", {"status": "READY"})) == {second_id, replacement_id}
    assert db.document_registry.find_one({"doc_id": first_id})["status"] == "DELETED"
    assert not blocked, blocked


async def run(*, scenario=exercise, server_module=MODULE, mongo_uri=MONGO_URI):
    backend_port = cdp.allocate_ephemeral_port()
    frontend_port = cdp.allocate_ephemeral_port()
    backend_origin = f"http://localhost:{backend_port}"
    frontend_origin = f"http://localhost:{frontend_port}"
    backend_token, frontend_token = secrets.token_urlsafe(16), secrets.token_urlsafe(16)
    name = "cyphr_m04_browser_" + secrets.token_hex(10)
    env = {"PATH": os.environ.get("PATH", os.defpath)}
    owned = []
    with (
        tempfile.TemporaryDirectory(prefix="cyphr-m04-browser-") as temporary,
        MongoClient(mongo_uri, serverSelectionTimeoutMS=3000) as mongo,
    ):
        mongo.admin.command("ping")
        try:
            config = cdp.write_ephemeral_vite_config(temporary, frontend_token)
            owned.append(subprocess.Popen(
                [sys.executable, "-m", server_module, "--serve", name, str(backend_port), str(frontend_port)],
                env={**env, "E2E_INSTANCE_TOKEN": backend_token}, start_new_session=True,
            ))
            owned.append(subprocess.Popen(
                ["node", str(cdp.VITE_BIN), "--config", config, "--host", "127.0.0.1", "--port", str(frontend_port), "--strictPort"],
                cwd=cdp.REPO_ROOT / "frontend", env={**env, "VITE_API_BASE_URL": backend_origin},
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
            ))
            owned.append(subprocess.Popen(
                cdp.build_chromium_command(temporary), env=env,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
            ))
            await cdp._wait_backend_owned(backend_port, owned[0], backend_token)
            await cdp._wait_vite_owned(frontend_port, owned[1], frontend_token)
            endpoint = await cdp._wait_cdp_owned(owned[2], temporary)
            async with websockets.connect(endpoint) as ws:
                ws._allowed_ports = (frontend_port, backend_port)
                await scenario(ws, backend_origin, frontend_origin, mongo[name], Path(temporary))
        finally:
            for proc in reversed(owned):
                cdp.terminate_process_group(proc)
            mongo.drop_database(name)


async def main():
    async with asyncio.timeout(75):
        await run()
    print("M04_CHROMIUM_PASSED: signup, PDF upload, duplicate replay, same-name DELETE, reload, reupload")


if __name__ == "__main__":
    if len(sys.argv) > 1:
        mode, name, backend_port, frontend_port = sys.argv[1:]
        if mode != "--serve":
            raise ValueError(f"Unexpected mode: {mode}")
        serve(name, int(backend_port), int(frontend_port))
    else:
        asyncio.run(main())
