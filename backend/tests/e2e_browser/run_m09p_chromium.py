"""Exercise invite-only sign-in, real Atlas beta retrieval, citations and quota in Chromium."""

import asyncio
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
from pymongo import MongoClient
from pymongo.operations import SearchIndexModel

from auth import get_password_hash
from app.domains.freellm_quota import DAY_MS, STATE_ID
from tests.e2e_browser import run_chromium_e2e as cdp, run_m04_chromium as local
from tests.evals.adapters import ATLAS_URI, INDEX_PATH
from tests.evals.protocol import response_json
from tests.test_m04_ingestion import VECTOR
from tests.test_m09p_freellm import ENDPOINT, MESSAGES, PASSAGE, QUERY, ROW, SCOPE, approved_chunk_hash, response, sha256_text


MODULE = "tests.e2e_browser.run_m09p_chromium"
EMAIL = "invite-a@example.com"
PASSWORD = "SyntheticBrowserPass123!"
TOKEN_LIMIT = 74_000
AT_NINETY_PERCENT = 66_600


async def set_draft(js, text):
    await js(f"""(() => {{
        const input = document.querySelector('#composer-input');
        Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set.call(input, {json.dumps(text)});
        input.dispatchEvent(new Event('input', {{bubbles: true}}));
    }})()""")


async def exercise(ws, _backend, frontend, db, _root):
    next_id, blocked = [1], []

    async def command(method, params=None):
        return await cdp._cdp_call(ws, next_id, blocked, method, params)

    async def js(expression):
        return await cdp._cdp_eval(ws, next_id, blocked, expression)

    async def wait_text(text):
        await cdp._wait_for_text(ws, next_id, blocked, text, timeout=12)

    spec = json.loads(INDEX_PATH.read_bytes())
    index = SearchIndexModel(name=spec["name"], type=spec["type"], definition=spec["definition"])
    await asyncio.to_thread(db.documents.create_search_index, index)

    def queryable():
        if not any(row.get("queryable") for row in db.documents.list_search_indexes(spec["name"])):
            return False
        return bool(list(db.documents.aggregate([{"$vectorSearch": {
            "index": spec["name"], "path": "embedding", "queryVector": VECTOR, "limit": 1, "numCandidates": 10,
        }}])))

    async with asyncio.timeout(25):
        while not await asyncio.to_thread(queryable):
            await asyncio.sleep(0.25)

    await command("Page.enable")
    await command("Fetch.enable", {"patterns": [{"urlPattern": "*"}]})
    await command("Emulation.setTimezoneOverride", {"timezoneId": "Asia/Kolkata"})
    await command("Page.navigate", {"url": frontend})
    await wait_text("Sign in with your approved beta account.")
    assert await js("![...document.querySelectorAll('button')].some(b => /Register|Google|GitHub/.test(b.textContent))")
    await js(f"""(() => {{
        for (const [name, value] of Object.entries({json.dumps({'email': EMAIL, 'password': PASSWORD})})) {{
            const input = document.querySelector('input[name="' + name + '"]');
            Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(input, value);
            input.dispatchEvent(new Event('input', {{bubbles: true}}));
        }}
        document.querySelector('form').requestSubmit();
    }})()""")
    async with asyncio.timeout(8):
        while not await js("!!document.querySelector('#composer-input')"):
            await asyncio.sleep(0.1)
        await set_draft(js, QUERY)
        while not await js("document.querySelector('[aria-label=\"Send message\"]')?.disabled === false"):
            await asyncio.sleep(0.1)
    assert await js("!document.querySelector('input[type=file]')")
    assert not await js("document.querySelector('[aria-label=\"FreeLLM usage\"]').textContent")

    # Seed prior synthetic usage through the ledger, then check focus refresh.
    day = str(int(datetime.now(timezone.utc).timestamp() * 1_000) // DAY_MS)
    totals = {"requests": 0, "tokens": AT_NINETY_PERCENT}
    assert db.freellm_quota.update_one({"_id": STATE_ID}, {"$inc": {"revision": 1}, "$set": {
        f"days.{day}": {"users": {SCOPE["user_id"]: totals}, "total": totals},
    }}).matched_count == 1
    await js("window.dispatchEvent(new Event('focus'))")
    await wait_text("66,600 / 74,000 tokens used (90%)")
    assert await js("!!document.querySelector('[aria-label=\"FreeLLM usage\"] time').dateTime.endsWith('Z')")
    assert await js("document.querySelector('[aria-label=\"FreeLLM usage\"] time').textContent.includes('5:30:00')")
    await js("document.querySelector('[aria-label=\"Send message\"]').click()")
    await wait_text(PASSAGE)
    await wait_text("pp. 1–2")
    await wait_text("Account daily allowance exhausted")
    await wait_text("7,300 tokens left")
    await set_draft(js, QUERY)
    assert await js("document.querySelector('[aria-label=\"Send message\"]').disabled")
    await js("document.querySelector('#composer-input').focus()")
    await command("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13})
    assert await js(f"document.querySelector('#composer-input').value === {json.dumps(QUERY)}")
    await command("Page.reload", {"ignoreCache": True})
    await wait_text(PASSAGE)
    await wait_text("Account daily allowance exhausted")
    assert db.chats.find_one()["messages"][-1]["provider"] == "freellm"
    assert not blocked, blocked


async def wire(_, request):
    assert request.method == "POST" and str(request.url) == ENDPOINT
    assert request.headers["Authorization"] == "Bearer free"
    payload = json.loads(request.content)
    assert payload["model"] == "free-ai" and payload["messages"] == MESSAGES
    return response(choices=[{"message": {"content": response_json(PASSAGE)}, "finish_reason": "stop"}],
                    usage={"prompt_tokens": 90, "completion_tokens": 10, "total_tokens": 100})


async def embedding(query):
    assert query == QUERY
    return VECTOR


def serve(name, backend_port, frontend_port):
    if not re.fullmatch(r"cyphr_m04_browser_[a-f0-9]{20}", name):
        raise ValueError("Expected a disposable browser database name")
    with MongoClient(ATLAS_URI, serverSelectionTimeoutMS=3000) as client:
        db = client[name]
        db.users.insert_one({"user_id": SCOPE["user_id"], "fullname": "Beta Browser", "email": EMAIL,
                             "auth_provider": "password", "hashed_password": get_password_hash(PASSWORD)})
        db.knowledge_bases.insert_one({**SCOPE, "name": "Default", "name_canonical": "default", "status": "active", "is_default": True})
        db.document_registry.insert_one({**SCOPE, "doc_id": ROW["doc_id"], "filename": ROW["filename"],
                                        "status": "READY", "published_attempt": ROW["ingestion_attempt"], "page_count": 2})
        db.documents.insert_one({**ROW, "page": 1, "embedding": VECTOR, "embedding_provider": "jina",
                                 "embedding_model": "jina-embeddings-v3", "embedding_dimensions": 768})
    with TemporaryDirectory(prefix="cyphr-m09p-browser-manifest-") as tmp:
        manifest = Path(tmp) / "approved.json"
        manifest.write_text(json.dumps({"version": 1, "accounts": {SCOPE["user_id"]: {
            "kb_id": SCOPE["kb_id"], "questions": [sha256_text(QUERY)], "documents": {
                ROW["doc_id"]: {"attempt": ROW["ingestion_attempt"], "chunks": [approved_chunk_hash(ROW, SCOPE)]},
            },
        }}}))
        with patch.object(httpx.AsyncHTTPTransport, "handle_async_request", wire):
            local.serve(name, backend_port, frontend_port, embed_query=embedding, extra_env={
                "MONGODB_URI": ATLAS_URI, "PROVIDER_PRIVACY_APPROVALS": "freellm,jina", "JINA_API_KEY": "synthetic-browser-jina",
                "BETA_MODE": "true", "BETA_ALLOWED_USER_IDS": SCOPE["user_id"], "BETA_TEST_MANIFEST_PATH": str(manifest),
                "LLM_FREELLM_ENABLED": "true", "FREELLM_USER_REQUESTS_PER_DAY": "1",
                "FREELLM_USER_TOKENS_PER_DAY": str(TOKEN_LIMIT),
            })


async def main():
    async with asyncio.timeout(85):
        await local.run(scenario=exercise, server_module=MODULE, mongo_uri=ATLAS_URI)
    print("M09P_CHROMIUM_PASSED: invitation, approved Atlas evidence, remaining allowance, refusal to send after exhaustion, replay")


if __name__ == "__main__":
    if len(sys.argv) == 5 and sys.argv[1] == "--serve":
        serve(sys.argv[2], int(sys.argv[3]), int(sys.argv[4]))
    elif len(sys.argv) == 1:
        asyncio.run(main())
    else:
        raise ValueError("Unexpected browser test arguments")
